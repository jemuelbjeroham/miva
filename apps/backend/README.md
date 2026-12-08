# MIVA backend

FastAPI hub. It detects anomalies in the simulated estate's logs and health, rates their severity, and runs the incident agents in parallel. Every agent shares one live incident state.

```
logs (POST /ingest[/batch]) ─┐
health (polls sim /health) ──┴▶ EventWindow ─▶ DetectorEngine ─▶ Signal
                                  (per channel)   (rules: policies/detection_rules.yaml)
Signal ─▶ IncidentController ─▶ graph.py: classify (Jev) ─▶ in parallel ─▶ finalize (archive)
                                            ├ alert_notifier         SEV1 critical / SEV2 warning
                                            ├ meeting_manager        bridge + MIVA joins (SEV1/2)
                                            └ troubleshooting_agent  remediation (SEV1-3):
                                                plan ─▶ executor (MCP "executor": reads run, actions wait for
                                                Approve on the SRE console) ─▶ handed back? re-plan ─▶ executor
every component ─▶ StateStore (Redis): one section per writer ─▶ WS /events, GET /incidents/{id}/state|brief
every agent start / finish and executor step ─▶ Activity (Redis list + pub/sub) ─▶ WS /activity/stream (live view)

SRE console (MCP sre tools): report_incident ─▶ POST /sre/reports ─▶ Signal "sre_report" ─▶ controller (as above)
                             handoff ─▶ POST /handoff ─▶ Jev router ─▶ troubleshooting agent | executor

learning loop:
MIVA leaves the bridge ─▶ voice agent POST /meetings/transcript ─▶ summarizer drafts (pending_review)
  ─▶ SRE console: read, edit, approve (POST /sre/summaries/{id}) ─▶ stored on the incident
  ─▶ POST /incidents/{id}/close ─▶ issue + approved summary + metadata ─▶ knowledge ingestion (Neo4j)
                               └▶ milestone snapshot in the incident history (Neo4j)
  ─▶ next incident, or "troubleshoot this" (POST /troubleshoot): troubleshooting_agent cites what worked before

operator desk (MIVA on the operator console, via the MCP operator tools):
POST /operator/reports ─▶ report_to_signal ─▶ controller (open / join + re-assess) ─▶ wait for severity
  ─▶ ticket desk: reuse the incident's ticket / an open ticket for the same issue, or raise one linking the others
POST /operator/oncall ─▶ owning team's primary on call (oncall.yaml), once per channel per window ─▶ MCP page_team
POST /operator/bridge ─▶ meeting manager for the channel's open incident (never a second bridge); waits up to
                         operator.bridge_wait_s for the real outcome
```

## Components (one file each; concrete classes are picked only in `application.py`)

| File | Job | AI |
|---|---|---|
| `ingest/window.py` | Per-channel sliding window. Last report per system and side, for heartbeat rules | none |
| `ingest/health_poller.py` | Polls `GET {simulator_url}/health` and folds the samples into the window as events | none |
| `multiviewer/feed.py` | Follows the (simulated) multiviewer: `GET /multiviewer`, then its WS stream; keeps 15 min of lip-sync / loudness per source; fans frames out to the consoles; reconnects (link `live` / `stale` / `offline`) | none |
| `multiviewer/wall.py` | The operator wall: overview (seat, layouts, live bridges), sources with the channel's open incident on their alarms, per-source detail (history + the channel's recent log lines) | none |
| `detector/rules.py` | The 5 rule evaluators: threshold, match, rate, absence, disagreement | none |
| `detector/engine.py` | Rules → `Signal`, with cooldown per (rule, channel), code-known facts and a dry run | none |
| `detector/rule_editor.py` | A chat or voice request becomes a `RuleChangeProposal` (code checks + dry run). `apply()` is the approval hook | Gemini drafts |
| `classifiers/severity.py` | Jev answers 4 questions and a truth table in code picks SEV1–4. Then the Gemini fallback, then the rule's floor | Jev, Gemini |
| `classifiers/severity_questions.py` | Every word Jev sees for severity (state + questions), versioned | none |
| `orchestrator/controller.py` | Opens, merges and re-triages incidents. Runs the graph; each agent gets a time budget and its runs are recorded | none |
| `orchestrator/policy.py` | `severity.yaml` → actions; `routing.yaml` + `people.yaml` → team and bridge invitees | none |
| `graph.py` | LangGraph: classify → parallel branches → finalize; the remediation graph (plan → execute → re-plan) | none |
| `agents/executor_agent.py` | Runs the plan step by step via MCP (agent `executor`): code fills arguments (channel, seat, named enum values), a small model only the rest (schema-checked); waits for the console's decision on each action; a failed or unexpected step hands back. Writes the `execution` section | Gemini (small) |
| `approvals.py` | Console Approve / Reject → MCP `/internal/approvals` (approver = the console seat); `ApprovalWaiters`: the executor waits on its own tokens | none |
| `classifiers/handoff.py` | Handoff router: two Jev Nouls (wants a plan / wants the plan run) → routing table in code; keyword rules when unsettled or no Jev | Jev |
| `orchestrator/handoff.py` | Handoff desk: picks the incident (named, else newest open on the channel) and starts the agent the router chose | none |
| `activity/feed.py` | MIVA activity: what each agent does, per incident (memory or Redis list + pub/sub) | none |
| `phone_events/` | The phone events listener, its own process and container (`python -m miva_backend.phone_events`, compose `phone-listener`, `/healthz` on :8060): the edge's live stream (`lanes.py` DirectLane, SSE) and Kafka `miva.call-events` (KafkaLane, consumer group) into one feed, each event once by its CloudEvent id (`store.py`, Redis `SET NX`), `seq` gaps that neither lane fills counted as lost (`gaps.py`). The backend only reads what it recorded: `GET /phone/events`, `WS /phone/events/stream` (`sre.view`) | none |
| `state/brief.py` | `IncidentLiveBrief` (plan + executor progress) for MIVA on the bridge; one-line `progress` for console context | none |
| `notify/alerts.py` | `AlertEvent` on WS `/events`; acknowledge | none |
| `agents/meeting_manager.py` | Bridge brief → MCP `meeting_create` → voice agent joins | Gemini |
| `agents/troubleshooting_agent.py` | T1 confident + approved runbook → plan from the runbook (no model); else Gemini with past incidents + up to 2 document searches. Gate (code): a plan runs only if a retrieved runbook / past incident supports it and MIVA is confident; otherwise findings only, no actions. `advise()` answers "troubleshoot this" | Gemini (T3) |
| `correlator/` | T1, no model: latest log per system + probe on the channel's paths, `policies/correlation_rules.yaml`, topology (networkx) → `Situation` (suspect, domain, confidence, blast radius, redundancy, recent changes, maintenance); alarm episodes | none |
| `graphstore/` | Neo4j: incident history written through graph-first (`DurableStateStore`: sections, decisions, plans, write-ahead actions, approvals; queued replay if the graph is down; Redis rebuilt on restart), topology (versioned edges), alarm episodes, changes. `python -m miva_backend.graphstore` = `make graph-init` | none |
| `auth/` | Sign-in: local accounts (`passwords.py` scrypt, `users.py` Neo4j / memory), sessions (`sessions.py` Redis / memory), SSO (`sso.py` OIDC, provisioned), `service.py` (login, lockout, user management guards, tickets, act-as), `middleware.py` (every request and socket: role permissions, CSRF, deny by default), `audit.py` | none |
| `triage/` | Duplicate check for alarms MIVA detects (`gate.py`): scope by channel / side / T1 blast radius, same suspect, cross-encoder, Jev in the uncertain band (`questions.py`); `desk.py`: duplicate -> attach + notice [Raise ticket], new -> incident + ticket, ambiguous -> ask the SRE with a severity-based default; notices for the SRE console (`notices.py`, Redis) | cross-encoder, Jev |
| `watcher/` | Always-running incident watcher (leader lock in Redis): T1 health every pass -> mitigated / relapse, re-localise and re-plan, approval escalation (page + notice), ticket status sync; applies the duplicate check's defaults; writes the `watch` section | none |
| `ingest/topology_loader.py` | The estate's inventory (simulator `/inventory/topology`) → graph + the correlator's cache, on each new version | none |
| `agents/summarizer.py` | Bridge transcript → `IncidentSummary` draft (links / addresses scrubbed) → SRE approves the reviewed text | Gemini |
| `learning/records.py` | Closed `IncidentState` → `PastIncident` (issue, approved summary, metadata) | none |
| `learning/memory.py` | Incident knowledge: ingest + search of closed, reviewed incidents. Local JSONL now; the RAG pipeline plugs in behind `IncidentMemory` | none |
| `state/store.py`, `state/redis_store.py` | Live incident state: in memory, or in Redis | none |
| `state/archive.py` | Milestone snapshots (agents done, closed) into the incident history in Neo4j (`HistoryArchive`) | none |
| `tickets/gateway.py` | Ticket tools over MCP (agent `backend`): search open per channel, create, comment → `Ticket` | none |
| `tickets/matcher.py` | "Same issue?" score per open ticket: local cross-encoder (`ticket_matcher_model`, optional `matcher` extra), lexical fallback; `side_conflict` (A vs B never matches) | cross-encoder |
| `tickets/desk.py` | One ticket per issue: reuse the incident's / a matching open ticket, else raise one with related tickets. Writes the `ticket` section | none |
| `operator/reports.py` | Operator / SRE report → `Signal` (floor SEV4, answers and console alarms as evidence) | none |
| `operator/desk.py` | Report → incident → severity → ticket; SRE report → incident → severity; bridge on request | none |
| `operator/oncall.py` | On-call rota (`policies/oncall.yaml`) + paging with a per-channel dedupe window | none |
| `operator/context.py` | Voice context for the channels on screen; recent logs per channel | none |
| `conversations/store.py` | Console chat conversations: header + summary, append-only turns (memory or Redis, next to the incident state) | none |
| `conversations/service.py` | Create, append, context (summary + recent turns), rename, delete, compact, close; one writer per field, a lock per conversation | none |
| `conversations/scheduler.py` | Every `chat.compaction_interval_s` (20 min): compact open chats, close chats idle for `chat.idle_close_s` | none |
| `agents/compaction_agent.py` | Chat turns + summary so far → rolling summary; on close also a title and a short description (scrubbed, cut to size; template fallback) | Gemini |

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
  - The plan itself changes nothing: only the executor runs it, step by step, through the MCP dispatcher.
- **The executor never acts on its own say-so:**
  - It calls only the plan's tool for each step, through its own MCP endpoint (`executor` in tool_access.yaml);
    anything else is refused there. Reads run; every action waits for Approve / Reject on the SRE console.
  - Arguments come from code (the incident's channel, its own seat, the enum value the step names). The model fills
    only what is left, and only with values the tool's schema allows; an unknown argument makes the step manual.
  - A rejection, an expired approval or a guardrail refusal stops the run (no re-plan). A failed or unexpected step
    hands back to the troubleshooting agent, at most `agents.max_replans` times. One remediation per incident.
  - The browser may only decide approvals the executor is waiting on; the approver is the console seat.
- **Handoffs only route.** Jev judges what the request asks for; a table in code picks the agent; the request
  text never chooses an incident, a tool or an argument.
- **Rule changes are only proposed.** `apply()` refuses a proposal if:
  - a check found a problem: it lowers a floor, disables a SEV1/SEV2 rule, or changes the rule's kind
  - the rule set changed after the proposal was drafted

  Applying needs the approval pipeline, which isn't wired yet.
- **Only what a person reviewed is learned.** Closing is refused while a meeting summary waits for review. A closed
  incident goes into incident knowledge only with an approved summary or a closing note; otherwise it is archived
  but not learned. A summary approved after closing is learned then. The reviewer comes from the session.
- **Transcripts are untrusted.** The summarizer gets names and roles (never addresses), fenced; its draft is
  scrubbed of links and addresses, and a person approves it before anything relies on it.
- **Log lines, summaries and model output are untrusted.** They always reach a model fenced with `fence_untrusted`.
- **No duplicate tickets.** Before raising one, the ticket desk reads the channel's open tickets: one raised for
  this incident is reused without a model; otherwise the matcher's best score ≥ `ticketing.match_threshold` means
  the same issue (the report is added as a comment). A ticket about the other side (A vs B) never matches. A new
  ticket lists every other open ticket on the channel as related. Priority comes from severity, in code.
- **Operator and SRE reports never set their own severity.** The floor is SEV4; Jev rates the answers. A report that joins
  an open incident re-assesses it (severity never drops; no second bridge or plan).
- **Who gets paged is code:** the owning team's primary in `policies/oncall.yaml`; one page per channel per
  `operator.page_dedupe_s` (per process).

## When a service is missing, the backend degrades instead of failing

| Missing | Fallback |
|---|---|
| `TYPESAFE_API_KEY` | Gemini fallback, then the rule floor (flagged `needs_review`) |
| Gemini | Template bridge brief; plan from the runbook's numbered steps; template summary from the timeline (the SRE fills it in) |
| Redis | In-memory state, logged as an error (single process only) |
| Neo4j | No durable history, no topology / T1 graph data, local retrieval (runbook files + incident memory). Down after startup: history writes queue and replay | 
| MCP server | Bridge `failed` and the agent marked `failed` |
| Multiviewer (simulator) | The wall keeps its last frame and shows the link `stale`, then `offline`; the feed retries with backoff |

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
- Learning loop lines: `meeting transcript received`, `bridge ended`, `summary drafted` / `approved` / `marked failed`,
  `close refused: ...`, `incident closed`, `incident added to knowledge`, `closed incident recorded`. They carry ids,
  counts and flags, never transcript or summary text (`test_the_learning_loop_logs_each_step_and_never_the_transcript`).
- Operator desk lines: `operator report received` / `handled`, `open tickets on channel`, `duplicate check`,
  `ticket decided`, `on-call paged` / `page deduped`, `bridge requested from the console`, `voice context built`.
  Ids, scores and counts only, never what the operator said (`test_the_operator_desk_logs_each_step_...`).
- The cross-encoder: `uv sync --extra matcher` (sentence-transformers; the model downloads once). Without it the
  backend logs `cross-encoder unavailable: using the lexical matcher` and dedupes lexically.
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
| `POST /troubleshoot` | `TroubleshootRequest` (text, channel) → `TroubleshootAdvice` (plan, past incidents used). Nothing is opened or written |
| `POST /meetings/transcript` | `MeetingTranscript` from the voice agent (bearer `MEET_BOT_TOKEN` when set) → 202; the summarizer runs in the background |
| `GET /sre/summaries` | `SummaryForReview[]`: drafts waiting for review |
| `POST /sre/summaries/{id}` | `SummaryDecision` (the summary as approved, edited or not) → `SummarySection`; 409 if nothing is waiting |
| `POST /incidents/{id}/close` | optional `CloseIncidentRequest` (resolution note) → closed `IncidentState`; 409 while a summary waits for review or if already closed |
| `WS /events` | `ConsoleEvent` and `AlertEvent` frames (`type: "summary"` when a summary is drafted or approved) |
| `GET /operator/voice-context?channel=CH-04&channel=…` | `OperatorVoiceContext` (open incidents with ticket and bridge, latest health) |
| `POST /operator/reports` | `OperatorReport` → `ReportOutcome` (incident, severity, ticket, reused?, related); 502 if no ticket could be raised |
| `POST /operator/oncall` | `OnCallPageRequest` → `OnCallPageResult` (paged / deduped, team, person) |
| `POST /operator/bridge` | `BridgeRequest` → `BridgeResult` (`ready` / `creating` / `exists` / `failed` with the reason / `no_incident`) |
| `GET /operator/overview?layout=` | `OperatorSnapshot`: seat, multiviewer link, the layout (or a waiting wall), layouts, live bridges |
| `GET /operator/sources` · `WS /operator/sources/stream` | `SourceState[]` / `SourceStreamFrame` every multiviewer tick; alarms carry the open incident on their channel |
| `GET /operator/sources/{id}` | `SourceDetail`: pair, open incident, lip-sync / loudness history, the channel's recent log lines (untrusted) |
| `GET /channels/{channel}/logs?minutes=&limit=` | `ChannelLogs` from the detector window (messages are untrusted) |
| `POST /sre/approvals/{token}` | `ApprovalDecision` → `ActionResult`: the SRE console's Approve / Reject (HITL), relayed to MCP `/internal/approvals` with the console seat as approver (`approvals.py`, `clients/mcp_internal.py`) |
| `POST /sre/reports` | `IncidentReport` (SRE voice / chat via MCP `report_incident`) → `IncidentReportOutcome` (incident, merged?, severity, agents started) |
| `POST /handoff` | `HandoffRequest` (MCP `handoff`) → `HandoffResult` (route, answered / started / refused / no_route, advice) |
| `GET /incidents/{id}/brief` | → `IncidentLiveBrief`: plan, executor progress, approvals waiting (MIVA on the bridge reads it on every wake) |
| `GET /activity?limit=&incident_id=` | → `ActivityItem[]`, newest first |
| `WS /activity/stream` | the backlog (oldest first), then every new `ActivityItem` (the SRE console's live view) |
| `POST /sre/executor/approvals/{token}` | `ApprovalDecision` from the live view → `ActionResult`; 404 unless the executor is waiting on that token |

| `POST /conversations` | `NewConversation` → `ConversationInfo` (voice agent, when a chat starts) |
| `POST /conversations/{id}/turns` | `ConversationTurns` → `ConversationInfo` (a closed chat reopens) |
| `GET /conversations/{id}/context` | → `ConversationContext`: compacted summary + the turns after it, for the chat model |
| `GET /conversations/{id}` | → `ConversationDetail` (header + latest turns) |
| `GET /conversations?console=sre\|operator` | → `ConversationInfo[]`, newest first (the conversations widget) |
| `PATCH /conversations/{id}` | `RenameConversation` → `ConversationInfo` (the compaction agent never retitles it again) |
| `DELETE /conversations/{id}` | → 204 (turns and summary gone) |
| `POST /conversations/{id}/close` | → `ConversationInfo` closed, with the compaction agent's description |

The operator routes, `/sre/reports`, `/handoff`, `/incidents/{id}/brief` and the conversation writes (`POST /conversations`, `/turns`, `GET /context`) are for the MCP
server and the voice agent: bearer `MEET_BOT_TOKEN` when it is set. The consoles call the conversation list, detail,
rename, delete and close routes from the browser (CORS for `ui_origins`).
