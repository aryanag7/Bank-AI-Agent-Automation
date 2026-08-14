# PLAN — Computer-Use Automation System

Take-home for interface.ai. Stack: **Python**, **Playwright** (sync API), **OpenAI API**
(GPT-4o / GPT-4.1) with function calling / structured outputs for action decisions.

Each milestone below is small, runs standalone, and has an explicit way to verify it
before moving on. We implement one at a time, stop, and confirm before continuing.
Mapping to the assignment's requirement sections (§3.1–3.7) is noted per milestone.

---

## M1 — Mock banking target app

**Maps to:** the "real environment" / proxy target (§4).

**Build:** A small local web app (FastAPI or Flask + server-rendered Jinja templates,
no SPA framework) standing in for a legacy back-office banking screen:
- Login (fake session cookie, no real auth).
- Member search by ID → member detail page showing savings balance.
- "Open sub-account" multi-field form → confirmation screen (the risky/irreversible
  action for later milestones).
- Seeded fake members (fabricated data only, no real PII).
- Deliberately imperfect markup (plain tables, few/no test IDs) to lean into the
  "legacy, no clean DOM" reality — but kept simple enough to build in one pass.
- Built-in fault hooks for later milestones: an unknown member ID naturally 404s
  as "not found"; a query param or admin toggle can force a validation error, a
  permission-denied response, an unexpected confirmation dialog, or an artificial
  delay/500 — used by M6.

**Test:** Run the app locally, click through by hand in a real browser: member 12345
resolves to a balance; an unseeded ID shows "member not found"; the sub-account flow
reaches a confirmation screen.

---

## M2 — Manual Playwright script (prove browser control)

**Maps to:** §3.1 (the mechanism), sanity check before adding the LLM.

**Build:** A hardcoded Python script (no LLM) that uses Playwright to log in, search
member 12345, read the balance off the page, and print it. Includes a screenshot
capture call, used later for evidence.

**Test:** Run the script; printed balance matches M1's seed data; a screenshot file
is written to disk.

---

## M3 — LLM-driven observe → decide → act loop (one real goal)

**Maps to:** §3.1, and this is **the genuine discovery run** required by §4 — real
LLM calls against a live surface, saved to `/evidence/`.

**Build:**
- State extraction: serialize the page's interactive elements (role, text, attrs —
  an accessibility-tree-like view, not raw HTML) into a compact representation the
  model can read. Optionally attach a screenshot.
- Action schema via OpenAI function calling / structured outputs: `click`, `type`,
  `navigate`, `extract`, `finish` (with reasoning + args per call).
- Loop: observe → call model → execute chosen action via Playwright → re-observe →
  repeat until `finish` or a stop condition (max steps / timeout / no-progress
  dead-end).
- Goal for this milestone: *"look up member 12345 and read their current savings
  balance."*
- Persist the raw transcript (every observation, model decision, and action) as
  JSON — this is the artifact source material for M4, kept separate from it.

**Test:** Run the agent with the goal string; it completes without hardcoded steps;
the extracted balance matches M2's known-good value; the full transcript and
per-step screenshots are saved under `/evidence/discovery-run/`.

---

## M4 — Artifact schema + recording a successful run

**Maps to:** §3.2 — the focal point of the evaluation.

**Build:**
- Pydantic models for the **Capability artifact**: id, name, semantic version,
  target (app/base URL), natural-language description, `input_params` (typed,
  named), `output_schema` (typed, named), ordered `steps` (each: action type,
  locator with a primary strategy + ranked fallbacks, reasoning for why that
  locator should be robust, and which input param(s)/literal it uses), and a
  `checkpoint`/success condition per step or for the flow as a whole.
- A recorder that distills the M3 transcript into this schema: generalizes the
  concrete member ID into a named `member_id` input, and the read balance into a
  named, typed output — decoupled from the raw model transcript, not just a
  step-by-step replay of it.

**Test:** Run the recorder against the M3 transcript; get a versioned artifact
JSON file; validate it against the pydantic schema; read it by eye and confirm a
human reviewer could understand the capability's contract without touching code.

---

## M5 — Deterministic replay engine (happy path)

**Maps to:** §3.3 (core mechanics, error handling comes in M6).

**Build:** Given an artifact + concrete input params, replay the steps via
Playwright **without calling the LLM**: resolve each locator (primary, then
fallbacks), act, verify the step's checkpoint, extract declared outputs at the
end, return a structured success result.

**Test:** Replay with `member_id=12345` → outputs match the discovery run.
Replay again with a *different* seeded member ID from M1 → correct new balance
comes back, proving real parameterization (not a hardcoded path).

---

## M6 — Error / business-outcome handling in replay

**Maps to:** §3.3's error taxonomy — one of the load-bearing pieces.

**Build:**
- Result contract as a discriminated union: `SUCCESS(outputs)`,
  `BUSINESS_OUTCOME(name, details)` (e.g. `member_not_found`),
  `RECOVERABLE` (handled inline — e.g. dismiss a known interstitial, retry a
  transient wait — logged but not surfaced as failure), `HARD_FAILURE(step,
  expected, observed, evidence_ref)`.
- Checkpoints detect these conditions explicitly (known error banner → business
  outcome; unexpected element → recoverable retry once, then hard failure).
- Exercise all four paths against M1's fault hooks: not-found ID, forced
  validation error, forced permission-denial, forced unexpected dialog, forced
  slow/broken load.

**Test:** Replay with an unseeded member ID → `BUSINESS_OUTCOME`, not a crash.
Replay with the dialog-injection toggle on → auto-dismissed, run completes,
event logged as `RECOVERABLE`. Replay with the broken-load toggle on →
`HARD_FAILURE` with step/expected/observed populated. This milestone's
error-path replay is one of the two runs saved to `/evidence/`.

---

## M7 — Safety allowlist + risky-action handling

**Maps to:** §3.4.

**Build:**
- Config (YAML/JSON) declaring allowed domains/routes and allowed action types;
  both the M3 agent loop and the M5/M6 replay engine check every action against
  it before executing — a violation blocks and logs, it doesn't just warn.
- Action/step classification: safe & reversible (search, read) vs. risky/
  irreversible (the sub-account confirm-submit). Risky steps in unattended
  replay require an explicit `--approve` flag / approval state; without it, the
  engine stops just before the irreversible action and reports what it would
  have done.

**Test:** Point the agent/replay at a non-allowlisted route → blocked, clear
log entry, no browser action taken. Run the sub-account capability unattended
→ stops before final submit. Re-run with the approval flag → completes.

---

## M8 — Structured logging + failure evidence

**Maps to:** §3.5.

**Build:** JSON-lines logger used by both discovery and replay: timestamp, run
id, step, action taken, reasoning (discovery only), result, with PII/secrets
redacted (mask account numbers, never log credentials or full PII). On
`HARD_FAILURE` (or on request), capture a screenshot + trimmed DOM snapshot to
`/evidence/<run_id>/`.

**Test:** Trigger a hard failure from M6; inspect `/evidence/<run_id>/` for
`log.jsonl`, a failure screenshot, and a DOM snapshot; grep the log to confirm
no raw secrets or full PII appear anywhere in it.

---

## M9 — Human escalation & handoff (pause / resume)

**Maps to:** §3.6 — must be real, not a TODO.

**Build:**
- Stuck detection: discovery loop hits max steps/no-progress, or replay hits a
  `HARD_FAILURE` or a risky checkpoint lacking approval → both raise an
  `InterventionRequest` (goal/capability id, current step, screenshot, reason)
  written to a simple local queue (file-based or a minimal local endpoint).
- Handoff mechanism: automation pauses and releases control of the **same**
  live Playwright session (the already-open browser) rather than spinning up a
  new one. A minimal/mock operator surface (CLI is enough) displays the
  intervention context and lets the operator act directly in that browser
  window, then signal resume.
- On resume: the engine re-observes the current state, records the human's
  actions as a distinct step type in the log/evidence, and continues or
  finalizes the run.

**Test:** Force an escalation (unseeded fault or explicit flag); confirm the
intervention request is written with full context; manually act in the open
browser window; issue the resume signal; confirm the run continues on that
same session and the evidence trail shows both the automated steps and the
human intervention.

---

## M10 — REPORT.md + evidence folder

**Maps to:** §6 deliverables.

**Build:** Final `/README.md` (setup, keys/config, exact demo commands: run
agent on a goal → replay the resulting artifact) and `/REPORT.md` using the
required seven headings (Architecture; Artifact schema; Determinism & error
handling; Heterogeneity & multi-tenant; Escalation & handoff; Safety; Cuts).
Assemble `/evidence/` with: the M3 discovery run, an M5 successful replay, an
M6 error/exceptional replay, and the M9 escalation run.

**Test:** Fresh clone, follow `/README.md` exactly with no prior context,
reproduce the demo path end to end.

---

## Explicitly out of scope (per assignment §5/§9)

Multi-tenant plumbing, a real operator console, desktop-surface support, and
scaling infrastructure (queues/clusters) are **not built** — only designed for
in `/REPORT.md` §4, per the assignment's own instruction not to reward
prematurely built scaling infrastructure.
