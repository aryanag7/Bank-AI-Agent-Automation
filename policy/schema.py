"""
Safety policy schema — an explicit, configurable allowlist of what the
agent (discovery) and the replay engine (production) are permitted to do
against a given app (assignment §3.4).

One AppPolicy, one enforcement function (policy/enforcement.py), consulted
by both agent/loop.py and replay/engine.py — there is deliberately no
separate, looser policy path for discovery vs. replay. If discovery is
allowed to go somewhere, so is replay, and vice versa.

Fail-closed by construction: `policy/loader.py` returns an all-empty
policy (nothing allowed) for any app_id it doesn't have a config entry
for, rather than defaulting to permissive.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class AppPolicy(BaseModel):
    app_id: str
    allowed_path_prefixes: list[str] = Field(
        default_factory=list,
        description="Path prefixes the agent/replay may navigate to or act within. Anything else is blocked.",
    )
    allowed_action_types: list[str] = Field(
        default_factory=list,
        description="Action types permitted at all against this app (e.g. click, fill, select_option, extract).",
    )
    require_approval_for_risky_steps: bool = Field(
        default=True,
        description="If true, a CapabilityStep with risky=True is blocked in unattended replay unless approve_risky=True.",
    )
