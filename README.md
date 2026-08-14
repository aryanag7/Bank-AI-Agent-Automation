# Computer-Use Automation System

This project gives an AI agent "hands" inside a bank's legacy back-office software — the internal screens with no API, where the only way in is to drive the UI like a human operator. An LLM figures out how to do a task once by actually operating the app, and that run gets turned into a typed, replayable **capability** an AI agent can invoke afterward without a model in the loop at all — reliably, cheaply, and deterministically. This repo implements that end to end against a purpose-built mock bank app.

See [REPORT.md](REPORT.md) for the design write-up (architecture, artifact schema, error handling, safety, escalation, and what was cut), and [`/evidence/`](evidence/) for logs, screenshots, and DOM snapshots proving the runs below actually happened.

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

**OpenAI key** (only needed for discovery — see below):

```bash
cp .env.example .env
# then edit .env and set OPENAI_API_KEY to your own key
```

`OPENAI_MODEL` in `.env` defaults to `gpt-4o`.

**What needs a live key, and what doesn't:**
- **Discovery** (`scripts/run_discovery.py`) calls the OpenAI API to decide each action — it needs `OPENAI_API_KEY` set.
- **Replay** (`scripts/run_replay.py`) never calls an LLM — it re-runs a saved capability artifact deterministically via Playwright alone. It needs **no OpenAI key at all**, and can be run standalone (see below) without ever touching discovery.
- Both start the mock bank app themselves as a local subprocess — no external services, no network access beyond OpenAI's API for discovery.

## Demo path

Two things happen: (a) the agent works out a goal and that run gets turned into a capability artifact, (b) the artifact is replayed with no LLM involved.

```bash
source .venv/bin/activate

# (a) discovery: LLM drives the live app to complete a goal, saving a transcript
python scripts/run_discovery.py

# (a, cont'd) distill the most recent discovery transcript into a versioned capability artifact
python scripts/record_capability.py

# (b) replay: re-run the saved artifact deterministically, no LLM involved
python scripts/run_replay.py capabilities/lookup-member-savings-balance.v1.0.0.json member_id=12345
```

`run_discovery.py` defaults to the goal *"Look up member 12345 and read their current savings balance"* and writes evidence to `evidence/discovery-run/<run_id>/`. `record_capability.py` defaults to the most recently created transcript and saves `capabilities/lookup-member-savings-balance.v1.0.0.json`. `run_replay.py` takes the artifact path plus its input params as `name=value` pairs (here, `member_id=12345`) and writes evidence to `evidence/replay-run/<run_id>/`. Step (b) needs no OpenAI key and can be run on its own against the artifact already committed in `capabilities/`.
