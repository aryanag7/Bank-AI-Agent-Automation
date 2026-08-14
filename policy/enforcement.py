"""
Policy enforcement — the single choke point both the discovery agent
(agent/loop.py) and the replay engine (replay/engine.py) call before
trusting a page's URL or executing an action's type. Same function, same
rules, whichever path is driving.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from policy.schema import AppPolicy


@dataclass
class PolicyViolation:
    reason: str
    detail: str


def check_path_allowed(policy: AppPolicy, url_or_path: str) -> PolicyViolation | None:
    """Checks a URL (or a bare path, e.g. a checkpoint's url_path_template
    with {param} placeholders still in it — startswith matching treats
    those as inert literal text, which is all that's needed for prefix
    checks) against the policy's allowed path prefixes."""
    path = urlsplit(url_or_path).path or url_or_path
    if any(path.startswith(prefix) for prefix in policy.allowed_path_prefixes):
        return None
    return PolicyViolation(
        reason="path_not_allowlisted",
        detail=f"{path!r} is not under any allowed path prefix {policy.allowed_path_prefixes}",
    )


def check_action_type_allowed(policy: AppPolicy, action_type: str) -> PolicyViolation | None:
    if action_type in policy.allowed_action_types:
        return None
    return PolicyViolation(
        reason="action_type_not_allowlisted",
        detail=f"action type {action_type!r} is not in the allowed set {policy.allowed_action_types}",
    )
