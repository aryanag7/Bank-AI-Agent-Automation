"""
Human escalation contract (assignment §3.6). An InterventionRequest is
raised the moment automation decides it can't safely continue on its
own, and carries everything a human needs to act on it: which
capability/goal, the current step, a screenshot + DOM snapshot of the
live page, and why it stopped.

`status` is the answer to "there must be a way to know who is (or should
be) in control": "pending_human" means the human owns the session right
now — automation has gone idle and made no more calls against the live
page; "resumed" means automation has taken it back; "abandoned" means the
operator decided the run can't be salvaged.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class InterventionRequest(BaseModel):
    request_id: str
    run_type: Literal["discovery", "replay"]
    subject: str  # goal (discovery) or capability id (replay)
    step_id: str
    reason: str
    detail: str
    screenshot_path: str
    dom_snapshot_path: str
    created_at: str
    status: Literal["pending_human", "resumed", "abandoned"] = "pending_human"
    resume_notes: str | None = None
    resumed_at: str | None = None
