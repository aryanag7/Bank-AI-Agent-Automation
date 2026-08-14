"""
Deterministic replay engine — M5/M6/M7/M8: given a saved CapabilityArtifact
and a set of input params, replays it via Playwright with no LLM in the
loop, verifies the checkpoint, and returns a structured ReplayReport that
distinguishes success, business outcomes, hard failures, and policy
blocks (§3.3, §3.4), while incrementally logging every step and capturing
rich evidence on hard failure (§3.5).

Runtime conditions handled explicitly, not left to blindly proceed and
fail confusingly two steps later:

- Business outcomes (not-found, permission-denied, validation failures):
  detected via replay/outcomes.py's page-signature checks right after
  every navigating action, and short-circuit straight to a
  BusinessOutcomeResult.
- Recoverable conditions: an unexpected confirmation dialog is
  auto-accepted (a page.on("dialog", ...) handler registered once per
  replay) and a transient slow load gets one bounded retry at a longer
  timeout — both logged as StepOutcome(kind="recovered") but do not stop
  the run.
- Hard failures: a genuine app error page, a locator no candidate could
  resolve, or a checkpoint that doesn't hold at the end — all become a
  HardFailureResult naming the step, what was expected, and what was
  actually observed, plus a screenshot + trimmed DOM snapshot captured to
  evidence_dir (observability/snapshot.py) — a richer signal than the log
  line alone for actually debugging what happened.
- Policy blocks (M7): before touching the page at all, the artifact's
  entry point and (if declared) its checkpoint's expected URL are checked
  against the caller's AppPolicy — an out-of-allowlist capability is
  refused with zero browser actions taken. Per step, the action type is
  checked, and a step marked `risky` is refused unless the caller passes
  `approve_risky=True`. This is the same policy object and the same
  enforcement functions (policy/enforcement.py) agent/loop.py consults
  during discovery — one allowlist, not two.
- Human escalation (M9): if `escalate_on_failure=True` and a step's
  locator can't be resolved at all (the "a human could just find/click
  the right thing" case — not a server error, not a policy question),
  the engine raises an InterventionRequest (escalation/handoff.py),
  blocks with the live page/session completely untouched, and — once a
  human resumes it — retries that exact step once before giving up for
  real. See escalation/handoff.py's docstring for why this is a genuine
  control handoff and not a simulation.

Every step (and every terminal outcome) is also appended to
evidence_dir/log.jsonl via observability.logger.RunLogger — a redacted,
incremental record of the run, separate from the final ReplayReport this
function returns (see observability/logger.py's docstring for why).
"""

from __future__ import annotations

import pathlib
from typing import Callable
from urllib.parse import urlsplit

from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from artifacts.schema import ActionType, CapabilityArtifact, CapabilityStep
from escalation.handoff import EscalationAbandoned, EscalationTimeout, raise_intervention, wait_for_resume
from escalation.schema import InterventionRequest
from observability.logger import RunLogger
from observability.snapshot import capture_failure_evidence
from policy.enforcement import check_action_type_allowed, check_path_allowed
from policy.redact import redact_text
from policy.schema import AppPolicy
from replay.locators import LocatorResolutionError, resolve_control, resolve_readable_field
from replay.outcomes import detect_app_error, detect_business_outcome
from replay.result import (
    BlockedResult,
    BusinessOutcomeResult,
    HardFailureResult,
    ReplayReport,
    StepOutcome,
    StepOutcomeKind,
    SuccessResult,
)

DEFAULT_TIMEOUT_MS = 5000
SLOW_RETRY_MULTIPLIER = 3  # bounded: one retry at 3x the normal timeout, then give up
DEFAULT_ESCALATION_TIMEOUT_SECONDS = 600.0


def _substitute(template: str, params: dict[str, str]) -> str:
    result = template
    for name, value in params.items():
        result = result.replace(f"{{{name}}}", value)
    return result


def _validate_params(artifact: CapabilityArtifact, params: dict[str, str]) -> str | None:
    for p in artifact.input_params:
        if p.required and p.name not in params:
            return f"missing required input param {p.name!r}"
        if p.name in params and p.type.value == "number":
            try:
                float(params[p.name])
            except ValueError:
                return f"input param {p.name!r} must be a number, got {params[p.name]!r}"
    return None


def replay_capability(
    artifact: CapabilityArtifact,
    params: dict[str, str],
    *,
    base_url: str,
    page: Page,
    policy: AppPolicy,
    evidence_dir: pathlib.Path,
    approve_risky: bool = False,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    escalate_on_failure: bool = False,
    escalation_timeout_seconds: float = DEFAULT_ESCALATION_TIMEOUT_SECONDS,
    on_escalation_wait: Callable[[InterventionRequest], None] | None = None,
) -> ReplayReport:
    step_outcomes: list[StepOutcome] = []
    logger = RunLogger(evidence_dir, run_type="replay", run_id=evidence_dir.name, subject=artifact.id)

    def _hard_failure(step_id: str, expected: str, observed: str, detail: str) -> ReplayReport:
        snapshot = capture_failure_evidence(page, evidence_dir, prefix=step_id)
        evidence_ref = f"page URL at failure: {page.url}"
        if snapshot["screenshot"] or snapshot["dom_snapshot"]:
            evidence_ref += f"; screenshot={snapshot['screenshot']}; dom_snapshot={snapshot['dom_snapshot']}"
        logger.log(step=step_id, action="outcome", result="hard_failure", detail=f"{expected} | observed: {observed} | {detail}")
        logger.close()
        return ReplayReport(
            capability_id=artifact.id,
            capability_version=artifact.version,
            step_outcomes=step_outcomes,
            outcome=HardFailureResult(
                step_id=step_id,
                expected=expected,
                observed=redact_text(observed),
                detail=redact_text(detail),
                evidence_ref=evidence_ref,
            ),
        )

    def _business_outcome(name: str, detail: str) -> ReplayReport:
        logger.log(step="-", action="outcome", result=f"business_outcome:{name}", detail=detail)
        logger.close()
        return ReplayReport(
            capability_id=artifact.id,
            capability_version=artifact.version,
            step_outcomes=step_outcomes,
            outcome=BusinessOutcomeResult(outcome=name, detail=redact_text(detail)),
        )

    def _blocked(reason: str, detail: str, step_id: str | None = None) -> ReplayReport:
        logger.log(step=step_id or "-", action="outcome", result=f"blocked:{reason}", detail=detail)
        logger.close()
        return ReplayReport(
            capability_id=artifact.id,
            capability_version=artifact.version,
            step_outcomes=step_outcomes,
            outcome=BlockedResult(reason=reason, step_id=step_id, detail=detail),
        )

    def _check_page_after_navigation(step_id: str) -> ReplayReport | None:
        app_error = detect_app_error(page)
        if app_error is not None:
            return _hard_failure(
                step_id=step_id,
                expected="a normal application page",
                observed=f"app error page: {app_error.detail}",
                detail="the application returned an unhandled error, not a designed response",
            )
        outcome = detect_business_outcome(page)
        if outcome is not None:
            return _business_outcome(outcome.name, outcome.detail)
        path_violation = check_path_allowed(policy, page.url)
        if path_violation is not None:
            return _blocked(path_violation.reason, path_violation.detail, step_id=step_id)
        return None

    def _check_step_policy(step: CapabilityStep) -> ReplayReport | None:
        action_violation = check_action_type_allowed(policy, step.action.value)
        if action_violation is not None:
            return _blocked(action_violation.reason, action_violation.detail, step_id=step.step_id)
        if step.risky and policy.require_approval_for_risky_steps and not approve_risky:
            return _blocked(
                "risky_step_requires_approval",
                f"step {step.step_id} ({step.description}) is marked risky and this replay was not "
                "given approve_risky=True; refusing to perform an irreversible action unattended.",
                step_id=step.step_id,
            )
        return None

    validation_error = _validate_params(artifact, params)
    if validation_error is not None:
        return _hard_failure(
            step_id="input-validation",
            expected="all required input params present and well-typed",
            observed=validation_error,
            detail=f"replay rejected before touching the live page: {validation_error}",
        )

    # --- Policy preflight: everything checkable before any browser action happens. ---
    entry_violation = check_path_allowed(policy, artifact.target.entry_path)
    if entry_violation is not None:
        return _blocked(entry_violation.reason, entry_violation.detail, step_id="entry")
    if artifact.success_checkpoint.url_path_template:
        checkpoint_violation = check_path_allowed(policy, artifact.success_checkpoint.url_path_template)
        if checkpoint_violation is not None:
            return _blocked(checkpoint_violation.reason, checkpoint_violation.detail, step_id="checkpoint")

    dialogs_seen: list[str] = []

    def _on_dialog(dialog):
        dialogs_seen.append(dialog.message)
        dialog.accept()

    page.on("dialog", _on_dialog)

    page.goto(base_url.rstrip("/") + artifact.target.entry_path)
    early_result = _check_page_after_navigation("entry")
    if early_result is not None:
        return early_result

    outputs: dict[str, str] = {}

    for step in artifact.steps:
        policy_result = _check_step_policy(step)
        if policy_result is not None:
            return policy_result

        already_escalated_this_step = False

        while True:
            try:
                if step.action == ActionType.fill:
                    value = params[step.input_param] if step.input_param else (step.literal_value or "")
                    locator, matched = resolve_control(page, step.locator, timeout_ms=timeout_ms)
                    locator.fill(value, timeout=timeout_ms)
                    step_outcomes.append(
                        StepOutcome(step_id=step.step_id, action=step.action.value, locator_used=matched, kind=StepOutcomeKind.ok)
                    )
                    logger.log(step=step.step_id, action=step.action.value, result="ok", detail=f"via {matched}")

                elif step.action == ActionType.select_option:
                    value = params[step.input_param] if step.input_param else (step.literal_value or "")
                    locator, matched = resolve_control(page, step.locator, timeout_ms=timeout_ms)
                    locator.select_option(value, timeout=timeout_ms)
                    step_outcomes.append(
                        StepOutcome(step_id=step.step_id, action=step.action.value, locator_used=matched, kind=StepOutcomeKind.ok)
                    )
                    logger.log(step=step.step_id, action=step.action.value, result="ok", detail=f"via {matched}")

                elif step.action == ActionType.click:
                    locator, matched = resolve_control(page, step.locator, timeout_ms=timeout_ms)
                    dialogs_before = len(dialogs_seen)
                    recovered_detail = ""
                    try:
                        # expect_navigation is registered *before* the click so
                        # there's no race with a fast response; on a timeout the
                        # click has still been dispatched and the browser is
                        # genuinely still navigating, so it's safe (not a
                        # duplicate submission) to keep waiting below rather
                        # than click again.
                        with page.expect_navigation(timeout=timeout_ms):
                            locator.click(timeout=timeout_ms)
                    except PlaywrightTimeoutError:
                        retry_timeout = timeout_ms * SLOW_RETRY_MULTIPLIER
                        try:
                            page.wait_for_load_state("domcontentloaded", timeout=retry_timeout)
                            recovered_detail = (
                                f"navigation exceeded {timeout_ms}ms; recovered on retry within {retry_timeout}ms "
                                "(treated as transient slowness, not a failure)"
                            )
                        except PlaywrightTimeoutError as exc:
                            return _hard_failure(
                                step_id=step.step_id,
                                expected="page finishes loading after the click",
                                observed=f"still loading after {timeout_ms + retry_timeout}ms total (initial attempt + one retry)",
                                detail=str(exc),
                            )

                    if len(dialogs_seen) > dialogs_before:
                        kind, detail = StepOutcomeKind.recovered, f"auto-accepted unexpected dialog: {dialogs_seen[-1]!r}"
                    elif recovered_detail:
                        kind, detail = StepOutcomeKind.recovered, recovered_detail
                    else:
                        kind, detail = StepOutcomeKind.ok, ""
                    step_outcomes.append(
                        StepOutcome(step_id=step.step_id, action=step.action.value, locator_used=matched, kind=kind, detail=detail)
                    )
                    logger.log(step=step.step_id, action=step.action.value, result=kind.value, detail=detail or f"via {matched}")

                    early_result = _check_page_after_navigation(step.step_id)
                    if early_result is not None:
                        return early_result

                elif step.action == ActionType.extract:
                    value, matched = resolve_readable_field(page, step.locator)
                    if step.output_field:
                        outputs[step.output_field] = value
                    step_outcomes.append(
                        StepOutcome(
                            step_id=step.step_id, action=step.action.value, locator_used=matched, kind=StepOutcomeKind.ok, detail=value
                        )
                    )
                    # Extracted values are declared outputs, not incidental page
                    # text — logged as-is (not redacted), matching how they're
                    # never redacted in the result contract either.
                    logger.log(step=step.step_id, action=step.action.value, result="ok", detail=f"extracted via {matched}")

                else:
                    raise ValueError(f"Unknown action type: {step.action}")

                break  # step succeeded (or was recovered inline) — move on to the next step

            except LocatorResolutionError as exc:
                if escalate_on_failure and not already_escalated_this_step:
                    already_escalated_this_step = True
                    request = raise_intervention(
                        page,
                        run_type="replay",
                        subject=artifact.id,
                        step_id=step.step_id,
                        reason="locator_resolution_failed",
                        detail=str(exc),
                    )
                    logger.log(
                        step=step.step_id,
                        action="escalate",
                        result="pending_human",
                        detail=f"intervention {request.request_id} raised: {str(exc)[:200]}",
                    )
                    try:
                        resumed = wait_for_resume(
                            request,
                            max_wait_seconds=escalation_timeout_seconds,
                            on_wait_start=on_escalation_wait,
                        )
                    except (EscalationTimeout, EscalationAbandoned) as esc_exc:
                        step_outcomes.append(
                            StepOutcome(
                                step_id=step.step_id, action=step.action.value, kind=StepOutcomeKind.failed, detail=str(esc_exc)
                            )
                        )
                        return _hard_failure(
                            step_id=step.step_id,
                            expected="a human to resolve the pending intervention",
                            observed=str(esc_exc),
                            detail=f"escalation {request.request_id} did not resolve in time to continue",
                        )
                    logger.log(
                        step=step.step_id,
                        action="human_intervention",
                        result="resumed",
                        detail=resumed.resume_notes or "(no notes)",
                    )
                    step_outcomes.append(
                        StepOutcome(
                            step_id=step.step_id,
                            action="human_intervention",
                            kind=StepOutcomeKind.recovered,
                            detail=resumed.resume_notes or f"resumed via {request.request_id}",
                        )
                    )
                    continue  # retry this exact step now that a human has acted on the live page

                step_outcomes.append(
                    StepOutcome(
                        step_id=step.step_id, action=step.action.value, kind=StepOutcomeKind.failed, detail=redact_text(str(exc))
                    )
                )
                return _hard_failure(
                    step_id=step.step_id,
                    expected=f"one of {1 + len(step.locator.fallbacks)} ranked locator candidates to resolve",
                    observed="none of them matched a visible element",
                    detail=str(exc),
                )
            except Exception as exc:  # noqa: BLE001 - surfaced in the result, never raised, per §3.3's result contract
                step_outcomes.append(
                    StepOutcome(
                        step_id=step.step_id,
                        action=step.action.value,
                        kind=StepOutcomeKind.failed,
                        detail=redact_text(str(exc)[:500]),
                    )
                )
                return _hard_failure(
                    step_id=step.step_id,
                    expected="the action to complete without error",
                    observed=str(exc)[:300],
                    detail=str(exc),
                )

    checkpoint_detail = artifact.success_checkpoint.description
    if artifact.success_checkpoint.url_path_template:
        expected_path = _substitute(artifact.success_checkpoint.url_path_template, params)
        actual_path = urlsplit(page.url).path
        if actual_path != expected_path:
            return _hard_failure(
                step_id=artifact.steps[-1].step_id if artifact.steps else "checkpoint",
                expected=f"final URL path {expected_path!r}",
                observed=f"final URL path {actual_path!r}",
                detail="all steps completed without raising, but the checkpoint did not hold",
            )
        checkpoint_detail = f"URL path matched {expected_path!r}"

    logger.log(step="-", action="outcome", result="success", detail=checkpoint_detail)
    logger.close()
    return ReplayReport(
        capability_id=artifact.id,
        capability_version=artifact.version,
        step_outcomes=step_outcomes,
        outcome=SuccessResult(outputs=outputs, checkpoint_detail=checkpoint_detail),
    )
