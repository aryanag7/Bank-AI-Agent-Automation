"""
Loads an AppPolicy from a JSON config file, keyed by app_id — swapping
which config file is passed in is how the allowlist gets reconfigured per
deployment/test, without touching code.

Fail-closed: an app_id with no entry in the file gets an AppPolicy with
empty allowlists (nothing permitted), not a permissive default.
"""

from __future__ import annotations

import json
import pathlib

from policy.schema import AppPolicy

DEFAULT_POLICY_PATH = pathlib.Path(__file__).resolve().parent.parent / "config" / "allowlist.json"


def load_policy(app_id: str, path: pathlib.Path = DEFAULT_POLICY_PATH) -> AppPolicy:
    if not path.exists():
        return AppPolicy(app_id=app_id)
    data = json.loads(path.read_text())
    entry = data.get(app_id)
    if entry is None:
        return AppPolicy(app_id=app_id)
    return AppPolicy(app_id=app_id, **entry)
