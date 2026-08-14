"""
Capability artifact schema — the typed, versioned, reusable description of
a flow that an AI agent can invoke as a capability (assignment §3.2). This
is the contract between a human reviewer, the recorder that produces it
(agent -> artifacts/recorder.py), and the replay engine that consumes it
(M5) — none of which need to look at the raw model transcript to
understand or execute it.

Deliberate design choices:

- `target` does NOT bake in a base_url. Only a logical `app_id` and a
  relative `entry_path` are stored, so the same artifact can in principle
  be replayed against different tenant instances of the same underlying
  vendor app (assignment §3.7) by supplying base_url at replay time —
  the artifact describes the *flow*, not *where* it lives.

- Locators are a ranked list (primary + fallbacks), each carrying a
  robustness_note explaining why it should hold up — not a single
  selector string. The replay engine tries them in order; a human
  reviewer judges the reasoning, not just the CSS.

- `input_params` / `outputs` are named and typed independently of the
  step list, because that's the contract an agent calls against
  ("what do I pass in, what do I get back") — the steps are the "how",
  which callers shouldn't need to read.

- Every output is bound (via `output_field` on the `extract` step that
  produced it) to the exact element it was read from during discovery —
  not just asserted to exist. That binding is what makes it re-extractable
  on replay instead of just documented.

- `success_checkpoint` is a structured `Checkpoint`, not a free-text
  sentence: `description` is what a human reviewer reads, but
  `url_path_template` (e.g. "/members/{member_id}") is what M5's replay
  engine actually asserts against `page.url` after substituting the
  run's real input params. A checkpoint that only a human can evaluate
  isn't one the replay engine can enforce.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class ActionType(str, Enum):
    click = "click"
    fill = "fill"
    select_option = "select_option"
    extract = "extract"


class LocatorKind(str, Enum):
    css = "css"  # attribute-based, e.g. input[name="member_id"] — preferred: survives layout reshuffles
    text = "text"  # exact visible text match — reasonable for buttons/links with stable copy
    position = "position"  # nth-match over a shared selector — brittle, last resort only


class LocatorCandidate(BaseModel):
    kind: LocatorKind
    value: str
    robustness_note: str = Field(..., description="Why this candidate should (or, for fallbacks, might not) hold up.")


class LocatorStrategy(BaseModel):
    primary: LocatorCandidate
    fallbacks: list[LocatorCandidate] = Field(default_factory=list)


class ParamType(str, Enum):
    string = "string"
    number = "number"


class InputParam(BaseModel):
    name: str
    type: ParamType
    description: str
    required: bool = True
    example: str | None = None


class OutputField(BaseModel):
    name: str
    type: ParamType
    description: str


class CapabilityStep(BaseModel):
    step_id: str
    action: ActionType
    description: str
    locator: LocatorStrategy
    input_param: str | None = Field(default=None, description="InputParam.name supplying this step's value, if any.")
    literal_value: str | None = Field(default=None, description="Fixed value used instead of an input param.")
    output_field: str | None = Field(default=None, description="OutputField.name this extract step populates.")
    checkpoint: str | None = Field(default=None, description="A condition that should hold after this step runs.")
    risky: bool = Field(
        default=False,
        description=(
            "True for a mutating/hard-to-reverse action (e.g. the final submit that creates an "
            "account) — set by a human reviewer at record time, not inferred. In unattended replay, "
            "a risky step is blocked unless the caller explicitly passes approve_risky=True (M7)."
        ),
    )


class Checkpoint(BaseModel):
    description: str = Field(..., description="Human-readable statement of what confirms success.")
    url_path_template: str | None = Field(
        default=None,
        description=(
            "Expected page URL path after the flow completes, with input params as {name} "
            "placeholders (e.g. '/members/{member_id}'). None if the flow has no single "
            "reliable terminal URL to assert against."
        ),
    )


class TargetSpec(BaseModel):
    app_id: str = Field(..., description="Logical vendor-app identifier, stable across tenants running it.")
    entry_path: str = Field(..., description="Relative path the flow assumes it starts from (post-auth).")


class RiskLevel(str, Enum):
    safe = "safe"  # read-only / reversible — fine to replay unattended
    risky = "risky"  # mutating / hard to reverse — see M7 for gating


class Provenance(BaseModel):
    discovery_run_id: str
    discovery_transcript_path: str
    recorded_at: str  # ISO 8601
    model: str
    distilled_by: str = "rule_based"  # how the artifact was derived from the transcript


class CapabilityArtifact(BaseModel):
    schema_version: str = "1.0"
    id: str
    name: str
    version: str  # semver of this capability, independent of schema_version
    description: str
    target: TargetSpec
    risk_level: RiskLevel
    input_params: list[InputParam]
    outputs: list[OutputField]
    steps: list[CapabilityStep]
    success_checkpoint: Checkpoint
    provenance: Provenance
