# Architecture

```
   MIVA UI (apps/ui): SRE + operator    Google Meet
   wall / mic / approvals / widgets          |
        |  WS audio            \             | (Meet transport: headless Chrome)
        v                       \            v
   MIVA Voice Agent (apps/voice-agent) — Gemini Live: barge-in, diarization, screen frames
        |  events / utterances / approvals          |  MCP (read-only + requests)
        v                                           v
   MIVA Backend (apps/backend) — FastAPI hub  --MCP-->  MIVA MCP Server (apps/mcp-server)
     ingest + detectors -> graph.py (LangGraph)          dispatcher: policy · approvals · kill switch
     Severity (Jev) -> Router (Jev) -> Planner             · limits · audit
       (Gemini + RAG) -> Executor (small Gemini)          adapters -> simulator / pager / Meet / chat
     Scribe (learning loop) · RAG (Firestore vector)         |
     Meet REST (create bridge, transcripts)                  v
        ^                                   Broadcast simulator (sim/broadcast-simulator)
        +------------- Pub/Sub logs ------------------------+
```

## Component boundaries
| From → To | Channel | Carries |
|---|---|---|
| simulator → backend | HTTP `POST /ingest/batch` (Pub/Sub push later) | `LogEvent` |
| backend → simulator | HTTP `GET /health` (polled) | `HealthSample` |
| backend ↔ Redis | redis protocol | live incident state (`IncidentState` sections, timeline stream, change pub/sub) |
| backend → Firestore | Firestore API | incident history (`IncidentState`, again on close with summary + closure) |
| backend → incident knowledge | `IncidentMemory` port (local JSONL now; RAG later) | `PastIncident`: issue + approved summary + metadata of closed, reviewed incidents |
| voice agent → backend | HTTP `POST /meetings/transcript` + `MEET_BOT_TOKEN` | `MeetingTranscript` when MIVA leaves a bridge (names and roles, no addresses) |
| UI → backend (review) | HTTP `GET /sre/summaries`, `POST /sre/summaries/{id}`, `POST /incidents/{id}/close` | `SummaryForReview`, `SummaryDecision` (reviewer = session), `CloseIncidentRequest` |
| backend → Jev | HTTPS `POST /v1/systemone` | severity judgments (state built from a `Signal`) |
| voice agent → backend | HTTP `GET /incidents/{id}/state?since=` | live incident state for MIVA on the bridge |
| backend → UI, voice agent | WS `/events` | `ConsoleEvent` (refetch hint), `AlertEvent` (SEV1 critical / SEV2 warning) |
| UI → backend | HTTP `/sre/overview`, `/sre/approvals/{token}`, `/conversations` | `SreSnapshot`; approval decision (approver = signed-in seat); conversations list / rename / delete / close |
| UI → backend (operator) | HTTP `/operator/overview`, `/operator/sources[/{id}]`, `/operator/approvals/{token}`; WS `/operator/sources/stream` | `OperatorSnapshot`, `SourceState` (multiviewer + probe sources: alarms, meters, tally), `SourceDetail`; chat with `ChatContext` (which source "this" is) |
| multiviewer / probes → backend | backend adapters (simulated) | wall layout + per-source alarms and metrics → `SourceState` |
| UI → voice agent | WS `/chat/{conversation_id \| new}` | `miva_contracts.chat` frames: message, close, plus the voice frames (context, transcript, ticket form, approval cards); `conversation` header with the stored turns |
| UI → voice agent | WS `/voice/{session}` | PCM audio both ways + `miva_contracts.voice` frames: console context (selected source, wall channels, on-screen alarms), transcript, ticket form, Send / Cancel taps, ticket result. Seat from the transport |
| voice agent → backend | HTTP `GET /operator/voice-context` + `MEET_BOT_TOKEN` | `OperatorVoiceContext`: open incidents, tickets, bridges, health for the channels on screen |
| MCP server → backend | HTTP `/operator/reports`, `/operator/oncall`, `/operator/bridge`, `/channels/{ch}/logs` + `MEET_BOT_TOKEN` | operator tools hand their work to the backend's operator desk (`OperatorReport` → `ReportOutcome`, `OnCallPageResult`, `BridgeResult`, `ChannelLogs`) |
| MCP server → ticket system | simulated store / Jira Cloud REST v3 / ServiceNow Table API (`ticketing.system`) | `TicketDraft` → `Ticket`; search open tickets per channel |
| UI → backend (logs) | HTTP `POST /ui/logs` | `UiLogBatch` of `UiLogRecord` (session/trace/incident ids; counts and timings, never chat text) |
| voice agent → backend | HTTP | `Utterance`, `Approval` (speaker from transport) |
| backend agents, voice agent → MCP server | MCP streamable HTTP `/agents/<agent>/mcp` (backend, meeting, operator, sre) | tool calls → `ActionResult`. The endpoint is the caller's identity: it sees and may call only its tools in `policies/tool_access.yaml` |
| backend → MCP server | HTTP `/internal/*` + `MCP_INTERNAL_TOKEN` | approvals, cancel-all, kill switch |
| MCP server → simulator | HTTP | adapter calls |
| MCP server → voice agent | HTTP `/meet/*` + `MEET_BOT_TOKEN` | in-call actions: chat send/read, screen-as-text, invite, end (`MeetActionResult`) |
| MCP server → Tavily, Google Calendar | HTTPS | `web_search*`; `meeting_create` (Calendar event + Meet link, invites emailed) |

All payloads are `libs/contracts` models.

## Voice agent (see `apps/voice-agent/README.md`)
Meet bot (Playwright + Chrome; in-page audio bridge on the Mac, PulseAudio on the VM) → parallel workers: VAD-gated
streaming transcription, diarization from Meet's active-speaker highlight + per-track audio (never voiceprints),
keyframe capture (pHash + colour + text-change, settle, rate limit). Gemini Live is connected **only** after
"MIVA, …", with context assembled on the fly (recent transcript + latest 3 redacted keyframes, 250 ms budget).

Console push-to-talk (`miva_voice/console/`): the operator or SRE presses talk; Gemini Live opens on the first
speech with that console's prompt and its agent's tools, plus a brief of what is on screen (fenced alarms) and
backend facts. It closes after 20 s without speech.

## Operator console voice: report → ticket
```
operator: "CH-04 looks wrong, raise a ticket"
  voice agent: ticket intake (code) ── prefilled from the console (channel, side, alarms)
    MIVA asks one question at a time ──▶ ticket_form_update (code validates, says what to ask next) ──▶ form card
    complete ──▶ readback ──▶ operator's own "yes" (input transcription) or Send tap ──▶ ConfirmGate (code)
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
manager for the channel's open incident, never a second bridge. `check_logs_of_channel` reads the detector window.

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
still waits for the Approve button, and typed text never approves. The model is Gemini (`gemini_chat_model`,
google-genai with the same tool declarations as Live).
```
browser ─ message ─▶ voice agent chat session ─▶ backend POST /conversations/{id}/turns (stored)
                     context = backend facts + GET /conversations/{id}/context (summary + recent turns) ─▶ Gemini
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
finalize (archive). Each agent writes only its own section of the incident state in Redis; MIVA on the bridge
reads that state. Nodes are injected, so each agent also runs standalone.

## Incident lifecycle
1. **Detect:** simulator logs (pushed) + health (polled) → per-channel window → rule engine
   (`policies/detection_rules.yaml`, no LLM) → `Signal`. One signal per (rule, channel) per cooldown.
2. **Open or merge:** a repeat or related signal on a channel with an open incident joins it; a worse rule floor
   re-triages it and starts only the agents that have not run.
3. **Severity:** Jev answers four judgments (on air now / soon / redundancy lost / monitoring only); a truth
   table in code picks SEV1–4; unsettled → Gemini → conservative label; never below the rule's floor.
4. **Act in parallel:** SEV1 critical alert (red glow + sound) / SEV2 warning; SEV1–2 bridge (invitees from
   `routing.yaml` + `people.yaml`, MCP `meeting_create`, voice agent joins); SEV1–3 initial troubleshooting plan
   (logs + runbooks + past incidents → checked `TroubleshootingPlan`).
5. **Plan → execute:** executor calls MCP tools; medium/high steps return `pending_approval`; the voice agent
   reads back and captures an identified speaker's yes/no; backend relays it to MCP `/internal/approvals`.
6. **Learn:** when MIVA leaves the bridge the voice agent posts the transcript; the `summarizer` drafts an
   `IncidentSummary` (pending review). An SRE reads, edits and approves it in the SRE console; it is stored on the
   incident. Closing the incident (refused while a summary waits for review) puts the issue + approved summary +
   metadata (rule, channel, severity, domain, team, duration, plan citations) into incident knowledge and archives
   the incident. The troubleshooting agent then finds it for the next similar incident, or when someone asks it
   to troubleshoot an issue (`POST /troubleshoot`), and cites what worked. Only reviewed material is learned.
   Later: the scribe drafts runbook / alert rule / routing rule changes from the same summary; RAG replaces the
   local incident knowledge behind the same `IncidentMemory` port.
   Detector rule changes from chat / voice are proposals with a dry run; applying one needs an approval.

## Safety model
- The MCP server is the **only** path to tools. Deny-by-default policy per tool, risk tiers, role-bound single-use
  expiring approval tokens, kill switch, per-incident action cap, audit of every request/decision.
- **Tool access per agent** (`policies/tool_access.yaml`, `miva_mcp/guardrails/access.py`): the meeting agent, the
  operator agent, the SRE agent and the backend each have their own MCP endpoint and see only their tools; the
  dispatcher refuses any other (agent, tool) pair. Every listed tool must also have a risk tier in `actions.yaml`.
- **SRE console actions need the console's Approve button** (`approval: {actions: true}` in tool_access.yaml):
  the token is single use, expires after `approval_token_ttl_seconds` (120 s), is bound to approver roles, and the
  approver is the console seat, never a model or a spoken "yes".
- **Operator confirmation is code**: a ticket or an on-call page from the console goes out only after the
  operator's own transcribed "yes" or a tap on Send, never because the model says they agreed.
- Approve / cancel / kill switch are **internal HTTP routes, not MCP tools**, so no model can call them.
- The approving speaker's identity and role come from the transport (console seat / Meet roster), never the model.
  Each `Speaker` carries a trust level; only HIGH (console seat) or MEDIUM (Meet, verified) may approve.
- "Wait"/"stop" cancels all pending actions for the incident.
- Logs, transcripts and screen text are fenced as untrusted input (`miva_contracts.untrusted`).
