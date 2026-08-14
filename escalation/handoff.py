"""
The pause -> cede control -> resume mechanics (assignment §3.6).

`raise_intervention` writes an InterventionRequest to a simple file-based
queue (evidence/interventions/) and captures a screenshot + DOM snapshot
of the live page at that moment — using the exact same
observability.snapshot capture M8 uses for hard-failure evidence, so a
pending intervention and a hard failure look the same to a debugger.

`wait_for_resume` then blocks, polling for a resume-signal file, while
doing absolutely nothing else to the page — that idleness *is* the
control transfer. Whoever calls Playwright methods against that page next
is whoever is "in control": before resume, that's a human (via a headed
browser window + scripts/operator_console.py in a separate terminal, for
real interactive use); after, it's automation again, picking up on the
exact same `page`/session object it paused with, never a fresh one.

`on_wait_start` exists solely for automated verification (no GUI to
click into in this environment): it's a synchronous hook called once,
right before polling begins, standing in for "a human's separate
terminal/window does something right now" — real interactive use never
passes it, and the poll loop itself is unchanged either way.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import time
import uuid
from typing import Callable

from playwright.sync_api import Page

from escalation.schema import InterventionRequest
from observability.snapshot import capture_failure_evidence

INTERVENTIONS_DIR = pathlib.Path(__file__).resolve().parent.parent / "evidence" / "interventions"

DEFAULT_POLL_SECONDS = 2.0
DEFAULT_MAX_WAIT_SECONDS = 600.0  # 10 minutes


class EscalationTimeout(RuntimeError):
    """No resume signal arrived within max_wait_seconds."""


class EscalationAbandoned(RuntimeError):
    """The operator explicitly abandoned the run rather than resuming it."""


def _request_path(request_id: str) -> pathlib.Path:
    return INTERVENTIONS_DIR / f"{request_id}.json"


def _resume_signal_path(request_id: str) -> pathlib.Path:
    return INTERVENTIONS_DIR / f"{request_id}.resume.json"


def raise_intervention(
    page: Page,
    *,
    run_type: str,
    subject: str,
    step_id: str,
    reason: str,
    detail: str,
) -> InterventionRequest:
    INTERVENTIONS_DIR.mkdir(parents=True, exist_ok=True)
    request_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    snapshot = capture_failure_evidence(page, INTERVENTIONS_DIR, prefix=request_id)
    request = InterventionRequest(
        request_id=request_id,
        run_type=run_type,
        subject=subject,
        step_id=step_id,
        reason=reason,
        detail=detail,
        screenshot_path=snapshot["screenshot"],
        dom_snapshot_path=snapshot["dom_snapshot"],
        created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        status="pending_human",
    )
    _request_path(request_id).write_text(request.model_dump_json(indent=2))
    return request


def list_pending() -> list[InterventionRequest]:
    if not INTERVENTIONS_DIR.exists():
        return []
    pending = []
    for path in sorted(INTERVENTIONS_DIR.glob("*.json")):
        if path.name.endswith(".resume.json"):
            continue
        request = InterventionRequest.model_validate_json(path.read_text())
        if request.status == "pending_human":
            pending.append(request)
    return pending


def signal_resume(request_id: str, *, action: str = "resume", notes: str = "") -> None:
    """Writes the resume signal a pending wait_for_resume() call is polling
    for. `action` is "resume" or "abandon". This is what
    scripts/operator_console.py calls on the human's behalf; it's also
    exactly what an automated test's on_wait_start hook calls."""
    _resume_signal_path(request_id).write_text(json.dumps({"action": action, "notes": notes}))


def wait_for_resume(
    request: InterventionRequest,
    *,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    on_wait_start: Callable[[InterventionRequest], None] | None = None,
) -> InterventionRequest:
    resume_path = _resume_signal_path(request.request_id)

    if on_wait_start is not None:
        on_wait_start(request)

    deadline = time.monotonic() + max_wait_seconds
    while time.monotonic() < deadline:
        if resume_path.exists():
            signal = json.loads(resume_path.read_text())
            if signal.get("action") == "abandon":
                request.status = "abandoned"
                _request_path(request.request_id).write_text(request.model_dump_json(indent=2))
                raise EscalationAbandoned(f"operator abandoned {request.request_id}: {signal.get('notes', '')}")
            request.status = "resumed"
            request.resume_notes = signal.get("notes", "")
            request.resumed_at = dt.datetime.now(dt.timezone.utc).isoformat()
            _request_path(request.request_id).write_text(request.model_dump_json(indent=2))
            return request
        time.sleep(poll_seconds)

    raise EscalationTimeout(f"no resume signal for {request.request_id} within {max_wait_seconds}s")
