"""
Replay result contract — a discriminated union distinguishing the three
kinds of terminal outcome a replay can have (assignment §3.3):

- SuccessResult: the goal was achieved; typed outputs plus the checkpoint
  detail that confirmed it.
- BusinessOutcomeResult: a legitimate, expected answer the caller needs to
  know about (e.g. "no such member") — not a crash, not a bug, and not
  something the caller should retry.
- HardFailureResult: something genuinely went wrong (an app error, a
  locator no candidate could resolve, a checkpoint that never held) —
  with enough detail to debug: which step, what was expected, what was
  actually observed.

Recoverable conditions (an unexpected dialog auto-accepted, a transient
slow load absorbed by one bounded retry) are deliberately NOT a fourth
terminal status — conflating "recovered from" with "failed" or hiding it
inside a silent "success" are both worse. They're logged inline on the
StepOutcome that absorbed them (kind="recovered"), and the replay
proceeds; a recovered step can still end in any of the three outcomes
above.

A fourth terminal status, BlockedResult (M7), covers the safety layer:
the replay engine itself refused to proceed — an allowlist violation, or
a risky/irreversible step that needs explicit approval. This is not a
HardFailureResult: nothing went wrong, the system worked correctly by
saying no.
"""

from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field


class StepOutcomeKind(str, Enum):
    ok = "ok"
    recovered = "recovered"
    failed = "failed"


class StepOutcome(BaseModel):
    step_id: str
    action: str
    locator_used: str | None = None
    kind: StepOutcomeKind
    detail: str = ""


class SuccessResult(BaseModel):
    status: Literal["success"] = "success"
    outputs: dict[str, str]
    checkpoint_detail: str


class BusinessOutcomeResult(BaseModel):
    status: Literal["business_outcome"] = "business_outcome"
    outcome: str  # e.g. "member_not_found", "permission_denied", "validation_failed"
    detail: str


class HardFailureResult(BaseModel):
    status: Literal["hard_failure"] = "hard_failure"
    step_id: str
    expected: str
    observed: str
    detail: str
    evidence_ref: str | None = None


class BlockedResult(BaseModel):
    status: Literal["blocked"] = "blocked"
    reason: str  # "path_not_allowlisted" | "action_type_not_allowlisted" | "risky_step_requires_approval"
    step_id: str | None = None
    detail: str


ReplayOutcome = Annotated[
    Union[SuccessResult, BusinessOutcomeResult, HardFailureResult, BlockedResult],
    Field(discriminator="status"),
]


class ReplayReport(BaseModel):
    capability_id: str
    capability_version: str
    step_outcomes: list[StepOutcome]
    outcome: ReplayOutcome
