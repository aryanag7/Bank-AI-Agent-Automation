"""
M3/M7/M9 CLI — runs one genuine LLM-driven discovery run against the live
mock bank app for a single goal, and saves the evidence required by the
assignment brief to /evidence/discovery-run/<run_id>/.

Design note: the agent is handed control *after* login, not asked to log
in itself. Authentication is treated as a harness-level concern, not
something inside the model's action space — matching the direction the
project is headed in (M7 guardrails, never let sensitive material like
credentials pass through the LLM's context). The stated goal ("look up
member 12345 and read their current savings balance") never actually
requires login as a sub-step, so this doesn't shortcut the discovery
problem, it just keeps credentials out of scope for what the model does.

Run:
    source .venv/bin/activate
    python scripts/run_discovery.py
    python scripts/run_discovery.py "some other goal in natural language"
    # swap the allowlist config to see the agent stop itself mid-run:
    python scripts/run_discovery.py --policy=config/allowlist.no-members.json
    # M9: force a deterministic escalation after step 1, pause for a human
    # (pass --headed to actually see/act in the window):
    python scripts/run_discovery.py --escalate --force-escalate-after=1 --headed
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import os
import pathlib
import sys

from dotenv import load_dotenv
from openai import OpenAI
from playwright.sync_api import sync_playwright

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from agent.loop import run_discovery  # noqa: E402
from live_server import running_mock_bank  # noqa: E402
from policy.loader import DEFAULT_POLICY_PATH, load_policy  # noqa: E402

DEFAULT_GOAL = "Look up member 12345 and read their current savings balance."
ENTRY_PATH = "/login"
APP_ID = "mock-bank-core-teller"


@dataclasses.dataclass
class Args:
    goal: str = DEFAULT_GOAL
    policy_path: pathlib.Path = DEFAULT_POLICY_PATH
    escalate: bool = False
    force_escalate_after: int | None = None
    headed: bool = False


def _parse_args(argv: list[str]) -> Args:
    args = Args()
    for arg in argv:
        if arg.startswith("--policy="):
            args.policy_path = pathlib.Path(arg.split("=", 1)[1])
        elif arg == "--escalate":
            args.escalate = True
        elif arg.startswith("--force-escalate-after="):
            args.force_escalate_after = int(arg.split("=", 1)[1])
        elif arg == "--headed":
            args.headed = True
        else:
            args.goal = arg
    return args


def main() -> None:
    args = _parse_args(sys.argv[1:])
    policy = load_policy(APP_ID, args.policy_path)

    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise SystemExit("OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in.")
    model = os.environ.get("OPENAI_MODEL", "gpt-4o")
    client = OpenAI(api_key=api_key)

    if args.escalate:
        print(
            "Escalation enabled: a detected dead end (or --force-escalate-after) will pause and print "
            "an intervention request instead of giving up. Resolve it with:\n"
            "  python scripts/operator_console.py                       # list pending\n"
            "  python scripts/operator_console.py <request_id> --resume [--notes '...']"
        )

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    evidence_dir = PROJECT_ROOT / "evidence" / "discovery-run" / run_id

    with running_mock_bank() as base_url:
        target = base_url + ENTRY_PATH
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=not args.headed)
            page = browser.new_page()
            page.goto(target)

            # Harness-level login (see module docstring) — not part of the
            # agent's action space or the discovery transcript.
            page.fill('input[name="username"]', "demo-teller")
            page.fill('input[name="password"]', "demo-password")
            page.click('input[type="submit"]')
            page.wait_for_load_state("domcontentloaded")

            result = run_discovery(
                page,
                goal=args.goal,
                target=target,
                client=client,
                model=model,
                evidence_dir=evidence_dir,
                policy=policy,
                escalate_on_stuck=args.escalate,
                force_escalate_after_step=args.force_escalate_after,
            )
            browser.close()

    print(f"Status:      {result.status}")
    print(f"Stop reason: {result.stop_reason}")
    print(f"Outputs:     {result.outputs}")
    print(f"Steps taken: {len(result.steps)}")
    print(f"Evidence:    {evidence_dir}")

    if result.status != "success":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
