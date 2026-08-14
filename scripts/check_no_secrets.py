"""
M7/M8 verification — scans /evidence and /capabilities (including M8's
log.jsonl and DOM-snapshot .html files) for the mock app's credential
string and anything shaped like an OpenAI API key, so "never persist
secrets" (§3.4) is a checked property, not just an assertion.

This deliberately does NOT scan .env (which is gitignored and is supposed
to hold the real key) — it scans exactly the directories that get
committed as deliverables.

Run:
    python scripts/check_no_secrets.py
"""

from __future__ import annotations

import pathlib
import re
import sys

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCAN_DIRS = ["evidence", "capabilities"]

PATTERNS = {
    "mock harness password": re.compile(r"demo-password"),
    "OpenAI-style API key": re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
}


def main() -> None:
    findings: list[str] = []
    for dirname in SCAN_DIRS:
        base = PROJECT_ROOT / dirname
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".json", ".jsonl", ".txt", ".html"}:
                continue
            text = path.read_text(errors="ignore")
            for label, pattern in PATTERNS.items():
                if pattern.search(text):
                    findings.append(f"{path.relative_to(PROJECT_ROOT)}: possible {label}")

    if findings:
        print(f"FAILED — {len(findings)} possible secret(s) found:")
        for f in findings:
            print(f"  {f}")
        raise SystemExit(1)

    print(f"OK — no secrets found under {', '.join(SCAN_DIRS)}/")


if __name__ == "__main__":
    main()
