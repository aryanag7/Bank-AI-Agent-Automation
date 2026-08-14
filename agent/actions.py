"""
Action schema (OpenAI function-calling tool definitions) and execution
against a live Playwright page.

Five tools: click, type, select, extract, and finish. `extract` is the
important one for M4: it binds a named output to the exact ref it was
read from, so the recorder can later say *how* to re-extract it on
replay — not just that a value like "$8942.50" was seen somewhere.

`ref` always refers to the index assigned by agent.perception.observe()
during the *same* step; the loop in agent/loop.py always re-observes
immediately before deciding, so a ref is never used stale.
"""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page
from pydantic import BaseModel

from agent.perception import INTERACTIVE_SELECTOR, read_ref_value

# Every tool uses strict mode (fixed keys, additionalProperties: False) so
# the model's arguments are guaranteed to match this schema exactly —
# no free-form drift to parse defensively around.
TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "click",
            "description": "Click a link, button, or submit input identified by its ref.",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "integer", "description": "The ref number of the element to click."},
                    "reason": {"type": "string", "description": "Why this click moves toward the goal."},
                },
                "required": ["ref", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "type_text",
            "description": "Clear a text input/textarea identified by its ref and type the given text into it.",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "integer", "description": "The ref number of the input to type into."},
                    "text": {"type": "string", "description": "The text to type."},
                    "reason": {"type": "string", "description": "Why this input/value moves toward the goal."},
                },
                "required": ["ref", "text", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "select_option",
            "description": "Choose an option (by value) in a <select> identified by its ref.",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "integer", "description": "The ref number of the select element."},
                    "value": {"type": "string", "description": "The option value to select."},
                    "reason": {"type": "string", "description": "Why this option moves toward the goal."},
                },
                "required": ["ref", "value", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract",
            "description": (
                "Record a named data point read from an element identified by its ref (a control's "
                "current value, or a readable label/value field). Call this for every piece of data "
                "the goal asks you to read, before calling finish."
            ),
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "ref": {"type": "integer", "description": "The ref number of the element to read from."},
                    "name": {
                        "type": "string",
                        "description": "A short snake_case name for this data point, e.g. savings_balance.",
                    },
                    "reason": {"type": "string", "description": "Why this data point satisfies part of the goal."},
                },
                "required": ["ref", "name", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Declare the goal complete (or definitively not achievable) and stop the run.",
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": {
                    "success": {"type": "boolean", "description": "True if the goal was achieved."},
                    "reason": {"type": "string", "description": "Explain why you're finishing, success or not."},
                },
                "required": ["success", "reason"],
                "additionalProperties": False,
            },
        },
    },
]


class ActionResult(BaseModel):
    ok: bool
    detail: str = ""


def execute(page: Page, tool_name: str, arguments: dict[str, Any]) -> ActionResult:
    """Executes one decided action. Failures (bad ref, timeout, detached
    element, ...) are caught and returned as a result, not raised — the
    loop feeds them back to the model as history rather than crashing the
    run, since a single misfire shouldn't end a discovery attempt."""
    try:
        if tool_name == "click":
            page.locator(INTERACTIVE_SELECTOR).nth(arguments["ref"]).click(timeout=5000)
            page.wait_for_load_state("domcontentloaded", timeout=5000)
            return ActionResult(ok=True)
        if tool_name == "type_text":
            page.locator(INTERACTIVE_SELECTOR).nth(arguments["ref"]).fill(arguments["text"], timeout=5000)
            page.wait_for_load_state("domcontentloaded", timeout=5000)
            return ActionResult(ok=True)
        if tool_name == "select_option":
            page.locator(INTERACTIVE_SELECTOR).nth(arguments["ref"]).select_option(arguments["value"], timeout=5000)
            page.wait_for_load_state("domcontentloaded", timeout=5000)
            return ActionResult(ok=True)
        if tool_name == "extract":
            value = read_ref_value(page, arguments["ref"])
            return ActionResult(ok=True, detail=value)
        if tool_name == "finish":
            return ActionResult(ok=True, detail="finish")
        return ActionResult(ok=False, detail=f"unknown tool: {tool_name}")
    except Exception as exc:  # noqa: BLE001 - deliberately broad: any failure becomes agent feedback
        return ActionResult(ok=False, detail=str(exc)[:500])
