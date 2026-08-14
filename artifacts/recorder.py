"""
Recorder — distills a discovery transcript (agent/loop.py's
DiscoveryResult, saved as transcript.json) into a versioned
CapabilityArtifact (artifacts/schema.py).

Deliberately rule-based, not another LLM call: the entire point of a
capability artifact is that it stops needing a model to produce it or to
run it. This module is a fixed, auditable set of rules over each step's
`target_element` binding — same transcript in, same artifact out, every
time, which is also why a human reviewer can audit *this code* once
instead of re-checking every artifact it produces by hand.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from agent.loop import DiscoveryResult, StepRecord
from agent.perception import ElementRef, INTERACTIVE_SELECTOR
from artifacts.schema import (
    ActionType,
    CapabilityArtifact,
    CapabilityStep,
    Checkpoint,
    InputParam,
    LocatorCandidate,
    LocatorKind,
    LocatorStrategy,
    OutputField,
    ParamType,
    Provenance,
    RiskLevel,
    TargetSpec,
)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return s or "field"


def _clean_label(text: str) -> str:
    """Strips trailing/leading punctuation this app's plain-table markup
    tends to carry (e.g. "Member ID:" -> "Member ID"), purely for
    readability in generated descriptions — never applied to locator
    values, which must match the DOM's actual text exactly."""
    return text.strip().rstrip(":").strip()


def _param_name(el: ElementRef) -> str:
    return el.name if el.name else _slug(el.label or el.context or el.text or "value")


def _build_locator(el: ElementRef) -> LocatorStrategy:
    if el.kind == "text":
        primary = LocatorCandidate(
            kind=LocatorKind.text,
            value=el.label,
            robustness_note=(
                "Located by matching its row label in a 2-cell label/value table row — this "
                "app's convention for read-only fields. Breaks if the label copy changes."
            ),
        )
        fallbacks = []
        if el.context and el.context != el.label:
            fallbacks.append(
                LocatorCandidate(
                    kind=LocatorKind.text,
                    value=el.context,
                    robustness_note="Falls back to the full row text if the label alone stops matching uniquely.",
                )
            )
        return LocatorStrategy(primary=primary, fallbacks=fallbacks)

    # control
    primary: LocatorCandidate | None = None
    if el.name:
        primary = LocatorCandidate(
            kind=LocatorKind.css,
            value=f'{el.tag}[name="{el.name}"]',
            robustness_note="Attribute-based on the form field's name; survives layout/markup reshuffles as long as the field keeps its name.",
        )
    elif el.id:
        primary = LocatorCandidate(
            kind=LocatorKind.css,
            value=f"#{el.id}",
            robustness_note="ID-based; survives layout changes as long as the id is preserved.",
        )
    elif el.tag == "input" and el.type in ("submit", "button") and el.text:
        primary = LocatorCandidate(
            kind=LocatorKind.css,
            value=f'input[type="{el.type}"][value="{el.text}"]',
            robustness_note="Matches the button's own value/label; breaks only if that copy changes.",
        )
    elif el.text:
        primary = LocatorCandidate(
            kind=LocatorKind.text,
            value=el.text,
            robustness_note="Exact visible text match; breaks if the copy changes.",
        )

    fallbacks: list[LocatorCandidate] = []
    if primary is not None and primary.kind != LocatorKind.text and el.text:
        fallbacks.append(
            LocatorCandidate(
                kind=LocatorKind.text,
                value=el.text,
                robustness_note="Falls back to visible text if the primary attribute disappears.",
            )
        )
    position_candidate = LocatorCandidate(
        kind=LocatorKind.position,
        value=f":nth-match({INTERACTIVE_SELECTOR}, {el.ref + 1})",
        robustness_note=(
            "Last-resort positional fallback (element order among interactive controls); "
            "brittle to any layout/ordering change — tried only if every other candidate fails."
        ),
    )
    if primary is None:
        # No stable attribute or text was available at all; position is all we have.
        return LocatorStrategy(primary=position_candidate, fallbacks=[])
    fallbacks.append(position_candidate)
    return LocatorStrategy(primary=primary, fallbacks=fallbacks)


def _templatize(path: str, input_params: dict[str, InputParam]) -> str:
    for name, param in input_params.items():
        if param.example and param.example in path:
            path = path.replace(param.example, f"{{{name}}}")
    return path


def record_capability(
    transcript_path: Path,
    *,
    capability_id: str,
    name: str,
    description: str,
    app_id: str,
    version: str = "1.0.0",
    risk_level: RiskLevel = RiskLevel.safe,
    risky_step_ids: set[str] | None = None,
) -> CapabilityArtifact:
    """`risky_step_ids` (e.g. {"step-6"}) marks specific steps as
    mutating/hard-to-reverse (CapabilityStep.risky) — a human-reviewer
    judgment call about *this* transcript's steps, not something inferred
    automatically from the DOM. See M7 / policy/ for how replay gates on it."""
    risky_step_ids = risky_step_ids or set()
    discovery = DiscoveryResult.model_validate_json(transcript_path.read_text())
    if discovery.status != "success":
        raise ValueError(f"Refusing to record a capability from a non-successful run (status={discovery.status!r})")

    action_steps: list[StepRecord] = [s for s in discovery.steps if s.tool != "finish"]
    if not action_steps:
        raise ValueError("Discovery run has no actionable steps to record")

    entry_path = urlsplit(action_steps[0].observation_url).path or "/"

    input_params: dict[str, InputParam] = {}
    outputs: list[OutputField] = []
    steps: list[CapabilityStep] = []

    for i, s in enumerate(action_steps):
        el = s.target_element
        if el is None:
            raise ValueError(f"Step {s.step_index} ({s.tool}) has no target_element; cannot build a locator for it")
        locator = _build_locator(el)
        step_id = f"step-{i + 1}"

        if s.tool == "type_text":
            param_name = _param_name(el)
            field_label = _clean_label(el.context or el.name or "the field")
            input_params.setdefault(
                param_name,
                InputParam(
                    name=param_name,
                    type=ParamType.string,
                    description=f"Value typed into {field_label}.",
                    required=True,
                    example=s.arguments["text"],
                ),
            )
            steps.append(
                CapabilityStep(
                    step_id=step_id,
                    action=ActionType.fill,
                    description=f"Fill {field_label} with {{{param_name}}}.",
                    locator=locator,
                    input_param=param_name,
                    risky=step_id in risky_step_ids,
                )
            )
        elif s.tool == "select_option":
            param_name = _param_name(el)
            field_label = _clean_label(el.context or el.name or "the field")
            input_params.setdefault(
                param_name,
                InputParam(
                    name=param_name,
                    type=ParamType.string,
                    description=f"Option selected for {field_label}.",
                    required=True,
                    example=s.arguments["value"],
                ),
            )
            steps.append(
                CapabilityStep(
                    step_id=step_id,
                    action=ActionType.select_option,
                    description=f"Select {{{param_name}}} for {field_label}.",
                    locator=locator,
                    input_param=param_name,
                    risky=step_id in risky_step_ids,
                )
            )
        elif s.tool == "click":
            control_label = _clean_label(el.text or el.context or "the control")
            steps.append(
                CapabilityStep(
                    step_id=step_id,
                    action=ActionType.click,
                    description=f"Click {control_label}.",
                    locator=locator,
                    risky=step_id in risky_step_ids,
                )
            )
        elif s.tool == "extract":
            output_name = s.arguments["name"]
            field_label = _clean_label(el.label or el.context or output_name)
            outputs.append(
                OutputField(
                    name=output_name,
                    type=ParamType.string,
                    description=f"Value of {field_label}, read from the page.",
                )
            )
            steps.append(
                CapabilityStep(
                    step_id=step_id,
                    action=ActionType.extract,
                    description=f"Read {field_label} into output `{output_name}`.",
                    locator=locator,
                    output_field=output_name,
                    risky=step_id in risky_step_ids,
                )
            )
        else:
            raise ValueError(f"Unrecognized tool in transcript: {s.tool!r}")

    final_url_path = _templatize(urlsplit(action_steps[-1].observation_url).path, input_params)
    checkpoint_description = f"Final page URL path is {final_url_path!r}"
    if outputs:
        checkpoint_description += f" and outputs [{', '.join(o.name for o in outputs)}] were read without error."
    else:
        checkpoint_description += "."
    success_checkpoint = Checkpoint(description=checkpoint_description, url_path_template=final_url_path)

    return CapabilityArtifact(
        id=capability_id,
        name=name,
        version=version,
        description=description,
        target=TargetSpec(app_id=app_id, entry_path=entry_path),
        risk_level=risk_level,
        input_params=list(input_params.values()),
        outputs=outputs,
        steps=steps,
        success_checkpoint=success_checkpoint,
        provenance=Provenance(
            discovery_run_id=transcript_path.parent.name,
            discovery_transcript_path=str(transcript_path),
            recorded_at=datetime.now(timezone.utc).isoformat(),
            model=discovery.model,
        ),
    )


def save_artifact(artifact: CapabilityArtifact, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{artifact.id}.v{artifact.version}.json"
    path.write_text(artifact.model_dump_json(indent=2))
    return path
