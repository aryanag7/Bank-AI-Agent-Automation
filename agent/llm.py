"""
Thin wrapper around the OpenAI Chat Completions function-calling API:
given the goal, a condensed run history, and the current page observation,
returns exactly one tool call as the agent's next action decision.

Each call is stateless — we rebuild the prompt from goal + condensed
history + current observation every turn rather than growing a persistent
message thread. Simpler to reason about and to serialize as evidence, and
avoids the context window growing unboundedly across a long run.
"""

from __future__ import annotations

import json
import os
from typing import Any

from openai import OpenAI
from pydantic import BaseModel

from agent.actions import TOOLS
from agent.perception import PageObservation

DEFAULT_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o")

SYSTEM_PROMPT = """You are a computer-use agent operating a legacy bank back-office web \
application on behalf of a human operator, in order to accomplish a stated goal.

Rules:
- You perceive the page only through the numbered elements and visible text given to you \
each turn. You do not see a screenshot.
- Elements come in two kinds: "control" (click/type/select-able) and "readable field" (a \
label/value pair you can only read, via extract — you cannot click or type into it).
- Call exactly one tool per turn: click, type_text, select_option, extract, or finish.
- `ref` always refers to a numbered element from the CURRENT observation only — it is not \
stable across turns, so always act on a ref from the state you were just given.
- Call extract for every data point the goal asks you to read, naming it in snake_case, \
before calling finish. Do not just describe the value in `reason` — extract it.
- Stay inside this one application. Do not attempt to navigate to external domains.
- Prefer the smallest number of steps that reliably reaches the goal.
- Call finish as soon as the goal is achieved (all needed data already extracted). If you \
become certain the goal cannot be achieved (e.g. a clear error page), call finish with \
success=false and explain why in `reason`.
"""


class ActionDecision(BaseModel):
    tool: str
    arguments: dict[str, Any]
    raw_response: dict[str, Any]


def _format_history(history: list[str]) -> str:
    if not history:
        return "(no actions taken yet)"
    return "\n".join(f"{i + 1}. {line}" for i, line in enumerate(history))


def _format_observation(obs: PageObservation) -> str:
    lines = [f"URL: {obs.url}", f"Title: {obs.title}", "", "Elements:"]
    for el in obs.elements:
        if el.kind == "text":
            lines.append(f"  [{el.ref}] (readable field) {el.label!r} = {el.value!r}")
            continue
        desc = f"  [{el.ref}] <{el.tag}"
        if el.type:
            desc += f" type={el.type}"
        if el.name:
            desc += f" name={el.name}"
        desc += ">"
        label = el.text or el.context
        if label:
            desc += f" — {label[:120]}"
        if el.value:
            desc += f" (current value: {el.value!r})"
        if el.options:
            desc += f" options={el.options}"
        lines.append(desc)
    lines.append("")
    lines.append("Visible page text:")
    lines.append(obs.visible_text)
    return "\n".join(lines)


def decide_next_action(
    *,
    goal: str,
    history: list[str],
    observation: PageObservation,
    client: OpenAI,
    model: str = DEFAULT_MODEL,
) -> ActionDecision:
    user_content = (
        f"GOAL: {goal}\n\n"
        f"ACTIONS TAKEN SO FAR:\n{_format_history(history)}\n\n"
        f"CURRENT PAGE STATE:\n{_format_observation(observation)}"
    )

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        tools=TOOLS,
        tool_choice="required",
        parallel_tool_calls=False,
    )

    message = response.choices[0].message
    if not message.tool_calls:
        raise RuntimeError(f"Model returned no tool call: {message.content!r}")
    call = message.tool_calls[0]
    arguments = json.loads(call.function.arguments)
    return ActionDecision(
        tool=call.function.name,
        arguments=arguments,
        raw_response=response.model_dump(mode="json"),
    )
