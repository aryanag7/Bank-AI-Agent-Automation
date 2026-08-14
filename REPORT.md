# REPORT.md

Design write-up for the Computer-Use Automation System take-home, covering the system as built through M9 of `PLAN.md`.

## 1. Architecture

**Stack:** Python, Playwright (sync API), FastAPI (target app), OpenAI `gpt-4o` via Chat Completions function calling, Pydantic for every schema.

Five packages, strict dependency direction:

```
mock_bank/      target app (FastAPI, server-rendered, legacy-styled)
agent/          LLM discovery loop: perception -> llm -> actions -> loop
artifacts/      capability artifact schema + rule-based recorder
replay/         deterministic replay engine (locators, outcomes, result)
policy/         allowlist + risky-step gating + redaction
observability/  incremental JSONL logging + failure snapshot capture
escalation/     human pause/resume mechanics
```

The one rule enforced throughout: **`replay/` never imports `agent/`**, and therefore never imports `openai`. Discovery needs an LLM; replay — the path an AI agent actually triggers in production — must not need the LLM SDK installed to run. Where both need the same logic (e.g. scanning table rows for readable fields), it's duplicated in a few lines rather than shared, specifically to preserve that boundary (`replay/locators.py`'s docstring). `policy/`, `observability/`, and `escalation/` are similarly shared infrastructure consulted identically by both paths, not duplicated per-path.

**Trade-off:** one Python process per invocation (CLI → Playwright → mock app as a subprocess), not services behind a queue. The assignment discourages prematurely building scaling infrastructure; the module boundaries here (`replay/` vs `agent/`, policy as one injected object) are where a real deployment would cut it into services later, without a rewrite.

**Target surface:** a purpose-built mock bank back-office app (`mock_bank/`) rather than a public site — plain server-rendered tables, no CSS framework, no `data-testid` hooks, leaning into "legacy, no clean DOM." This let me build fault hooks directly into the target (`FAULT_MODES` + `/admin/fault`, itself excluded from every allowlist) to reproduce runtime error conditions on demand.

## 2. Artifact schema

`artifacts/schema.py`'s `CapabilityArtifact` is the contract between three consumers that never see the raw model transcript: a human reviewer, the rule-based recorder, and the replay engine.

```
id, name, version, description, risk_level
target: { app_id, entry_path }                 # no base_url
input_params: [{ name, type, description, required, example }]
outputs:      [{ name, type, description }]
steps: [{ step_id, action, description,
          locator: { primary: {kind, value, robustness_note}, fallbacks: [...] },
          input_param | literal_value | output_field, risky: bool }]
success_checkpoint: { description, url_path_template }
provenance: { discovery_run_id, discovery_transcript_path, recorded_at, model }
```

Four shape decisions worth calling out:

- **No `base_url`.** The artifact describes the *flow*, not *where it lives* — see §4.
- **Locators are ranked, reasoned lists.** Each candidate carries a `robustness_note` (attribute > text > position). In `lookup-member-savings-balance.v1.0.0.json`, the search field is `input[name="member_id"]` primary with a `:nth-match(...)` fallback explicitly noted as "brittle... tried only if every other candidate fails."
- **Outputs are locator-bound, not just named.** This exists because M3's original `finish(outputs=[...])` let the model just *state* a value in free text with no binding to where it came from — unusable for a schema that has to say how each output is identified. Fixing it meant retrofitting an explicit `extract(ref, name, reason)` tool into the M3 agent and broadening `agent/perception.py` to expose read-only "text" elements (2-cell table rows) alongside clickable "control" elements.
- **`success_checkpoint` is structured, not a sentence.** It started as free text in M4, useless for an engine to check; `url_path_template` is what `replay/engine.py` actually asserts against `page.url`.
- **`risky: bool` is per-step, not per-artifact.** `open-member-subaccount.v1.0.0.json` has one risky step (`step-6`, the final submit) of seven — a human-reviewer judgment set at record time (`--risky-step step-6`), never inferred.

Both artifacts round-trip byte-identically through `CapabilityArtifact.model_validate_json`.

## 3. Determinism & error handling

Determinism comes from removing the model from the replay path entirely and resolving every locator through the artifact's ranked strategy: primary first, then each fallback, bounded timeout per candidate. Replaying with `member_id=10001` (never used during discovery) returns the correct, different balance (`$4203.17`) purely from parameter substitution.

The result contract (`replay/result.py`) is a real discriminated union on `status`: `SuccessResult` / `BusinessOutcomeResult` / `HardFailureResult` / `BlockedResult`. Recoverable conditions are *not* a fifth status — an auto-accepted dialog or a retried slow load is logged inline as `StepOutcome(kind="recovered")` and the run continues, since conflating "recovered" with "failed" or a silent "success" is worse than a third label.

Verified against `mock_bank`'s fault hooks, all reproducible via `evidence/replay-run/`:

| Condition | Outcome |
|---|---|
| Unseeded member ID / restricted member (`40007`) | `business_outcome: member_not_found` / `permission_denied` |
| `--fault=validation` | `business_outcome: validation_failed` |
| `--fault=slow` (6s delay) | `success`, step marked `recovered` (bounded retry at 3x timeout) |
| `--fault=error` (real 500) | `hard_failure` — never confused with a business outcome |
| Unexpected JS `confirm()` | `success`, step marked `recovered` (generic `page.on("dialog")` handler) |
| Locator fully unresolvable | `hard_failure` naming the step, expected, observed |

Business-outcome/app-error signatures (`replay/outcomes.py`) are deliberately *not* on the artifact — a successful discovery run never visited the not-found or error pages, so the recorder has nothing to have captured about them. They're curated once per app, like an allowlist.

**Bug this surfaced:** `Locator.click()` blocks on the navigation it triggers, so a slow *response* surfaced as a click timeout before the retry logic ever ran. Fixed by registering `page.expect_navigation()` before the click; a timeout there still means the click was dispatched and it's safe to keep waiting rather than re-click (risking a duplicate submission).

UI drift (secondary) is absorbed by the same fallback chain that handles everything else — nothing yet detects it proactively (§7).

## 4. Heterogeneity & multi-tenant

Only one surface is implemented, but two seams exist to extend beyond it. **Surface abstraction:** `agent/perception.py` and `replay/locators.py` are the only modules that know Playwright/DOM specifics; everything above operates on `kind: control|text` elements and `LocatorStrategy`. A legacy web app needs new perception heuristics (this app's "readable field = 2-cell row" is explicitly flagged in `perception.py`'s docstring as convention-specific). A desktop app needs `perception.py`/`locators.py` replaced with an OS-accessibility-tree backend producing the *same* shape — `CapabilityArtifact` itself has no Playwright-specific fields.

**Multi-tenant reuse:** `target` holds only `app_id` + a relative `entry_path`, never `base_url` — `replay_capability(..., base_url=...)` already takes it as a call-time parameter. `policy/loader.py` follows the same pattern: `AppPolicy` loads by `app_id` from a swappable config file (two exist in this repo: `config/allowlist.json` and `config/allowlist.no-members.json`), so per-tenant policy override is already how configuration works.

**Not built:** parameterization is a literal substring match on the exact discovered value (`artifacts/recorder.py:_templatize`), not a general route-pattern normalizer (`/item/12345` → `/item/:id`). Per-tenant drift detection isn't implemented — the fallback chain absorbs some drift by construction but nothing measures it.

## 5. Escalation & handoff

**Detecting "stuck":** discovery escalates on a dead end (same action 3x running, `agent/loop.py`); replay escalates when a step's locator can't be resolved by *any* ranked candidate (`LocatorResolutionError`). Narrower than "any hard failure" — a human can plausibly fix "I can't find the right element" by looking at the screen; a human cannot fix a server 500 by clicking around, so app-error failures don't escalate.

**Taking control:** `escalation/handoff.py:raise_intervention` writes an `InterventionRequest` (goal/capability, step, a screenshot + DOM snapshot via the same `observability/snapshot.py` M8 uses, and why) to a file queue at `evidence/interventions/`. `wait_for_resume` blocks polling a resume-signal file, making **zero** further Playwright calls meanwhile — that idleness is the entire control transfer. The live `page`/browser is never closed or recreated. `InterventionRequest.status` (`pending_human` → `resumed`/`abandoned`) is the persisted record of who owns it.

**Handing back:** replay retries the exact step that escalated (not the whole run); discovery clears dead-end tracking and continues observing from wherever the human left the page. Both log `escalate` then `human_intervention` lines, so evidence shows automated and human steps interleaved, not disconnected.

**Verified both directions**, checked into `/evidence/`:
- *Replay*: a new fault mode, `interstitial` (a full-page gate the artifact has no locator for — distinct from `dialog`, which M6 already auto-dismisses generically) fails the `extract` step. `scripts/demo_escalation_replay.py`'s callback performs a real Playwright click on the *same* live page (standing in for a human's mouse — no GUI in this environment), signals resume. Trail: `[RECOVERED] step-3 (human_intervention) ... Clicked 'Acknowledge and Continue'` immediately followed by `[OK] step-3 (extract) ... $8942.50`.
- *Discovery*: `--force-escalate-after=1` (the assignment's own suggested test approach) pauses after step 1, resumed from a **genuinely separate OS process** (`operator_console.py --resume`), not an in-process shortcut. `log.jsonl`: `fill → escalate/pending_human → human_intervention/resumed → click → extract → finish`.

The operator console is intentionally a bare CLI (list / `--resume` / `--abandon`), per the assignment's explicit carve-out. The handoff mechanism is real; the UI around it is not.

## 6. Safety

**Allowlist:** one `AppPolicy` per `app_id`, loaded fail-closed (`policy/loader.py` — no config entry means nothing permitted). The same enforcement functions (`policy/enforcement.py`) run identically for discovery and replay. `/admin/fault` is excluded from every allowlist. Replay checks the artifact's entry path *and* checkpoint URL before any browser action — verified: a narrowed policy blocks with zero step outcomes recorded. Discovery checks every observation before spending a model call — verified: it stopped itself two steps in.

**Risky actions:** gated by step, not artifact — `open-member-subaccount`'s five safe steps always run; only the final submit needs `approve_risky=True`. Verified both ways: blocked after step 5 unattended, completed end-to-end with approval.

**Redaction:** `policy/redact.py:redact_text` masks digit runs, dollar amounts, and secret-shaped `key=value` text in *incidental* content (failure detail, exception text, discovery reasoning) before persisting, applied uniformly by `RunLogger` — not cherry-picked fields. `evidence/replay-run/`'s not-found case stores `'...ID "99•99"...'`. Never applied to declared `outputs` — that's the deliverable. `scripts/check_no_secrets.py` scans every evidence/capability file for the harness credential string and API-key shapes: `OK — no secrets found` as of this report. Credentials never reach the LLM's context at all — login happens in the CLI harness before control passes to discovery/replay.

**Limits:** allowlist is path-prefix matching only (no per-tenant templates, no rate rules). Redaction is a regex, app-agnostic — it masks any 5+ digit run, including a plain internal request ID (visible partially masked in `log.jsonl`, harmless here but a real precision trade-off). `risky` is entirely human-set with no runtime signal backing or double-checking it.

## 7. Cuts

**Known limitation, caught but not fixed for real:** re-recording `open-member-subaccount` with the M7 risky-step flag silently **overwrote the same `v1.0.0` file** with materially different (now step-gated) content — older evidence briefly pointed at a version that no longer existed on disk, exactly the drift a versioned schema exists to prevent. Caught and the affected evidence was regenerated, but the actual fix — the recorder refusing to overwrite a version with different step content, requiring a real version bump instead — is **not implemented**. It's a manual discipline right now, not an enforced one. This is first on the list below.

**Other deliberate cuts:**
- **Drift detection.** Fallback locators absorb some drift by construction; nothing measures or reports it happening (no "this locator has been falling back to position-matching" signal).
- **Canonicalization.** Literal substring parameterization only; no general route-pattern normalizer across differently-shaped routes.
- **Desktop/OS-accessibility surface.** Designed for (§4), not built — no second perception backend exists to prove the abstraction holds beyond one web app.
- **Confidence & approval workflow.** No reliability score or draft→approved gate; `risky` is the only gate.
- **Assisted fallback.** No bounded LLM recovery for a single failed replay step.
- **Multi-run stability signal.** Nothing replays N times and reports a flakiness rate.

**What I'd build next, in order:** (1) enforce the version-bump discipline in the recorder itself — the cut that's also a real bug; (2) a lightweight per-locator success/fallback-rate counter from replay evidence, as a cheap first step toward drift detection; (3) the desktop/OS-accessibility perception backend, specifically to pressure-test whether `kind: control|text` + `LocatorStrategy` holds beyond a browser DOM or needs a third `kind`.
