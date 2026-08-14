"""
Locator resolution for deterministic replay: turns a CapabilityStep's
ranked LocatorStrategy into either a live Playwright Locator (for click /
fill / select_option) or an extracted string (for extract), trying the
primary candidate first and falling through the ranked fallbacks in order
on failure.

Deliberately has zero dependency on agent/ (and therefore never imports
the openai package): replay is meant to be deployable — and, per the
assignment brief, invocable by an AI agent in production — without the
LLM stack discovery needs. The handful of lines that scan 2-cell table
rows are duplicated from agent/perception.py rather than shared, in
service of that separation, not because the logic is actually different.
"""

from __future__ import annotations

import re

from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from artifacts.schema import LocatorCandidate, LocatorKind, LocatorStrategy


class LocatorResolutionError(RuntimeError):
    """Raised when every candidate in a strategy (primary + all fallbacks)
    fails to resolve. Carries the per-candidate attempts so a caller can
    report exactly what was tried, not just that it failed."""

    def __init__(self, attempts: list[str]):
        self.attempts = attempts
        super().__init__("All locator candidates failed:\n" + "\n".join(attempts))


def _control_locator(page: Page, candidate: LocatorCandidate) -> Locator:
    if candidate.kind in (LocatorKind.css, LocatorKind.position):
        return page.locator(candidate.value)
    if candidate.kind == LocatorKind.text:
        # Playwright's built-in text engine matches input[type=submit/button]
        # elements by their `value` attribute as well as ordinary text nodes.
        escaped = candidate.value.replace('"', '\\"')
        return page.locator(f'text="{escaped}"')
    raise ValueError(f"Unknown locator kind: {candidate.kind}")


def resolve_control(page: Page, strategy: LocatorStrategy, *, timeout_ms: int = 5000) -> tuple[Locator, str]:
    """Resolves a click/fill/select_option step's locator against the live
    page. Returns (locator, description of the candidate that matched).
    Tries the primary candidate, then each fallback in ranked order."""
    attempts: list[str] = []
    for candidate in [strategy.primary, *strategy.fallbacks]:
        label = f"{candidate.kind.value}:{candidate.value}"
        try:
            locator = _control_locator(page, candidate)
            locator.wait_for(state="visible", timeout=timeout_ms)
            return locator, label
        except PlaywrightTimeoutError:
            attempts.append(f"{label} -> not found/visible within {timeout_ms}ms")
        except Exception as exc:  # noqa: BLE001 - any candidate failure just moves to the next one
            attempts.append(f"{label} -> error: {exc}")
    raise LocatorResolutionError(attempts)


_LABELED_ROWS_JS = """
() => {
  const rows = Array.from(document.querySelectorAll('table tr'));
  const out = [];
  for (const row of rows) {
    const cells = Array.from(row.children).filter((c) => c.tagName === 'TD');
    if (cells.length !== 2) continue;
    const label = (cells[0].innerText || '').trim();
    if (!label) continue;
    const value = (cells[1].innerText || '').trim();
    const rowText = (row.innerText || '').replace(/\\s+/g, ' ').trim();
    out.push({ label, value, rowText });
  }
  return out;
}
"""


def resolve_readable_field(page: Page, strategy: LocatorStrategy) -> tuple[str, str]:
    """Resolves an extract step's locator: finds a 2-cell label/value table
    row matching the primary candidate's label, falling back to matching
    the ranked fallbacks against the row's full (whitespace-normalized)
    text. Returns (extracted value, description of the candidate that
    matched)."""
    rows = page.evaluate(_LABELED_ROWS_JS)
    attempts: list[str] = []
    for candidate in [strategy.primary, *strategy.fallbacks]:
        label = f"{candidate.kind.value}:{candidate.value}"
        if candidate.kind != LocatorKind.text:
            attempts.append(f"{label} -> unsupported locator kind for a readable field")
            continue
        target = candidate.value.strip()
        target_normalized = re.sub(r"\s+", " ", target)
        for row in rows:
            if row["label"] == target or row["rowText"] == target_normalized:
                return row["value"], label
        attempts.append(f"{label} -> no matching row among {len(rows)} label/value rows on the page")
    raise LocatorResolutionError(attempts)
