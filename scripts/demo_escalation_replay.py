"""
M9 verification — proves the pause/cede-control/resume mechanism is real
by driving it end to end against a genuine escalation trigger (the
"interstitial" fault: a full-page gate a recorded artifact has no locator
for at all — see mock_bank/app.py and the M9 section of README.md).

This environment has no GUI for a human to physically click into, so the
"human" here is a synchronous callback (`_simulate_operator`) invoked at
the exact moment automation goes idle and hands off the *same* Playwright
`page` object — not a fresh session, not a mock. It performs a real
Playwright action (clicking "Acknowledge and Continue") on the live page,
then signals resume exactly the way scripts/operator_console.py would on
a human's behalf. Everything else — raise_intervention, the poll loop in
wait_for_resume, the retry of the failed step, the log/evidence trail —
is the unmodified production code path. Run this with --headed yourself
to watch it happen in a real window.

Run:
    source .venv/bin/activate
    python scripts/demo_escalation_replay.py
    python scripts/demo_escalation_replay.py --headed   # watch it happen
"""

from __future__ import annotations

import datetime as dt
import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from artifacts.schema import CapabilityArtifact  # noqa: E402
from escalation.handoff import signal_resume  # noqa: E402
from escalation.schema import InterventionRequest  # noqa: E402
from live_server import running_mock_bank, set_fault_mode  # noqa: E402
from policy.loader import load_policy  # noqa: E402
from replay.engine import replay_capability  # noqa: E402

ARTIFACT_PATH = PROJECT_ROOT / "capabilities" / "lookup-member-savings-balance.v1.0.0.json"


def _simulate_operator(page):
    """Returns the on_wait_start callback. Standing in for: a human, at a
    real keyboard, looking at the real (headed) browser window automation
    just went idle on, clicking the one thing that unblocks it, then
    telling the automation to resume — via the exact same file-based
    signal scripts/operator_console.py writes."""

    def _on_wait_start(request: InterventionRequest) -> None:
        print(f"\n[operator] Pending intervention {request.request_id}")
        print(f"[operator]   reason: {request.reason}")
        print(f"[operator]   detail: {request.detail}")
        print(f"[operator]   screenshot: {request.screenshot_path}")
        print("[operator] Acting on the live page: clicking 'Acknowledge and Continue'...")
        page.click("text=Acknowledge and Continue")
        page.wait_for_load_state("domcontentloaded")
        print(f"[operator] Live page is now: {page.url}")
        signal_resume(request.request_id, action="resume", notes="Clicked 'Acknowledge and Continue' on the live page.")
        print("[operator] Resume signaled.\n")

    return _on_wait_start


def main() -> None:
    headed = "--headed" in sys.argv[1:]
    artifact = CapabilityArtifact.model_validate_json(ARTIFACT_PATH.read_text())
    policy = load_policy(artifact.target.app_id)

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    evidence_dir = PROJECT_ROOT / "evidence" / "replay-run" / run_id

    with running_mock_bank(reset=True) as base_url:
        set_fault_mode(base_url, "interstitial")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not headed)
            page = browser.new_page()

            page.goto(f"{base_url}/login")
            page.fill('input[name="username"]', "demo-teller")
            page.fill('input[name="password"]', "demo-password")
            page.click('input[type="submit"]')
            page.wait_for_load_state("domcontentloaded")

            print("Running replay with an interstitial fault active and escalation enabled...")
            report = replay_capability(
                artifact,
                {"member_id": "12345"},
                base_url=base_url,
                page=page,
                policy=policy,
                evidence_dir=evidence_dir,
                escalate_on_failure=True,
                on_escalation_wait=_simulate_operator(page),
            )
            page.screenshot(path=str(evidence_dir / "final_state.png"))
            browser.close()

    (evidence_dir / "replay_report.json").write_text(report.model_dump_json(indent=2))

    print(f"Final status: {report.outcome.status}")
    print(f"Outcome:      {report.outcome}")
    print()
    for so in report.step_outcomes:
        marker = {"ok": "OK", "recovered": "RECOVERED", "failed": "FAIL"}[so.kind.value]
        print(f"  [{marker}] {so.step_id} ({so.action}) via {so.locator_used} — {so.detail}")
    print(f"Evidence: {evidence_dir}")

    if report.outcome.status != "success":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
