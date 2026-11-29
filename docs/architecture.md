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
| simulator → backend | Pub/Sub push `/ingest` | `LogEvent` |
| backend → UI, voice agent | WS `/events` | incident + agent activity (voice agent uses it to speak first) |
| UI → backend | HTTP `/sre/overview`, `/sre/approvals/{token}`, SSE `/sre/chat` | `SreSnapshot`; approval decision (approver = signed-in seat); chat + drafted `WidgetSpec` (data, never code) |
| UI → backend (operator) | HTTP `/operator/overview`, `/operator/sources[/{id}]`, `/operator/approvals/{token}`, SSE `/operator/chat`; WS `/operator/sources/stream` | `OperatorSnapshot`, `SourceState` (multiviewer + probe sources: alarms, meters, tally), `SourceDetail`; chat with `ChatContext` (which source "this" is) |
| multiviewer / probes → backend | backend adapters (simulated) | wall layout + per-source alarms and metrics → `SourceState` |
| UI → voice agent | WS `/voice/{session}` | PCM audio, seat identity |
| UI → backend (logs) | HTTP `POST /ui/logs` | `UiLogBatch` of `UiLogRecord` (session/trace/incident ids; counts and timings, never chat text) |
| voice agent → backend | HTTP | `Utterance`, `Approval` (speaker from transport) |
| backend agents, voice agent → MCP server | MCP streamable HTTP `/mcp` | tool calls → `ActionResult` |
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

## Orchestration
`apps/backend/miva_backend/graph.py` (LangGraph): open_incident → voice_announce → severity → route → plan →
execute → (escalate) → review. Nodes are injected, so each agent also runs standalone.

## Incident lifecycle
1. **Detect:** simulator logs → backend `/ingest` → deterministic detector → `Signal` → orchestrator opens `Incident`.
2. **Converse:** backend emits the incident on `/events`; voice agent speaks first and collects operator context.
3. **Severity:** Jev Choice SEV1–4 (fallback: Gemini / human if low confidence).
4. **Route:** Jev Choice {source, playout, monitoring} → team via `policies/routing.yaml`.
5. **Plan:** planner builds a typed `Plan` from evidence + multimodal RAG (approved docs only).
6. **Execute:** executor calls MCP tools. Medium/high steps return `pending_approval`; the voice agent reads back,
   captures an identified speaker's yes/no, backend relays it to MCP `/internal/approvals`. Surprises → re-plan.
   If a human is needed: page the owning team + create a Meet bridge; the voice agent joins via the Meet transport.
7. **Learn:** scribe drafts review, runbook, alert rule, routing rule → owners approve → indexed in RAG.

## Safety model
- The MCP server is the **only** path to tools. Deny-by-default policy per tool, risk tiers, role-bound single-use
  expiring approval tokens, kill switch, per-incident action cap, audit of every request/decision.
- Approve / cancel / kill switch are **internal HTTP routes, not MCP tools**, so no model can call them.
- The approving speaker's identity and role come from the transport (console seat / Meet roster), never the model.
  Each `Speaker` carries a trust level; only HIGH (console seat) or MEDIUM (Meet, verified) may approve.
- "Wait"/"stop" cancels all pending actions for the incident.
- Logs, transcripts and screen text are fenced as untrusted input (`miva_contracts.untrusted`).
