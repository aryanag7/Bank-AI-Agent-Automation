"""
Runtime outcome detection — a small, app-level table of known page
signatures the replay engine checks after every navigating action.

This mirrors how a real onboarding of a legacy vendor app would work: the
team integrating that app catalogs its known error/business-outcome pages
once (typically by driving it manually or watching failed runs), and
every capability replayed against that app benefits from the same table.

Deliberately NOT stored on the CapabilityArtifact: a discovery run that
succeeded, by definition, never visited the not-found / permission-denied
/ error pages — there's nothing about them for the recorder to have
captured. These signatures are curated separately, against the app
itself, independent of any one capability.
"""

from __future__ import annotations

from dataclasses import dataclass

from playwright.sync_api import Page


@dataclass
class BusinessOutcome:
    name: str
    detail: str


@dataclass
class AppError:
    detail: str


# (marker substring, outcome name) — checked in order, first match wins.
# Covers mock_bank's not-found, permission-denied, and validation pages
# (both the real $25-minimum business rule and the forced fault-mode
# variant land on "validation_failed" — both are legitimate business
# outcomes, not bugs, regardless of which produced them).
_BUSINESS_OUTCOME_MARKERS: list[tuple[str, str]] = [
    ("No member record was found", "member_not_found"),
    ("Access Denied", "permission_denied"),
    ("Validation error", "validation_failed"),
    ("must be at least $", "validation_failed"),
]

# Text that only ever appears on a genuine unhandled-exception response,
# never on a designed page — a hard failure, not a business outcome.
_APP_ERROR_MARKERS = ["Internal Server Error"]


def _page_text(page: Page) -> str:
    try:
        return page.locator("body").inner_text()
    except Exception:  # noqa: BLE001 - a page in a bad enough state to fail this is itself informative, not fatal here
        return ""


def detect_business_outcome(page: Page) -> BusinessOutcome | None:
    text = _page_text(page)
    for marker, name in _BUSINESS_OUTCOME_MARKERS:
        if marker in text:
            return BusinessOutcome(name=name, detail=text.strip()[:300])
    return None


def detect_app_error(page: Page) -> AppError | None:
    text = _page_text(page)
    for marker in _APP_ERROR_MARKERS:
        if marker in text:
            return AppError(detail=text.strip()[:300])
    return None
