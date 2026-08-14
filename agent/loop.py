"""
The observe -> decide -> act loop: M3's core deliverable, and the genuine
LLM-driven discovery run required by the assignment brief (Section 4:
"the discovery run has to be real").

Runs until the model calls `finish`, or a stopping condition is hit:
max_steps, a wall-clock timeout, or a detected dead end (the same action
repeated back to back, which usually means the model is stuck clicking
something that isn't progressing the flow).

Evidence artifacts written per run, deliberately kept separate:
- transcript.json — the condensed, structured step-by-step record (what
  was done, why, whether it worked, and — crucially for M4 — which exact
  element (`target_element`) each action touched). This is what M4's
  recorder reads to build the reusable capability artifact.
- llm_raw_responses.jsonl — the full, unedited OpenAI API response per
  step. This is the raw model transcript the assignment says the artifact
  must be decoupled from; kept for audit/debugging, not for replay.
- log.jsonl (M8) — a redacted, incremental narration of the same run,
  written as it happens via observability.logger.RunLogger — present even
  if the run crashes before transcript.json ever gets written. See that
  module's docstring for why it's kept separate from transcript.json
  rather than merged into it.
- On a "stuck" or "error" terminal status (M8): a failure screenshot +
  trimmed DOM snapshot captured via observability.snapshot, in addition
  to the per-step screenshot every step already gets — a stuck/errored
  run's *final* state is the one worth a dedicated, easy-to-find artifact.

`DiscoveryResult.outputs` is derived from the run's `extract` steps after
the fact, not passed explicitly to `finish` — every output is tied to the
element it was read from by construction, which is exactly what M4 needs.

M7: every observation's URL is checked against the caller's AppPolicy
before the model is even asked to decide — the same policy object and
enforcement function (policy/enforcement.py) replay/engine.py consults in
production. If discovery ever finds itself outside the allowlist, the run
stops immediately (status="blocked") without spending a model call on it.

M9: if `escalate_on_stuck=True`, a detected dead end raises an
InterventionRequest and pauses (escalation/handoff.py — the same
mechanism replay/engine.py uses) instead of immediately giving up. Once a
human resumes it, the dead-end tracking is cleared and the loop continues
observing/deciding on whatever the human left the page in — genuinely
the same session, not a restarted one. `force_escalate_after_step` is a
test-only hook to trigger an escalation deterministically without
needing a live model to actually get stuck (see scripts/run_discovery.py
and the assignment's own suggested test: "force an escalation... an
explicit flag").
"""

from __future__ import annotations

import json
import pathlib
import time
from typing import Any, Callable, Literal

from openai import OpenAI
from playwright.sync_api import Page
from pydantic import BaseModel

from agent.actions import execute
from agent.llm import decide_next_action
from agent.perception import ElementRef, observe
from escalation.handoff import EscalationAbandoned, EscalationTimeout, raise_intervention, wait_for_resume
from escalation.schema import InterventionRequest
from observability.logger import RunLogger
from observability.snapshot import capture_failure_evidence
from policy.enforcement import check_path_allowed
from policy.schema import AppPolicy

DEFAULT_MAX_STEPS = 15
DEFAULT_TIMEOUT_SECONDS = 180
DEAD_END_REPEAT_THRESHOLD = 3
DEFAULT_ESCALATION_TIMEOUT_SECONDS = 600.0

# Terminal statuses worth a dedicated failure snapshot: the agent got
# stuck or hit a genuine error. "blocked" is a policy decision (nothing
# went wrong), "goal_not_achievable" is the model's own considered
# business-outcome-like answer — neither needs forensic evidence.
FAILURE_STATUSES = {"stuck", "error"}


class StepRecord(BaseModel):
    step_index: int
    observation_url: str
    observation_title: str
    tool: str
    arguments: dict[str, Any]
    model_reasoning: str
    target_element: ElementRef | None = None
    action_ok: bool
    action_detail: str
    screenshot_path: str | None = None


class DiscoveryResult(BaseModel):
    goal: str
    target: str
    model: str
    status: Literal["success", "goal_not_achievable", "stuck", "blocked", "error"]
    outputs: list[dict[str, str]]
    stop_reason: str
    steps: list[StepRecord]


def _signature(tool: str, arguments: dict[str, Any]) -> tuple:
    return (tool, arguments.get("ref"), arguments.get("text"), arguments.get("value"))


def _outputs_from_steps(steps: list[StepRecord]) -> list[dict[str, str]]:
    return [
        {"name": s.arguments["name"], "value": s.action_detail}
        for s in steps
        if s.tool == "extract" and s.action_ok
    ]


def run_discovery(
    page: Page,
    *,
    goal: str,
    target: str,
    client: OpenAI,
    model: str,
    evidence_dir: pathlib.Path,
    policy: AppPolicy,
    max_steps: int = DEFAULT_MAX_STEPS,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    escalate_on_stuck: bool = False,
    escalation_timeout_seconds: float = DEFAULT_ESCALATION_TIMEOUT_SECONDS,
    on_escalation_wait: Callable[[InterventionRequest], None] | None = None,
    force_escalate_after_step: int | None = None,
) -> DiscoveryResult:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    raw_log_path = evidence_dir / "llm_raw_responses.jsonl"
    logger = RunLogger(evidence_dir, run_type="discovery", run_id=evidence_dir.name, subject=goal)

    history: list[str] = []
    steps: list[StepRecord] = []
    recent_signatures: list[tuple] = []
    start = time.monotonic()

    status: Literal["success", "goal_not_achievable", "stuck", "blocked", "error"] = "stuck"
    stop_reason = f"reached max_steps={max_steps}"

    def _escalate(step_index: int, reason: str, detail: str) -> bool:
        """Raises an intervention, blocks for a human to resume (the same
        mechanism replay/engine.py uses), and returns True if resumed —
        the caller should clear its own stuck-tracking and continue —
        or False if the escalation timed out / was abandoned, in which
        case the caller falls through to its normal stuck handling."""
        nonlocal status, stop_reason
        request = raise_intervention(
            page, run_type="discovery", subject=goal, step_id=str(step_index), reason=reason, detail=detail
        )
        logger.log(
            step=str(step_index),
            action="escalate",
            result="pending_human",
            detail=f"intervention {request.request_id} raised: {detail[:200]}",
        )
        try:
            resumed = wait_for_resume(request, max_wait_seconds=escalation_timeout_seconds, on_wait_start=on_escalation_wait)
        except (EscalationTimeout, EscalationAbandoned) as esc_exc:
            status, stop_reason = "stuck", f"escalation {request.request_id} did not resolve: {esc_exc}"
            logger.log(step=str(step_index), action="human_intervention", result="failed", detail=str(esc_exc))
            return False
        logger.log(step=str(step_index), action="human_intervention", result="resumed", detail=resumed.resume_notes or "(no notes)")
        recent_signatures.clear()
        return True

    with raw_log_path.open("w") as raw_log:
        for step_index in range(max_steps):
            if time.monotonic() - start > timeout_seconds:
                status, stop_reason = "stuck", f"timed out after {timeout_seconds}s"
                logger.log(step=str(step_index), action="-", result="stuck", detail=stop_reason)
                break

            obs = observe(page)

            violation = check_path_allowed(policy, obs.url)
            if violation is not None:
                status = "blocked"
                stop_reason = f"policy violation ({violation.reason}): {violation.detail}"
                logger.log(step=str(step_index), action="-", result="blocked", detail=stop_reason)
                break

            if force_escalate_after_step is not None and step_index == force_escalate_after_step:
                if _escalate(
                    step_index,
                    "forced_escalation_for_demo",
                    "test harness forced an escalation at this step (--force-escalate-after)",
                ):
                    continue
                break

            decision = decide_next_action(goal=goal, history=history, observation=obs, client=client, model=model)
            raw_log.write(json.dumps({"step_index": step_index, "response": decision.raw_response}) + "\n")
            reason = decision.arguments.get("reason", "")

            ref = decision.arguments.get("ref")
            target_element = obs.elements[ref] if isinstance(ref, int) and 0 <= ref < len(obs.elements) else None

            if decision.tool == "finish":
                success = decision.arguments.get("success", False)
                status = "success" if success else "goal_not_achievable"
                stop_reason = reason
                steps.append(
                    StepRecord(
                        step_index=step_index,
                        observation_url=obs.url,
                        observation_title=obs.title,
                        tool=decision.tool,
                        arguments=decision.arguments,
                        model_reasoning=reason,
                        target_element=None,
                        action_ok=True,
                        action_detail="finish",
                    )
                )
                logger.log(step=str(step_index), action="finish", result=status, reasoning=reason)
                break

            sig = _signature(decision.tool, decision.arguments)
            recent_signatures.append(sig)
            if recent_signatures[-DEAD_END_REPEAT_THRESHOLD:].count(sig) >= DEAD_END_REPEAT_THRESHOLD:
                dead_end_detail = f"repeated the same action {DEAD_END_REPEAT_THRESHOLD}x in a row: {sig}"
                if escalate_on_stuck:
                    if _escalate(step_index, "dead_end_detected", dead_end_detail):
                        continue
                    break  # _escalate already set status/stop_reason and logged the failure
                status = "stuck"
                stop_reason = dead_end_detail
                logger.log(step=str(step_index), action="-", result="stuck", detail=stop_reason)
                break

            result = execute(page, decision.tool, decision.arguments)
            screenshot_path = evidence_dir / f"step-{step_index:02d}.png"
            page.screenshot(path=str(screenshot_path))

            history.append(
                f"{decision.tool}({decision.arguments}) on {obs.url} -> "
                f"{'ok' if result.ok else 'FAILED: ' + result.detail}"
                + (f" [read: {result.detail!r}]" if decision.tool == "extract" and result.ok else "")
            )
            steps.append(
                StepRecord(
                    step_index=step_index,
                    observation_url=obs.url,
                    observation_title=obs.title,
                    tool=decision.tool,
                    arguments=decision.arguments,
                    model_reasoning=reason,
                    target_element=target_element,
                    action_ok=result.ok,
                    action_detail=result.detail,
                    screenshot_path=str(screenshot_path),
                )
            )
            logger.log(
                step=str(step_index),
                action=decision.tool,
                result="ok" if result.ok else "failed",
                reasoning=reason,
                detail=result.detail,
            )

    if status in FAILURE_STATUSES:
        snapshot = capture_failure_evidence(page, evidence_dir, prefix="failure")
        logger.log(step="final", action="-", result=status, detail=f"snapshot captured: {snapshot}")

    logger.close()

    discovery_result = DiscoveryResult(
        goal=goal,
        target=target,
        model=model,
        status=status,
        outputs=_outputs_from_steps(steps),
        stop_reason=stop_reason,
        steps=steps,
    )
    (evidence_dir / "transcript.json").write_text(discovery_result.model_dump_json(indent=2))
    return discovery_result
