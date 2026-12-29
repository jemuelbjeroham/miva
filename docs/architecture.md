# Architecture

![MIVA architecture: UI, voice agent, backend, MCP server, phone edge, data stores](images/architecture.png)

## Component boundaries
| From → To | Channel | Carries |
|---|---|---|
| simulator → backend | HTTP `POST /ingest/batch` every 2 s | `LogEvent`: per-component logs (source, playout, frame_sync, audio, encoder, probe, link) + one-off lines when something breaks or an alarm raises |
| backend → simulator | HTTP `GET /health` (polled) | `HealthSample` |
| backend ↔ Redis | redis protocol | live incident state (`IncidentState` sections, timeline stream, change pub/sub) |
| backend → Neo4j (history) | bolt, write-through graph-first (`graphstore/`), queued replay if down | every section as JSON on the `Incident` node + projections: `Decision`, `Plan`/`PlanStep`, `Action` (write-ahead, idempotency key), `Approval`, `Ticket`, `Meeting`, `Review`; milestone snapshots; open incidents rebuilt into Redis on restart |
| backend → Neo4j (topology, T1) | bolt | `Channel`/`Path`/`Component`/`Probe`/`Source` with time-versioned `HAS_PATH`/`INCLUDES`/`FEEDS`/`MONITORS` (valid_from / valid_to); `Alarm` episodes; `Change` |
| backend → simulator (inventory) | HTTP `GET /inventory/topology` (polled, new version only) | `Topology` (the CMDB stand-in) |
| backend → incident knowledge | `IncidentMemory` port (local JSONL; the fallback when no Neo4j) | `PastIncident`: issue + approved summary + metadata of closed, reviewed incidents |
| backend → Neo4j (retrieval) | bolt (`libs/graph`), read transactions (`rag/neo4j_index.py`) | Cypher 25 vector `SEARCH` per collection with the access filter in the query; incidents + `WorkNote`s; `DocImage` / `DocTable` of matched sections |
| MCP → backend (retrieval) | HTTP `POST /knowledge/search/incidents`, `/knowledge/search/documents` + `MEET_BOT_TOKEN` | `IncidentSearchRequest` / `DocumentSearchRequest` (`caller` = the MCP endpoint's agent) → `IncidentSearchResult` / `DocumentSearchResult` |
| backend → ingestion | HTTP `POST /ingest/incidents?trigger=learning_loop` + `MEET_BOT_TOKEN` (best effort on close) | `IncidentRecord` → `IngestionRun` |
| ingestion → Neo4j | bolt (`libs/graph`), one write transaction per source | graph + 4 vector collections: `incident_chunks`, `document_chunks`, `image_descriptions`, `table_chunks` |
| ingestion → Gemini | google-genai | `gemini-embedding-2` (768-d) for every chunk; `gemini_image_description_model` reads document images into text |
| voice agent → backend | HTTP `POST /meetings/transcript` + `MEET_BOT_TOKEN` | `MeetingTranscript` when MIVA leaves a bridge (names and roles, no addresses) |
| voice agent → backend | HTTP `POST /meetings/roster` + `MEET_BOT_TOKEN` | `BridgeRoster`: who is in the call (display names), MIVA's state; on change, every 30 s, and `ended` on leave. The consoles' live bridges list them, and keep a mitigated incident's bridge while its call is on |
| MCP → caller agent | HTTP `POST /calls` + `MEET_BOT_TOKEN` (tool `phone_call`, agent backend) | `PhoneCallRequest`: the on-call ladder as emails (never numbers), severity, channel, on-air, UNTRUSTED summary → `PhoneCallResult` |
| caller agent → Twilio | HTTPS REST (account SID + auth token); signed webhooks back when `caller.public_url` is set | outbound call with inline TwiML (the brief; "press 1" with a public URL); status polled or pushed |
| caller agent → backend | HTTP `POST /calls/events` + `MEET_BOT_TOKEN` | `PhoneCallEvent`: calling / answered / acknowledged / unreached → the incident timeline and MIVA's activity |
| phone edge → Kafka | Kafka protocol to `192.168.64.1:9094` (compose EDGE listener), idempotent producer, acks=all | the edge's outbox (`KafkaRecord`): CloudEvents structured mode, key = call_id or subject, header content-type `application/cloudevents+json`; at least once, resumes from `relay.json` |
| phone edge → listener | HTTP SSE `GET /events` + `PHONE_EDGE_TOKEN`, Last-Event-ID resume | direct `CloudEvent`s (low latency) |
| Kafka → listener | consumer group `miva-phone-listener`, topic `miva.call-events`, commit after recording | every `CloudEvent` (fills what the live stream does not carry) |
| listener → Redis → backend → UI | Redis keys `miva:phone:*`; HTTP `GET /phone/events`, WS `/phone/events/stream` (`sre.view`) | `PhoneEventItem` (each event once, with the lanes it came on), `PhoneListenerStats`, `PhoneEventFrame` |
| UI → backend (review) | HTTP `GET /sre/summaries`, `POST /sre/summaries/{id}`, `POST /incidents/{id}/close` | `SummaryForReview`, `SummaryDecision` (reviewer = session), `CloseIncidentRequest` |
| UI → backend (close review) | HTTP `GET /sre/close-reviews`, `POST /sre/close-reviews/{id}` | `CloseReviewItem`, `CloseDecision` (close / monitor + the edited details; who = session), `CloseOutcome` |
| MCP server → backend (close) | HTTP `POST /incidents/{id}/close-via-miva` + service token | `MivaCloseRequest` (MCP `close_incident`, SRE console agent, approved on the console; seat filled by code) |
| MCP server → backend (restart asked on the bridge) | HTTP `POST /incidents/{id}/execution/restart` + service token | `RestartRequest` → `RestartOutcome` (MCP `request_restart`, bridge agent only: the incident's next plan step on its own channel; the restart waits for Approve on the SRE console) |
| MCP server → backend (close asked on the bridge) | HTTP `POST /incidents/{id}/close-review` + service token | `CloseReviewRequest` → `CloseReviewRequestOutcome` (MCP `request_close`, bridge agent only: opens the close review on the SRE console, closes nothing; who asked = the endpoint) |
| MCP server → backend (ask again) | HTTP `POST /incidents/{id}/execution/resume` + service token | `ResumePlanRequest` → `ResumePlanOutcome` (MCP `resume_plan`, bridge + SRE console agents; who asked = the endpoint, filled by the MCP server) |
| backend → Jev | HTTPS `POST /v1/systemone` | severity judgments (state built from a `Signal`) |
| voice agent → backend | HTTP `GET /incidents/{id}/state?since=` | live incident state for MIVA on the bridge |
| backend → UI, voice agent | WS `/events` | `ConsoleEvent` (refetch hint), `AlertEvent` (SEV1 critical / SEV2 warning) |
| UI → backend | HTTP `/sre/overview`, `/sre/approvals/{token}`, `/conversations` | `SreSnapshot`; approval decision (approver = signed-in seat); conversations list / rename / delete / close |
| UI → backend (operator) | HTTP `/operator/overview`, `/operator/sources[/{id}]`; WS `/operator/sources/stream` (live by default; `VITE_OPERATOR_SOURCE=mock` for sample data) | `OperatorSnapshot`, `SourceState` (multiviewer + probe sources: alarms, meters, tally), `SourceDetail`; chat with `ChatContext` (which source "this" is) |
| simulator multiviewer → backend | HTTP `GET /multiviewer`, then WS `/multiviewer/stream` every tick (`multiviewer/feed.py`, reconnects) | `MultiviewerSnapshot`, `SourceState` (probe alarms + meters + `stream_url`); the backend adds the open incident per channel (`multiviewer/wall.py`) |
| UI → simulator | HTTP HLS `GET /live/{source}/index.m3u8` (hls.js; read-only, CORS) | the source's live low-res picture + sound; the selected tile is audible |
| UI → backend (live view) | WS `/activity/stream`, HTTP `GET /activity`, `POST /sre/executor/approvals/{token}` | `ActivityItem` (per incident; an executor action carries its approval card); Approve / Reject (approver = the console seat) |
| MCP server → backend | HTTP `/sre/reports`, `/handoff` + `MEET_BOT_TOKEN` | `IncidentReport` → `IncidentReportOutcome`; `HandoffRequest` → `HandoffResult` |
| voice agent → backend | HTTP `GET /incidents/{id}/brief` + `MEET_BOT_TOKEN` | `IncidentLiveBrief`: plan, executor progress, approvals waiting (MIVA on the bridge: re-read every `conversation.brief_refresh_s` = 3 s; each change goes to Live as a code-built line while she is engaged) |
| UI → voice agent | WS `/chat/{conversation_id \| new}` | `miva_contracts.chat` frames: message, close, plus the voice frames (context, transcript, ticket form, approval cards); `conversation` header with the stored turns |
| UI → voice agent | WS `/voice/{session}` | PCM audio both ways + `miva_contracts.voice` frames: console context (selected source, wall channels, on-screen alarms), transcript, ticket form, Send / Cancel taps, ticket result. Seat from the transport |
| voice agent → backend | HTTP `POST /context/pack` + `MEET_BOT_TOKEN` | `ContextRequest` (audience, the person's view, their message) → `ContextPack`: the context engine's sections for this reply |
| MCP server → backend | HTTP `/operator/reports`, `/operator/oncall`, `/operator/bridge`, `/channels/{ch}/logs` + `MEET_BOT_TOKEN` | operator tools hand their work to the backend's operator desk (`OperatorReport` → `ReportOutcome`, `OnCallPageResult`, `BridgeResult`, `ChannelLogs`) |
| MCP server → ticket system | simulated store / Jira Cloud REST v3 / ServiceNow Table API (`ticketing.system`) | `TicketDraft` → `Ticket`; search open tickets per channel |
| UI → backend (logs) | HTTP `POST /ui/logs` | `UiLogBatch` of `UiLogRecord` (session/trace/incident ids; counts and timings, never chat text) |
| voice agent → backend | HTTP | `Utterance`, `Approval` (speaker from transport) |
| backend agents, voice agent → MCP server | MCP streamable HTTP `/agents/<agent>/mcp` (backend, executor, meeting, operator, sre) | tool calls → `ActionResult`. The endpoint is the caller's identity: it sees and may call only its tools in `policies/tool_access.yaml` |
| SRE agent → MCP server (`miva-phone-mcp`) | MCP streamable HTTP `/phone/agents/<agent>/mcp` (sre) | the paired phone's 19 tools → `ActionResult`; same dispatcher (access, tiers, approvals, kill switch, audit). Reads run at once; dialling, answering, holding, hanging up, keypad tones and disconnecting wait for a person |
| phone edge → miva-wss | WebSocket `ws://<mac>:8070/phone/call-audio` + `PHONE_AUDIO_TOKEN`, one socket per call | `miva_contracts.call_audio`: `hello` (call id + subject, formats; never a number), `ready` (only for MIVA's own calls: a dial's brief, a call MIVA answered, a reconnect of one it joined; any other call gets `end` at once and MIVA stays off it), `flush`, `end`; binary mono s16le, 16 kHz up (the caller) / 24 kHz down (MIVA's voice) |
| SRE console agent → MCP (`miva-phone-mcp`) | `/phone/agents/sre/mcp` | get_number, dial_number (`message`: why MIVA calls; every dial's brief goes to miva-wss before it rings and marks the call as MIVA's), hang_up; the phone controls: phone_status, connect_bluetooth / disconnect_bluetooth, get_auto_answer / set_auto_answer (→ miva-wss); every action approved on the console |
| miva-wss → MCP (`miva-phone-mcp`) | `/phone/agents/phone_caller/mcp` | the caller agent's own call: answer_incoming_call (code decides), end_call (call id from the transport; hung up only after MIVA's goodbye has played out), ask_owner, take_message, press_menu_key (a call cue's one key: chosen by the local cue rule in code, never the model), fill_report / submit_report (a call cue's form: code checks each value; `ReportUpdate` → `ReportResult`) |
| listener → miva-wss | `GET /phone/calls/live`, `WS /phone/calls/{id}/listen` + `PHONE_AUDIO_TOKEN` | `LiveCalls`, `TapHello` + side-tagged PCM: listen only (the phone simulator's "Tap agent's call") |
| MCP server → miva-wss | HTTP `phone_audio.wss_url` + `PHONE_AUDIO_TOKEN` | `CallBrief`, `OwnerRequest`, `TakenMessage` → `CallDeskResult`; `GET/POST /phone/controls/auto-answer`: `AutoAnswerChange` → `AutoAnswerState` |
| miva-wss → miva-turn | WebSocket `ws://miva-turn:8080/turn` + `PHONE_AUDIO_TOKEN`, one per call (gemini voice only) | binary in: the caller, 16 kHz; text out: `TurnEvent` (speech_start / speech_end / turn_end / turn_hold, from Silero VAD + Smart Turn v3) → Gemini's activity_start / activity_end, barge-in, the impatience rule |
| miva-wss → Gemini Live / OpenAI Realtime | `phone_audio.voice` ("gemini": `gemini_model`, Gemini's VAD off; "openai": `openai_model`, its semantic VAD); `voice_fallback` at the start of a call | the call's audio both ways, the caller agent's tools |
| miva-wss → backend | HTTP `POST /phone/calls/frames` + `MEET_BOT_TOKEN` | `PhoneCallFrame[]`: each call's view (party masked) and live transcript turns → Redis → `WS /phone/calls/stream` |
| backend → miva-wss | HTTP `POST /phone/calls/{id}/owner-reply` + `PHONE_AUDIO_TOKEN` | `OwnerReply` (Take / Busy), who from the console session |
| UI → backend (phone controls) | HTTP `GET /phone/controls`, `POST /phone/controls/bluetooth`, `POST /phone/controls/auto-answer` | `PhoneControls` (the phone's Bluetooth link: which phone, calls ready; MIVA's auto-answer switch); `PhoneBluetoothAction`, `PhoneAutoAnswerChange`; who from the console session (sre.view / sre.act) |
| backend → MCP server (phone controls) | HTTP `POST /internal/phone/controls` + `MCP_INTERNAL_TOKEN` | `PhoneControlRequest` (phone_status / connect_bluetooth / disconnect_bluetooth, `by` the signed-in user) → `ActionResult`: a person's own control, run from the registry and audited (`person`), no approval (the press is the approval), not a tool, not stopped by the kill switch |
| backend → miva-wss (auto-answer) | HTTP `GET/POST /phone/controls/auto-answer` + `PHONE_AUDIO_TOKEN` | `AutoAnswerChange` → `AutoAnswerState`: the switch, kept in Redis (`<prefix>:phone:auto_answer`); `phone_audio.auto_answer` is only its default |
| MCP server → phone edge | HTTP `phone_edge_url` (:8050) + `PHONE_EDGE_TOKEN` | `miva_contracts.phone` / `events` models (`DialResult`, `CallActionResult`, `PhoneStatus`, `ContactList`, `CloudEvent`, `KafkaRelayStatus`); refusals become tool errors, numbers scrubbed |
| backend → MCP server | HTTP `/internal/*` + `MCP_INTERNAL_TOKEN` | approvals, cancel-all, kill switch |
| MCP server → simulator | HTTP `GET /pods`, `POST /pods/restart` | `ComponentStatus`, `RestartResult` (`check_pod_status`, `restart_pod`: the fix for a broken component) |
| MCP server → voice agent | HTTP `/meet/*` + `MEET_BOT_TOKEN` | in-call actions: chat send/read, screen-as-text, invite, end (`MeetActionResult`) |
| MCP server → Tavily, Google Calendar | HTTPS | `web_search*`; `meeting_create` (Calendar event + Meet link, invites emailed) |

All payloads are `libs/contracts` models.

## Voice agent (see `apps/voice-agent/README.md`)
Meet bot (Playwright + Chrome; in-page audio bridge on the Mac, PulseAudio on the VM) → parallel workers: VAD-gated
streaming transcription, diarization from Meet's active-speaker highlight + per-track audio (never voiceprints),
keyframe capture (pHash + colour + text-change, settle, rate limit). Gemini Live is connected **only** after
"MIVA, …", with context assembled on the fly (recent transcript + latest 3 redacted keyframes, 250 ms budget).
The transcriber gives exactly one final per speech segment, in order, even when the next segment starts before the
last one's final is back. On the bridge, Live's speech goes to a playback queue of its own, so its events (tool
calls, `interrupted`, turn complete) are handled as they arrive; an interruption or a person speaking over MIVA
drops the queued rest of that turn.

Console push-to-talk (`miva_voice/console/`): the operator or SRE presses talk; Gemini Live opens on the first
speech with that console's prompt and its agent's tools, plus a brief of what is on screen (fenced alarms) and
backend facts. It closes after 20 s without speech. Barge-in: speaking over MIVA makes Live's VAD send
`interrupted`; the session forwards an `interrupted` frame and the browser stops the reply audio it already queued
(Live streams faster than real time, so most of a reply sits in the browser's playback queue).

## Operator console voice: report → ticket
```
operator: "raise a ticket for this lip-sync" (an alarm MIVA can see)       "CH-05 sounds odd, raise a ticket" (not on screen)
  voice agent: ticket intake (code) ── prefilled from the console (channel, side, alarms)
    alarm on the console ──▶ ticket_from_alarm: code picks the alarm from the context frame and fills channel,
        side, symptom, since, on air (source tally), viewer impact, tried = nothing yet ──▶ readback straight away
    nothing on screen ──▶ MIVA asks one question at a time ──▶ ticket_form_update (code validates, next question)
    complete ──▶ readback ("is that right?"; corrections via ticket_form_update) ──▶ form card
           ──▶ operator's own "yes" (input transcription) or Send tap ──▶ ConfirmGate (code)
  MCP create_ticket (agent operator) ──▶ backend POST /operator/reports
    report ──▶ Signal(detector=operator_report, floor SEV4) ──▶ controller: open, or join the channel's incident
           ──▶ Jev severity (re-assessed when joined; never lowered) ──▶ policy actions (alert / bridge / plan)
    ticket desk: incident already has a ticket ─▶ reuse
                 open ticket on the channel for the same issue (cross-encoder score ≥ threshold; other side A/B
                 never matches) ─▶ reuse, add the report as a comment, no new ticket
                 otherwise ─▶ new ticket (priority from severity) listing the channel's other open tickets
    ──▶ ReportOutcome ──▶ ticket card + MIVA reads it back
```
`call_oncall_sre` pages the primary on call (`policies/oncall.yaml`) of the incident's owning team (else the
routing fallback), once per channel per 10 min, after the operator confirms. `create_bridge` runs the meeting
manager for the channel's open incident, never a second bridge, and waits up to `operator.bridge_wait_s` for the
real outcome: `ready` (Meet link), `failed` (the reason, e.g. Google Calendar not set up) or, still working,
`creating`. A failed bridge is never reported as on its way. `check_logs_of_channel` reads the detector window.

## SRE console voice: maximum access, human in the loop
The SRE console's talk button connects as agent `sre`: every MIVA tool (look: `check_pod_status`,
`check_logs_of_channel`, `ticket_search`, web; think: `troubleshoot` → the troubleshooting agent; act:
`restart_pod`, tickets, paging, bridges, meetings). `policies/tool_access.yaml` puts this agent under approval for
**every action**: any tool above read_only comes back `pending_approval` from the MCP dispatcher, whatever its tier.
```
SRE: "restart the source pods on CH-04"
  Live ─▶ restart_pod ─▶ MCP (agent sre) ─▶ pending_approval (token, readback, roles, tier)
  voice agent ─▶ approval card on the SRE console (`approval` frame); MIVA: "To proceed, please approve it on the console."
  SRE clicks Approve ─▶ voice agent ─▶ backend POST /sre/approvals/{token} (approver = the console seat, role from
    config until sign-in, HIGH trust) ─▶ MCP /internal/approvals ─▶ the action runs ─▶ card + MIVA report the result
  Reject ─▶ MCP /internal/approvals/{token}/reject: nothing runs. Speech never approves: only the button does.
```

## Console chat: the same agent in text, stored conversations
Both consoles also chat with MIVA (`WS /chat/{conversation_id | new}` on the voice agent, `miva_voice/console/chat.py`).
The chat is the console's voice agent in text: the same profile and MCP endpoint (agent `operator` or `sre`), the
same `ConsoleToolbox`, ticket form, ConfirmGate and approval cards (`console/controls.py` handles the taps for both
channels). A typed "yes" counts like a spoken one for the operator's ticket or page; on the SRE console every action
still waits for the Approve button, and typed text never approves. The model is `models.chat` in
`miva_config`: OpenAI `gpt-6-luna` first (chat completions, the same tool declarations as Live, reasoning off so
it calls tools), Gemini `gemini-3.8-flash` (google-genai) as the fallback when OpenAI refuses, only if no tool ran
yet, so an action is never repeated.
The reply streams: each model step is streamed (`generate_content_stream` / OpenAI `stream: true`); text goes to
the browser as `transcript` frames with `final: false`, each carrying the WHOLE reply so far (at most every
`chat.partial_every_s`), and the `final: true` frame ends it. Tool calls are collected from the same stream and run
when the step ends, so MIVA can say what it is about to do and call the tool in one turn. Structured output (the
backend agents: plans, verdicts, summaries) is not streamed: it is used only once it is complete and validated.

**Agent models.** Every text agent's model is set in one place, `miva_config` `AgentModels` (`Settings.models`):
a `primary` and a `fallback`, each `{provider: gemini | openai, model}`. `agents/llm.py` builds the client the
provider names (`build_llm`) and wraps the two (`agent_llm` -> `FallbackLLM`): on a refusal (quota / rate limit,
outage) the fallback answers, and after a quota refusal the primary rests until Google's retry time (at most
`llm.fallback_cooldown_s`). Defaults: Gemini primaries with fallback `gpt-5-nano`, except the console chat and
the troubleshooting agent: `gpt-6-luna` first, `gemini-3.8-flash` as their fallback. Without OPENAI_API_KEY the
agents are Gemini-only. Live voice, transcription, embeddings and
screen / image reading stay Gemini-only (`gemini_*_model`).
```
browser ─ message ─▶ voice agent chat session ─▶ backend POST /conversations/{id}/turns (stored)
                     context = POST /context/pack (context engine) + GET /conversations/{id}/context
                               (summary + recent turns) ─▶ Gemini
                     tool calls ─▶ ConsoleToolbox ─▶ MCP dispatcher (same checks and approvals as voice)
backend: compaction_agent every 20 min folds older turns into the summary (keeps the last 8 word for word)
close ─▶ voice agent finishes what is in flight ─▶ POST /conversations/{id}/close ─▶ compaction_agent writes the
         summary, a title (unless renamed) and a short description ─▶ ConsoleEvent "conversation" ─▶ widget
```
Conversations live next to the incident state (Redis, or memory), one writer per field (`conversations/service.py`).
The consoles list, open, rename and delete them on the conversations widget (backend `/conversations`, CORS for the
UI origins in `ui_origins`). Turns, summaries and descriptions are untrusted: fenced before a model reads them.

## Orchestration (see `apps/backend/README.md`)
`orchestrator/controller.py` (deterministic) runs `graph.py` (LangGraph) per incident: classify (Jev) → in
parallel, as `policies/severity.yaml` says: `alert_notifier`, `meeting_manager`, `troubleshooting_agent` →
finalize (archive). The troubleshooting branch is the **remediation graph**:
```
plan (troubleshooting agent: logs + runbooks + reviewed past incidents → checked plan)
  └▶ execute (executor agent, MCP endpoint `executor`, if severity.yaml `execute`)
        each step: code fills the arguments (channel, seat, the enum value the step names; a small Gemini model only
        for the rest, checked against the tool's schema) → MCP dispatcher
          read-only → runs at once            action → pending_approval → SRE console Approve / Reject (live view)
        rejected / expired / denied → stopped (a person or a guardrail said no: no re-plan)
        tool failed / result not as the plan expected → handed back
  └▶ replan (troubleshooting agent, with what already ran) → execute ...   at most `agents.max_replans` times
  ask again (MCP `resume_plan`, a person's request on the bridge or the SRE console) → execute from the step that
        expired / was rejected: the steps before it keep their results, a NEW approval is asked (the old token is
        never reused). Code checks it: same plan revision, not closed, not already running, ≤ `agents.max_resumes`.
```
Each agent writes only its own section of the incident state in Redis (`execution` belongs to the executor): every
step is a state write, so the consoles, MIVA on the bridge (`GET /incidents/{id}/brief` on every wake) and the
other agents see what is being done. Every agent start / finish (what it did, from the state it wrote: "created the
plan: 6 steps from RB-PLAYOUT-002"), every executor step, MIVA joining / leaving the bridge (`voice_agent`) and
MIVA's own decisions (`miva_system`: opened, rated, attached an alarm, awaiting / expired approvals, mitigated,
closed) also go to MIVA's activity feed (`WS /activity/stream`, Redis `miva:activity` + each incident's own list
`miva:activity:inc:<id>`): the SRE console's live view of the active incidents (a closed one leaves it), each item
named by the agent's code name, with Approve / Reject on the executor's actions and the incident's whole story
behind "N earlier steps" (`GET /activity?incident_id=`). Nodes are injected, so each agent also runs standalone.

**SRE console → incident:** `report_incident` (SRE voice / chat; MCP, SRE console approval) → `POST /sre/reports`
→ `Signal` (detector `sre_report`) → the same controller and Jev severity as a detected anomaly; on a channel with
an open incident the report joins it and re-triages it.
**Handoff:** the console agent's `handoff` tool (read-only: it only routes) → `POST /handoff` → Jev answers two
Nouls (wants a plan? wants the plan run?), a routing table in code picks the troubleshooting agent (advice, or the
incident's posted plan) or the executor (`controller.start_execution`: one remediation per incident at a time;
plans first if there is no plan). Keyword rules decide when Jev is unsettled or unavailable.

## Simulated estate (sim/broadcast-simulator, see its README)
6 channels × A/B paths (source → playout → frame_sync → audio → encoder, probe on the output), a shared satellite
link, a studio. Each of the 14 multiviewer sources is a real low-res stream (ffmpeg, open-licence clips) whose
picture and sound the chaos scenarios really break (`make chaos-encoder|playout|monitoring|lipsync|mute`). Probes
measure the media and raise alarms on the operator wall. The detector has no rules yet for the five demo faults,
so the first time one happens MIVA does not auto-detect it: the operator sees the alarm and raises a ticket with
MIVA, and the SRE fixes it on the bridge with `restart_pod`. The learning loop then turns the reviewed incident into
a rule. Any scenario can be aimed at another channel / side (`make gke-chaos S=encoder-crash CH=CH-07 SIDE=A`);
`source-loss` breaks the start of the chain. After T1 localises a fault, MIVA activity shows the walk along the path
(`traced CH-01 side A: source ✓ → playout ✓ → … → encoder ✗ → probe (…)`). An action a person asks MIVA for on the SRE
console or a bridge (e.g. restart the encoder), once approved, is put on the channel's open incident (backend
`actions/`, section `actions`): the close card, the ticket and the learning loop then know what fixed it. The pod-crash scenarios (`make chaos-pod-crash|pod-crash-both`, CH-11) are detected: CH-11's automatic
changeover unit puts the healthy side on air, and the router's protection report trips `channel_unprotected`
(one side lost, on air with no backup: SEV2 floor) or `channel_off_air` (nothing on air: SEV1 floor).

## Knowledge ingestion (apps/ingestion, see its README)
Two pipelines into one Neo4j graph:
- **Past incidents:** only `short_description` and `description` are recursively chunked and embedded. Every other
  detail is a property or relation of the Incident node.
- **Documents:** each document is split into text (semantic chunks), images (raw bytes in the graph, Gemini's
  description embedded) and tables (rows in the graph, row groups embedded).

Deterministic tagging links every chunk to Channel, Issue, System and Incident nodes, which is how documents relate
to incidents. Every chunk carries filter metadata and `labels` and `eval_split` for retrieval evals.

The ingestion service is separate: people and scripts call it or its CLI, and the backend's learning loop calls it
when a reviewed incident closes (with the incident's work notes: what the executor ran and saw, what the reviewed
summary says worked, what people asked MIVA to do on the console or bridge).

**The learning loop on the graph** (`POST /learn/incident`, `miva_ingestion/learning.py`, code only): the closed
incident's record names the system that was fixed (an approved `restart_pod`, from the plan or asked on the console
/ bridge, else what T1 localised), its symptoms (T1's + the rule's) and the fix as a `fix:<tool>:<system>` tag.
`miva_contracts.knowledge.same_issue` decides: the same system and the same rule or a shared symptom; the channel
never counts.
- **Known issue:** the learned incident gets `AFFECTS` to the new channel (marked `recurrence`, kept through its
  re-ingest), the new incident is `RECURRENCE_OF` it and `TRACKED_IN` its ticket; nothing is embedded again.
- **New issue:** the facts go to the graph (Incident, Channel, Symptom, System, Ticket, Team, Component, work notes)
  and the description is chunked, embedded and tied to the Incident (`CHUNK_OF`).
Each step is narrated on MIVA activity (agent `learning_loop`); a closed incident leaves the widget 15 s after the
learning loop's last line (3 min after its last step when nothing was learned), so closed incidents never pile up.
The first time, MIVA does not restart anything on its own: a plan step that restarts a system must be for the system
T1 localised (a playout runbook is never the plan for an encoder fault) and backed by an approved runbook that covers
that system or a learned incident whose fix it was, else findings only (code, `_gate`). A person then asks MIVA on
the bridge ("MIVA, restart the encoder": MCP `request_restart`, bridge agent only, refused in code unless someone said
it); it becomes the incident's next plan revision, the restart waits for Approve on the SRE console, and once it ran
it is the fix the learning loop records. Next time, when T1 is confident and a retrieved past incident is the same
issue with a recorded fix, the troubleshooting agent's plan is that fix on the new channel (no model; it cites the
incident; the actions still wait for approval). `GET /knowledge/incidents` / `make gke-learned` lists what was learned; `DELETE
/knowledge/incidents/{id}` / `make gke-forget INC=…` forgets one (chunks, notes, relations; the history stays). Every chunk, Document, image and table carries an `access_level` (front matter or a
`<file>.meta.yaml` sidecar, else the default for its `doc_type`).

## Knowledge retrieval (backend `rag/`)
One retriever (`rag/retriever.py`), two searches, the same steps:

    query ─▶ caller's access levels (policies/knowledge_access.yaml) ─▶ vector top 10 (access filter in the query)
          ─▶ cross-encoder rerank (local, `rerank_model`; lexical fallback) ─▶ drop chunks under the relevance floor
          ─▶ top 5 sources ─▶ gather by metadata: incidents' work notes + resolution | documents' section images + tables

- **Past incidents** (`search_incidents`): the troubleshooting agent's evidence, gathered by code before the model
  runs (`agents/evidence.py`). Context assembly (`rag/context.py`): issue, description, work notes in order, root
  cause, resolution, documents it was resolved with.
- **Documents** (`search_documents`): the troubleshooting agent asks for them itself (`TroubleshootTurn`), at most
  `agents.max_doc_searches` (2) times per plan, enforced in code. Document text, image descriptions and table rows
  are searched together. Each hit document comes back with the images and tables of the sections that matched
  (the raw images go to the model too, up to `agents.doc_images_to_model`).
- **Not enough supporting documents:** if the agent searched and nothing reached the relevance floor, code refuses a
  plan and posts **findings only** (`troubleshooting.status = "findings"`: what it found, what it could not find).
  The executor has nothing to run. The findings are in the shared incident state, so the bridge agent (incident
  brief), the SRE and operator consoles (voice context) and their chat all see them.
- **Access:** `caller` is set by code from the transport: `system` (MIVA's own workflow: every level), `sre` /
  `operator` (the console's MCP endpoint). A signed-in seat's role narrows it further. Operators never receive
  engineering documents (runbooks, vendor notes); only MIVA's own workflow reads `restricted`.
- **Console tools:** `search_past_incidents` and `search_documents` (MCP, read-only), on both consoles, voice and
  chat. The model never chooses the caller: it is not a tool argument.
- **Index:** `Neo4jKnowledgeIndex` when Neo4j and Gemini are configured, else `LocalKnowledgeIndex` (runbook files +
  local incident memory). `MemoryKnowledgeIndex` serves tests and the offline retrieval eval.
- **Evals:** `evals/ranking.py` is the metrics adapter (recall@k, precision@k, nDCG@k, MRR, hit@k, graded relevance
  from ids or the chunks' eval labels, TREC run / qrels export); `make eval COMPONENT=retrieval [MODE=live]`.

## Sign-in and access control
- **Who:** local MIVA accounts (username + password, scrypt) now; SSO (OIDC authorization code + PKCE) to the
  organisation's identity provider is provisioned (`auth.sso_enabled`, issuer, client id; the client secret in
  `.env`). SSO users are created at their first sign-in, and their role follows their IdP group
  (`auth.sso_group_roles`; no MIVA group, no access). First start: the bootstrap admin `admin` / `admin`, which the
  console asks to change.
- **Where:** users are `(:Person:User)` nodes in Neo4j (deleting a user keeps the Person for audit, without
  credentials); sessions in Redis (8 h, httpOnly cookie, CSRF token per session).
- **What each role may do** (`policies/permissions.yaml`, deny by default): admin everything, including Config >
  User management; sre the SRE console and the operator console read-only; operator the operator console. The
  backend middleware checks every request and WebSocket; the UI hides what the backend would refuse.
- **Identity in every action:** approvals (approver = the signed-in user, approving as their role's approver role;
  `StepRun.decided_by`, `(:Approval)-[:APPROVED_BY]->(:User)`), triage decisions, summary approvals, closing,
  alert acks and rule proposals carry "Name (username)". Audit log lines (`miva.audit`) for every sign-in and
  change.
- **Voice / chat:** the console gets a one-minute, single-use ticket (`POST /auth/ws-ticket`, only for a console
  the role can act on) and opens the voice agent's socket with it; the voice agent takes the user and console from
  the ticket and approves on their behalf with a signed act-as assertion (`AUTH_SECRET`, shared by both services).
- **Services:** the shared service token still authenticates service-to-service calls (never user management).

## Duplicate check and incident watcher
- **Duplicate check** (`triage/`, detector alarms only; operator / SRE reports keep their own join): the same rule
  repeating on the channel is attached silently. Otherwise T1 looks (no episode written) and the gate compares
  the alarm with the open incidents in scope (same channel and side, or T1's blast radius; the other side of a
  channel whose backup T1 calls degraded, or of an incident already on both paths; an incident whose ticket is
  closed in the ticket system is not a candidate): the same T1 suspect -> duplicate; the other side of a degraded
  channel -> duplicate in code (one outage on both paths: the incident's situation then covers both, and no second
  bridge); cross-encoder
  ≥ 0.85 -> duplicate, ≤ 0.30 -> new; in between Jev answers two nouls (`same_problem`, `new_symptom`) and a
  table in code decides; still unsettled -> ambiguous.
  - duplicate: attached to the incident as evidence (severity can only go up); notice "ignored" with
    [Not a duplicate: raise ticket] (an override opens the incident and forces a new ticket).
  - new: incident + ticket (priority from its severity); notice "opened".
  - ambiguous: notice with [Same as INC-x] / [New issue]. Nobody answers: on air or SEV1-2 → opened
    provisionally after 90 s with no second bridge until confirmed ([Confirm new issue] / [Same as …: merge]);
    otherwise attached after 5 min. Repeats fold into the same notice.
  - one bridge per channel: an incident MIVA opens on its own on a channel whose open incident already has a
    bridge shares that bridge (the meeting manager); a bridge a person asks for (confirmed new issue) is its own.
- **Incident watcher** (`watcher/`, always running, one leader through a Redis lock): every 10 s, every open
  incident: health of its scope (T1 observations) → mitigated after 60 s healthy, relapse back to its status and a
  re-plan; T1 again (look only) → a changed localisation is written, findings + newly confident → re-plan;
  approvals waiting > 3 min → page + notice; the ticket's status every minute → closed outside MIVA is noted.
  It writes the `watch` section (graph, bridge brief, consoles' context) and applies the duplicate check's
  defaults.
- **Close review** (`closing/`, the close desk, no model): when the watcher marks an incident mitigated, MIVA writes
  what was done (the executor's steps, who approved each action) to the ticket and asks the SRE in a pop-up on the
  console: the incident's details, editable (the meeting summary's draft when there was a bridge, else a draft code
  builds from the incident), with **Close** and **Monitor**. Close: the details become the reviewed summary (the
  meeting summary approved with the edits, or recorded as reviewed when there was no bridge), the incident closes,
  its ticket closes, and the learning loop takes it in. Monitor: it stays open (mitigated) and watched, the edits are
  kept, the ticket says so; it is closed later from the console's "Under monitoring" bar or by asking MIVA (MCP
  `close_incident`, approved on the console). While MIVA is still on the bridge with no summary yet, Close waits
  (the summary is written when she leaves, then reviewed in the same card). Someone on the bridge can ask MIVA to
  close it (MCP `request_close`, the meeting agent only): the same card opens on the SRE console at once, Monitor
  works there now and Close after the call. A relapse withdraws the question; the
  next mitigation asks again. Closing an incident any way closes its ticket. Notices: GET /sre/triage, POST /sre/triage/{id} (who: the session), POST /sre/triage/dismiss-all
  (every open notice settled the way MIVA decided it: an ambiguous one takes its default, any other is dismissed),
  POST /sre/triage/{id}/revert (once: a dismissed notice opens again; an ambiguous one's same / new issue swap).
  On the SRE console they are a bell in the top bar with a side panel; its History tab is GET /me/history, what
  the signed-in person did (decisions, Dismiss all, reverts, approvals), with Revert or "Ask MIVA".

## Context engine (live context for the user-facing agents)
`miva_backend/context/`. The console agents (the SRE console's MIVA and the operator console's MIVA, by chat and by
voice) get their live context from one place, and only the part each needs.
```
refresh loop (context.refresh_s = 2 s, sooner on any console event) ─▶ live picture: the SRE snapshot (incidents,
    approvals, bridges, channels, KPIs, trend, activity) + MIVA's triage notices, always ready
voice agent, every chat reply / push-to-talk ─▶ POST /context/pack {audience, view, query}
    view: the SRE dashboard's widgets + range (+ "notices" when the panel is open), or the operator's selected /
          alarmed channels; the incident the person has open
    query: what the person just typed (matched by code, never obeyed)
engine ─▶ policies/context_profiles.yaml for the audience:
    always      summary + the open-incident index (so "what is open?" is never answered blind)
    on_screen   the sections behind the widgets on the person's dashboard
    on_mention  words in the message ("approval", "bridge", "mttr", ...)
    focus       detail for incidents (INC-…) and channels (CH-…) named or open on screen
    allowed     the ceiling per audience (the operator's MIVA never gets approvals, KPIs or activity)
    budget      lower-priority sections are left out first and named in `available`
```
Selection is deterministic code. Sections are built from MIVA's state; the voice agent fences the whole pack as
untrusted before a model sees it. Found in the live run that motivated it: the dashboard showed three open
incidents and the SRE console's MIVA said none (it was only given facts for the channels on the screen).

## Caller agent (apps/caller-agent, see its README)
An incident that pages (`severity.yaml` `page`: SEV1 / SEV2) starts the backend `caller_agent` next to the bridge
(SEV1; SEV2 on request) and the plan. It is code, not a model:

1. It finds the owning team, then that team's primary and secondary from `oncall.yaml`.
2. It calls MCP `phone_call`, which gets policy, the kill switch, limits and the audit like any other tool.
3. The MCP server hands the call to the caller agent service.

The caller agent looks up numbers in its private `policies/phone_directory.yaml` (gitignored) and phones the people
in order through Twilio. MIVA speaks a fixed brief built from the incident's fields; the summary is cleaned before
it is read out.

- **No public URL:** a person counts as reached when they answer.
- **With `caller.public_url`:** the person presses 1 to take the incident. The keypad webhook checks Twilio's
  signature.
- **No answer, busy or failed:** MIVA phones the next person.

Progress comes back as `POST /calls/events` and goes on the incident timeline. A provisional incident holds its
call, as it holds its bridge, until a person confirms it. Re-triage never places a second call, and the caller
agent dedupes per incident. `caller.enabled` is False by default, so the MCP server only logs the call.

## Incident lifecycle
1. **Detect:** simulator logs (pushed) + health (polled) → per-channel window → rule engine
   (`policies/detection_rules.yaml`, no LLM) → `Signal`. One signal per (rule, channel) per cooldown.
2. **Open or merge:** a repeat or related signal on a channel with an open incident joins it; a worse rule floor
   re-triages it and starts only the agents that have not run.
2b. **Localise (T1, no model):** the correlator reads the latest line per system on the channel's paths and the
   output probe, applies `policies/correlation_rules.yaml` over the topology, and writes the `situation`: suspect
   component, fault domain, confidence (confident at ≥ 0.7), blast radius, redundancy, recent upstream changes; a
   maintenance window suppresses it. Repeats extend one alarm episode in the graph.
3. **Severity:** Jev answers four judgments (on air now / soon / redundancy lost / monitoring only); a truth
   table in code picks SEV1–4; unsettled → Gemini → conservative label; never below the rule's floor.
3b. **Route (owning team):** the rule's fault domain, else a confident T1's (no model). Otherwise (operator / SRE
   reports, inconclusive T1) the router agent asks Jev a Choice over source / playout / monitoring with a
   companion Noul (does the incident show where the fault is?); code settles it at noul ≥ 0.7 and top domain
   ≥ `routing_min_probability`; else Gemini (prompt `router`), else routing.yaml's `fallback_team`, marked
   for review. The team always comes from routing.yaml; the verdict is `detection.routing`. It runs before the
   fan-out, so the bridge invitees and the call ladder use it.
4. **Act in parallel:** SEV1 critical alert (red glow + sound) / SEV2 warning; SEV1 bridge (invitees from
   `routing.yaml` + `people.yaml`, MCP `meeting_create`, voice agent joins; a SEV2 gets one only when a person asks:
   the SRE console chat's `create_bridge`, approved on the console, or the operator desk); SEV1–3 initial troubleshooting plan
   (logs + the 5 most similar past incidents with work notes + up to 2 document searches → checked
   `TroubleshootingPlan`, or findings only when no supporting document is relevant enough).
5. **Act only when MIVA knows (code, not prompt):** T1 confident + an approved runbook that covers it → the plan
   is the runbook's steps, no model call (T3 is skipped). Otherwise Gemini plans from the evidence and its document
   searches. A plan is posted ready to run only if a runbook or past incident it retrieved supports it AND MIVA is
   confident (T1 confident or the plan's own confidence high); anything else becomes findings only (what it found,
   what it could not), shared on the incident, and nothing runs until a person asks.
6. **Plan → execute → re-plan:** the executor runs the plan step by step through its own MCP endpoint. Reads run
   at once; every action returns `pending_approval` and waits for Approve / Reject in the SRE console's live view
   (the backend relays it to MCP `/internal/approvals` with the console seat as approver). A failed step or one
   whose result does not match the plan hands back to the troubleshooting agent for a revised plan.
7. **Learn:** when MIVA leaves the bridge the voice agent posts the transcript; the `summarizer` drafts an
   `IncidentSummary` (pending review). An SRE reads, edits and approves it in the SRE console; it is stored on the
   incident. Closing the incident (refused while a summary waits for review) puts the issue + approved summary +
   metadata (rule, channel, severity, domain, team, duration, plan citations) into incident knowledge and archives
   the incident. The troubleshooting agent then finds it for the next similar incident, or when someone asks it
   to troubleshoot an issue (`POST /troubleshoot`), and cites what worked. Only reviewed material is learned.
   With Neo4j, the closed incident is also sent to the ingestion service's learning loop (known issue: linked to
   the new channel; new issue: learned) and retrieved from the graph next time.
   The scribe (on approval) drafts from the same summary, into the `scribe` section: a runbook (steps naming
   only known tools), an alert rule change (a request handed to the rule editor: a pending proposal with its dry
   run) and a routing change (team from routing.yaml). Drafts only: publishing a runbook (`publish_runbook`)
   and applying a rule or routing change need a person (approval pipeline: to be wired).
   Detector rule changes from chat / voice are proposals with a dry run; applying one needs an approval.

## Safety model
- The MCP server is the **only** path to tools. Deny-by-default policy per tool, risk tiers, role-bound single-use
  expiring approval tokens, kill switch, per-incident action cap, audit of every request/decision.
- **Tool access per agent** (`policies/tool_access.yaml`, `miva_mcp/guardrails/access.py`): the meeting agent, the
  operator agent, the SRE agent and the backend each have their own MCP endpoint and see only their tools; the
  dispatcher refuses any other (agent, tool) pair. Every listed tool must also have a risk tier in `actions.yaml`.
- **Executor actions need a person too** (`executor` agent, `approval: {actions: true}`): reads run, anything else
  waits for Approve on the SRE console. The browser may only decide tokens the executor is waiting on
  (`POST /sre/executor/approvals/{token}`); the executor never chooses a tool (the checked plan does) and never
  guesses an argument (unknown → the step is left to a person).
- **SRE console actions need the console's Approve button** (`approval: {actions: true}` in tool_access.yaml):
  the token is single use, expires after `approval_token_ttl_seconds` (300 s), is bound to approver roles, and the
  approver is the console seat, never a model or a spoken "yes".
- **Operator confirmation is code**: a ticket or an on-call page from the console goes out only after the
  operator's own transcribed "yes" or a tap on Send, never because the model says they agreed.
- Approve / cancel / kill switch are **internal HTTP routes, not MCP tools**, so no model can call them.
- The approving speaker's identity and role come from the transport (console seat / Meet roster), never the model.
  Each `Speaker` carries a trust level; only HIGH (console seat) or MEDIUM (Meet, verified) may approve.
- "Wait"/"stop" cancels all pending actions for the incident.
- Logs, transcripts and screen text are fenced as untrusted input (`miva_contracts.untrusted`).
