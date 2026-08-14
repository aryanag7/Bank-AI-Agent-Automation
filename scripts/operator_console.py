"""
M9 — mock operator console. A bare CLI standing in for the operator
console the assignment explicitly scopes out of full-build ("A full
real-time co-browsing operator console is out of scope... Mock the
operator UI if needed, but make the handoff mechanism and the
control-transfer model real and well-reasoned").

For REAL interactive use: run a discovery/replay with --escalate --headed
in one terminal. When it escalates, a real Chromium window is left open
on your screen — act in it directly (click, type, whatever unblocks the
run), then come to a second terminal and run this script to resume it.

    python scripts/operator_console.py                          # list pending
    python scripts/operator_console.py <request_id> --resume [--notes "..."]
    python scripts/operator_console.py <request_id> --abandon [--notes "..."]

This process never touches the live browser itself — it only reads/writes
the same file-based queue (evidence/interventions/) the paused automation
process is polling. The actual "taking control" happens when *you*
physically interact with the window; this script is only how you tell
the automation you're done.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from escalation.handoff import list_pending, signal_resume  # noqa: E402


def _list() -> None:
    pending = list_pending()
    if not pending:
        print("No pending intervention requests.")
        return
    for req in pending:
        print(f"[{req.request_id}] {req.run_type} — {req.subject}")
        print(f"  step:       {req.step_id}")
        print(f"  reason:     {req.reason}")
        print(f"  detail:     {req.detail}")
        print(f"  screenshot: {req.screenshot_path}")
        print(f"  dom:        {req.dom_snapshot_path}")
        print(f"  created:    {req.created_at}")
        print()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request_id", nargs="?", default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--abandon", action="store_true")
    parser.add_argument("--notes", default="")
    args = parser.parse_args()

    if args.request_id is None:
        _list()
        return

    if args.resume and args.abandon:
        raise SystemExit("Pass only one of --resume / --abandon.")
    if not args.resume and not args.abandon:
        raise SystemExit("Pass --resume or --abandon.")

    action = "resume" if args.resume else "abandon"
    signal_resume(args.request_id, action=action, notes=args.notes)
    print(f"Signaled {action} for {args.request_id}.")


if __name__ == "__main__":
    main()
