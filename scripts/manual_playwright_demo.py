"""
M2 — manual Playwright script (no LLM involved).

Hardcoded steps against the mock bank app: log in, search member 12345,
read the savings balance off the member-detail page, print it, and save a
screenshot. This exists purely to prove the browser-automation plumbing
(Playwright + the mock app) works end to end before handing action
decisions to an LLM in M3.

Run:
    source .venv/bin/activate
    python scripts/manual_playwright_demo.py
"""

from __future__ import annotations

import pathlib
import re

from live_server import running_mock_bank
from playwright.sync_api import sync_playwright

MEMBER_ID = "12345"
EXPECTED_BALANCE = "$8942.50"  # from mock_bank/data.py seed data
EVIDENCE_DIR = pathlib.Path(__file__).resolve().parent.parent / "evidence" / "m2-manual-playwright"


def main() -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    with running_mock_bank() as base_url:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()

            # Log in (fake auth: any non-empty username/password).
            page.goto(f"{base_url}/login")
            page.fill('input[name="username"]', "demo-teller")
            page.fill('input[name="password"]', "demo-password")
            page.click('input[type="submit"]')
            page.wait_for_url(re.compile(r".*/search$"))

            # Search for the member.
            page.fill('input[name="member_id"]', MEMBER_ID)
            page.click('input[type="submit"]')
            page.wait_for_url(re.compile(rf".*/members/{MEMBER_ID}$"))

            # Read the savings balance off the member-detail table.
            balance_row = page.locator("table tr", has_text="Savings Balance")
            balance_text = balance_row.locator("td").nth(1).inner_text().strip()

            screenshot_path = EVIDENCE_DIR / "member_detail.png"
            page.screenshot(path=str(screenshot_path))

            browser.close()

    print(f"Member {MEMBER_ID} savings balance: {balance_text}")
    print(f"Screenshot saved to: {screenshot_path}")

    if balance_text != EXPECTED_BALANCE:
        raise SystemExit(f"FAIL: expected {EXPECTED_BALANCE}, got {balance_text}")
    print("OK: balance matches expected seed value.")


if __name__ == "__main__":
    main()
