"""
M5/M6/M7/M8/M9 CLI — deterministically replays a saved capability artifact
against the live mock bank app. No LLM involved: this is the production
execution path an AI agent would trigger. Every run writes
evidence/replay-run/<run_id>/log.jsonl (incremental, redacted) alongside
the final replay_report.json; a hard failure additionally gets a
screenshot + trimmed DOM snapshot captured at the point of failure.

Run:
    source .venv/bin/activate
    python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=12345
    python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=99999
    # inject a runtime fault before replaying (see mock_bank/app.py FAULT_MODES):
    python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=12345 --fault=slow
    # a risky capability is blocked unattended, unless approved:
    python scripts/run_replay.py capabilities/open-member-subaccount.v1.0.0.json member_id=12345 initial_deposit=100
    python scripts/run_replay.py capabilities/open-member-subaccount.v1.0.0.json member_id=12345 initial_deposit=100 --approve-risky
    # swap the allowlist config to see a policy block:
    python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=12345 --policy=config/allowlist.no-members.json
    # M9: escalate to a human instead of hard-failing when a locator can't be
    # resolved at all — pass --headed so you can actually act in the window,
    # then in another terminal: python scripts/operator_console.py <id> --resume
    python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=12345 --fault=interstitial --escalate --headed
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from playwright.sync_api import sync_playwright  # noqa: E402

from artifacts.schema import CapabilityArtifact  # noqa: E402
from live_server import running_mock_bank, set_fault_mode  # noqa: E402
from policy.loader import DEFAULT_POLICY_PATH, load_policy  # noqa: E402
from replay.engine import replay_capability  # noqa: E402


@dataclasses.dataclass
class Args:
    artifact_path: pathlib.Path
    params: dict[str, str]
    fault_mode: str = "none"
    policy_path: pathlib.Path = DEFAULT_POLICY_PATH
    approve_risky: bool = False
    escalate: bool = False
    headed: bool = False


def _parse_args(argv: list[str]) -> Args:
    if not argv:
        raise SystemExit(
            "Usage: python scripts/run_replay.py <artifact.json> [param=value ...] "
            "[--fault=MODE] [--policy=PATH] [--approve-risky] [--escalate] [--headed]"
        )
    args = Args(artifact_path=pathlib.Path(argv[0]), params={})
    for arg in argv[1:]:
        if arg.startswith("--fault="):
            args.fault_mode = arg.split("=", 1)[1]
        elif arg.startswith("--policy="):
            args.policy_path = pathlib.Path(arg.split("=", 1)[1])
        elif arg == "--approve-risky":
            args.approve_risky = True
        elif arg == "--escalate":
            args.escalate = True
        elif arg == "--headed":
            args.headed = True
        elif "=" in arg:
            key, value = arg.split("=", 1)
            args.params[key] = value
        else:
            raise SystemExit(f"Bad argument {arg!r}")
    return args


def main() -> None:
    args = _parse_args(sys.argv[1:])
    artifact = CapabilityArtifact.model_validate_json(args.artifact_path.read_text())
    policy = load_policy(artifact.target.app_id, args.policy_path)
    print(
        f"Replaying: {artifact.name} v{artifact.version} (risk={artifact.risk_level.value}) "
        f"with params={args.params} fault={args.fault_mode!r} policy={args.policy_path.name} "
        f"approve_risky={args.approve_risky} escalate={args.escalate}"
    )
    if args.escalate:
        print(
            "Escalation enabled: if a locator can't be resolved, this run will pause and print an "
            "intervention request instead of failing immediately. Resolve it with:\n"
            "  python scripts/operator_console.py                       # list pending\n"
            "  python scripts/operator_console.py <request_id> --resume [--notes '...']"
        )

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    evidence_dir = PROJECT_ROOT / "evidence" / "replay-run" / run_id
    evidence_dir.mkdir(parents=True, exist_ok=True)

    with running_mock_bank(reset=True) as base_url:
        if args.fault_mode != "none":
            set_fault_mode(base_url, args.fault_mode)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not args.headed)
            page = browser.new_page()

            # Same harness-level login used by discovery (see run_discovery.py) —
            # replay also starts from an already-authenticated session.
            page.goto(f"{base_url}/login")
            page.fill('input[name="username"]', "demo-teller")
            page.fill('input[name="password"]', "demo-password")
            page.click('input[type="submit"]')
            page.wait_for_load_state("domcontentloaded")

            report = replay_capability(
                artifact,
                args.params,
                base_url=base_url,
                page=page,
                policy=policy,
                approve_risky=args.approve_risky,
                evidence_dir=evidence_dir,
                escalate_on_failure=args.escalate,
            )
            page.screenshot(path=str(evidence_dir / "final_state.png"))
            browser.close()

    (evidence_dir / "replay_report.json").write_text(report.model_dump_json(indent=2))

    outcome = report.outcome
    print(f"Status: {outcome.status}")
    if outcome.status == "success":
        print(f"Outputs:    {outcome.outputs}")
        print(f"Checkpoint: {outcome.checkpoint_detail}")
    elif outcome.status == "business_outcome":
        print(f"Outcome: {outcome.outcome}")
        print(f"Detail:  {outcome.detail}")
    elif outcome.status == "blocked":
        print(f"Reason:  {outcome.reason}")
        print(f"Step:    {outcome.step_id}")
        print(f"Detail:  {outcome.detail}")
    else:  # hard_failure
        print(f"Failed step: {outcome.step_id}")
        print(f"Expected:    {outcome.expected}")
        print(f"Observed:    {outcome.observed}")
        print(f"Detail:      {outcome.detail}")

    print()
    for so in report.step_outcomes:
        marker = {"ok": "OK", "recovered": "RECOVERED", "failed": "FAIL"}[so.kind.value]
        print(f"  [{marker}] {so.step_id} ({so.action}) via {so.locator_used} — {so.detail}")
    print(f"Evidence: {evidence_dir}")

    # Exit codes distinguish outcome kinds — a caller scripting against
    # this should never treat "no such member" or "blocked by policy" the
    # same as "the replay broke".
    exit_codes = {"success": 0, "business_outcome": 2, "blocked": 3, "hard_failure": 1}
    code = exit_codes[outcome.status]
    if code != 0:
        raise SystemExit(code)


if __name__ == "__main__":
    main()
