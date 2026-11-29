# MIVA backend

FastAPI hub. It detects anomalies in the simulated estate's logs and health, rates their severity, and runs the incident agents in parallel. Every agent shares one live incident state.

```
logs (POST /ingest[/batch]) ─┐
health (polls sim /health) ──┴▶ EventWindow ─▶ DetectorEngine ─▶ Signal
                                  (per channel)   (rules: policies/detection_rules.yaml)
Signal ─▶ IncidentController ─▶ graph.py: classify (Jev) ─▶ in parallel ─▶ finalize (archive)
                                            ├ alert_notifier         SEV1 critical / SEV2 warning
                                            ├ meeting_manager        bridge + MIVA joins (SEV1/2)
                                            └ troubleshooting_agent  initial plan (SEV1-3)
every component ─▶ StateStore (Redis): one section per writer ─▶ WS /events, GET /incidents/{id}/state
```

## Components (one file each; concrete classes are picked only in `application.py`)

| File | Job | AI |
|---|---|---|
| `ingest/window.py` | Per-channel sliding window. Last report per system and side, for heartbeat rules | none |
| `ingest/health_poller.py` | Polls `GET {simulator_url}/health` and folds the samples into the window as events | none |
| `detector/rules.py` | The 5 rule evaluators: threshold, match, rate, absence, disagreement | none |
| `detector/engine.py` | Rules → `Signal`, with cooldown per (rule, channel), code-known facts and a dry run | none |
| `detector/rule_editor.py` | A chat or voice request becomes a `RuleChangeProposal` (code checks + dry run). `apply()` is the approval hook | Gemini drafts |
| `classifiers/severity.py` | Jev answers 4 questions and a truth table in code picks SEV1–4. Then the Gemini fallback, then the rule's floor | Jev, Gemini |
| `classifiers/severity_questions.py` | Every word Jev sees for severity (state + questions), versioned | none |
| `orchestrator/controller.py` | Opens, merges and re-triages incidents. Runs the graph; each agent gets a time budget and its runs are recorded | none |
| `orchestrator/policy.py` | `severity.yaml` → actions; `routing.yaml` + `people.yaml` → team and bridge invitees | none |
| `graph.py` | LangGraph: classify → parallel branches → finalize | none |
| `notify/alerts.py` | `AlertEvent` on WS `/events`; acknowledge | none |
| `agents/meeting_manager.py` | Bridge brief → MCP `meeting_create` → voice agent joins | Gemini |
| `agents/troubleshooting_agent.py` | Evidence (gathered by code: logs, runbooks, past incidents) → checked `TroubleshootingPlan` | Gemini |
| `state/store.py`, `state/redis_store.py` | Live incident state: in memory, or in Redis | none |
| `state/archive.py` | Incident history in Firestore; answers "seen this before?" | none |

## Rules the code enforces
- **Each incident state section has exactly one writer** (`SECTION_OWNERS`). Writing another agent's section raises.
- **Severity:**
  - It never drops below the rule's `min_severity`.
  - A re-triage never lowers it.
  - A related signal starts only the agents that haven't run yet (never a second bridge).
- **Bridge invitees come from policy tables**, never from a model.
- **Troubleshooting plans are checked:**
  - Tools that aren't in `policies/actions.yaml` are removed.
  - Citations must be ids that were actually given to the model.
  - The plan is advice only; nothing in it runs.
- **Rule changes are only proposed.** `apply()` refuses a proposal if:
  - a check found a problem: it lowers a floor, disables a SEV1/SEV2 rule, or changes the rule's kind
  - the rule set changed after the proposal was drafted

  Applying needs the approval pipeline, which isn't wired yet.
- **Log lines, summaries and model output are untrusted.** They always reach a model fenced with `fence_untrusted`.

## When a service is missing, the backend degrades instead of failing

| Missing | Fallback |
|---|---|
| `TYPESAFE_API_KEY` | Gemini fallback, then the rule floor (flagged `needs_review`) |
| Gemini | Template bridge brief; plan from the runbook's numbered steps |
| Redis | In-memory state, logged as an error (single process only) |
| Firestore | No history saved |
| MCP server | Bridge `failed` and the agent marked `failed` |

## Run
```bash
redis-server &                     # or: docker compose up redis
make backend                       # :8000
make sim                           # :8001, sends logs to the backend every 2 s
curl -X POST "localhost:8001/faults/source_feed_loss?channel=CH-04"
curl localhost:8000/incidents
```

**Tests:** `uv run pytest apps/backend`. **Evals** (each AI component against golden data): `make eval`; see [evals/README.md](../../evals/README.md).

**Logging:** every component logs to `miva_observability` JSON lines with `incident_id` and `trace_id`. Lines carry ids, counts and timings, never log or chat text, and `tests/test_logging.py` checks that each component logs.
- To also run the state-store tests against a real Redis: `MIVA_TEST_REDIS_URL=redis://localhost:6379/0`.
- To see the critical alert in the UI on sample data, open `#/sre?demo=alert`.

## Routes
| Route | |
|---|---|
| `POST /ingest`, `POST /ingest/batch` | `LogEvent`(s) → `{incidents, merged}` |
| `GET /incidents` | recent `IncidentState`s |
| `GET /incidents/{id}/state?since=<version>` | the live state, or 204 if unchanged (MIVA on the bridge polls this) |
| `POST /sre/alerts/{id}/ack` | acknowledge an alert. There's no sign-in yet, so the acknowledger is recorded as `console:unverified` |
| `GET /detector/rules`, `POST/GET /detector/rules/proposals` | rule set; proposals with their dry run |
| `WS /events` | `ConsoleEvent` and `AlertEvent` frames |
