"""
Structured, redacted, incremental logging shared by discovery and replay
(assignment §3.5: "a structured log of what the agent did and why").

Written as JSON Lines, one line per step, appended and flushed as it
happens — so a run that hangs or crashes mid-way still leaves a usable
log on disk. This is deliberately separate from the final structured
result each run already writes (transcript.json / replay_report.json):
those are the authoritative, schema-typed *outcome* of a run (what M4's
recorder and callers consume); log.jsonl is a streaming, human-debuggable
*narration* of the same run, present even if the run never reaches a
final outcome at all.

Every free-form text field (reasoning, detail) goes through
policy.redact.redact_text before being written — the same redaction
replay's business-outcome/hard-failure results use, applied here
uniformly to every line regardless of run type or step result, not
cherry-picked onto specific fields.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Literal

from policy.redact import redact_text


class RunLogger:
    def __init__(
        self,
        evidence_dir: pathlib.Path,
        *,
        run_type: Literal["discovery", "replay"],
        run_id: str,
        subject: str,
    ):
        self.evidence_dir = evidence_dir
        self.run_type = run_type
        self.run_id = run_id
        self.subject = subject
        evidence_dir.mkdir(parents=True, exist_ok=True)
        self.path = evidence_dir / "log.jsonl"
        self._file = self.path.open("a")

    def log(
        self,
        *,
        step: str,
        action: str,
        result: str,
        reasoning: str = "",
        detail: str = "",
    ) -> None:
        line = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
            "run_id": self.run_id,
            "run_type": self.run_type,
            "subject": self.subject,
            "step": step,
            "action": action,
            "result": result,
            "reasoning": redact_text(reasoning) if reasoning else "",
            "detail": redact_text(detail) if detail else "",
        }
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> "RunLogger":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
