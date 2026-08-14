"""
Failure evidence capture — a richer signal than a log line alone when
something goes genuinely wrong: a screenshot plus a trimmed DOM snapshot
of the page at the moment of failure (assignment §3.5: "at least one
richer signal on failure — screenshot, DOM snapshot, trace, etc.").

Deliberately triggered only on hard failures, not on every step (steps
already get a screenshot each in discovery; replay doesn't, since most
steps succeeding is the uninteresting case) and not on business outcomes
or policy blocks — neither of those is a bug to debug, so neither needs
forensic evidence beyond what's already in the result itself.
"""

from __future__ import annotations

import pathlib

from playwright.sync_api import Page

MAX_DOM_SNAPSHOT_CHARS = 20_000


def capture_failure_evidence(page: Page, evidence_dir: pathlib.Path, *, prefix: str) -> dict[str, str]:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = evidence_dir / f"{prefix}_screenshot.png"
    dom_path = evidence_dir / f"{prefix}_dom_snapshot.html"

    try:
        page.screenshot(path=str(screenshot_path))
    except Exception:  # noqa: BLE001 - a page too broken to screenshot shouldn't block reporting the original failure
        screenshot_path = None  # type: ignore[assignment]

    try:
        html = page.content()
        trimmed = html[:MAX_DOM_SNAPSHOT_CHARS]
        if len(html) > MAX_DOM_SNAPSHOT_CHARS:
            trimmed += f"\n<!-- truncated: {len(html)} total chars, showing first {MAX_DOM_SNAPSHOT_CHARS} -->"
        dom_path.write_text(trimmed)
    except Exception:  # noqa: BLE001
        dom_path = None  # type: ignore[assignment]

    return {
        "screenshot": str(screenshot_path) if screenshot_path else "",
        "dom_snapshot": str(dom_path) if dom_path else "",
    }
