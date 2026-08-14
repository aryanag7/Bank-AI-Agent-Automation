"""
M4 CLI — distills a discovery transcript into a versioned
CapabilityArtifact and saves it to /capabilities/.

Defaults to the most recent evidence/discovery-run/*/transcript.json and
to the "look up member savings balance" capability's metadata; override
either to record a different capability from a different run.

Run:
    source .venv/bin/activate
    python scripts/record_capability.py
    python scripts/record_capability.py \\
        --transcript evidence/discovery-run/<run_id>/transcript.json \\
        --id open-member-subaccount --name "Open Member Sub-Account" \\
        --description "Open a new sub-account for a member and report the new account number." \\
        --risk risky
"""

from __future__ import annotations

import argparse
import pathlib
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from artifacts.recorder import record_capability, save_artifact  # noqa: E402
from artifacts.schema import RiskLevel  # noqa: E402


def _latest_transcript() -> pathlib.Path:
    runs = sorted((PROJECT_ROOT / "evidence" / "discovery-run").glob("*/transcript.json"))
    if not runs:
        raise SystemExit(
            "No discovery-run transcripts found under evidence/discovery-run/. "
            "Run scripts/run_discovery.py first."
        )
    return runs[-1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--transcript", type=pathlib.Path, default=None, help="Path to a transcript.json; defaults to the most recent discovery run.")
    parser.add_argument("--id", dest="capability_id", default="lookup-member-savings-balance")
    parser.add_argument("--name", default="Look Up Member Savings Balance")
    parser.add_argument(
        "--description",
        default="Search for a member by ID and read their current savings balance.",
    )
    parser.add_argument("--app-id", default="mock-bank-core-teller")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--risk", choices=["safe", "risky"], default="safe")
    parser.add_argument(
        "--risky-step",
        dest="risky_steps",
        action="append",
        default=[],
        metavar="STEP_ID",
        help="Mark a specific step (e.g. step-6) as risky/irreversible (M7); repeatable.",
    )
    args = parser.parse_args()

    transcript_path = args.transcript or _latest_transcript()
    print(f"Recording capability from: {transcript_path}")

    artifact = record_capability(
        transcript_path,
        capability_id=args.capability_id,
        name=args.name,
        description=args.description,
        app_id=args.app_id,
        version=args.version,
        risk_level=RiskLevel(args.risk),
        risky_step_ids=set(args.risky_steps),
    )

    output_path = save_artifact(artifact, PROJECT_ROOT / "capabilities")
    print(f"Saved capability artifact: {output_path}")
    print()
    print(artifact.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
