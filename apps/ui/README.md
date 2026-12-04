# MIVA UI

The web consoles (React 19 + Vite + TypeScript). It is the only component outside the uv workspace.

| Route | Console |
|---|---|
| `#/sre` (default) | **SRE console**: incident overview, live bridges, MIVA activity (live per incident, from the backend's `WS /activity/stream`, with Approve / Reject on the executor's actions), approvals, meeting summaries to review, custom widgets, chat and push-to-talk |
| `#/operator` | **Operator console**: the multiview wall. It mirrors the multiviewer's layout and every source with its alarms and meters. It also has a source list, alarms, approvals for this desk, and chat and push-to-talk scoped to the selected source |
| `#/operator/source/<id>` | One source in focus: its A/B pair, readings, lip-sync history, timeline, and a MIVA conversation about that source |

```bash
cd apps/ui && npm install
npm run dev        # http://localhost:5173 (also: make ui)
npm test           # vitest (also: make ui-test, which also type-checks)
npm run typecheck
npm run build
npm run fixtures   # re-export contract fixtures after an intended wire change
```

## Data: mock now, backend later

All I/O goes through the ports in [src/adapters/ports.ts](src/adapters/ports.ts). The concrete adapters are
picked once, in [src/adapters/index.ts](src/adapters/index.ts). Components never construct adapters.

| Port | What it is | `mock` (default) | `live` |
|---|---|---|---|
| `SreDataSource` | SRE overview, approvals, alert acks, meeting summaries to review, change events | `MockSreData` | `HttpSreData` |
| `LayoutStore` | SRE dashboard layout | `LocalLayoutStore` (this browser) | same, until a per-user store exists |
| `SourceFeed` | **Every multiviewer source**: alarms, meters, tally, thumbnails, streamed | `MockSourceFeed`: 28 simulated sources, moving meters | `HttpSourceFeed`: `GET /operator/sources` + `WS /operator/sources/stream` |
| `OperatorDataSource` | Seat, wall layout, approvals, bridges, per-source detail | `MockOperatorData` | `HttpOperatorData` |
| `ChatLink` | Chat with the console's MIVA (same tools and cards as voice), in stored conversations | `MockChatLink` (replies from `MockChat` / `MockOperatorChat`) | `WsChat` on the voice agent's `WS /chat/{id}` |
| `ConversationStore` | The conversations widget: list, rename, delete | `MockConversations` | `HttpConversations` on the backend's `/conversations` |
| `VoiceLink` | Push-to-talk, with context; the ticket form (`onForm`, `onTicket`, `confirmTicket`, `editForm`) | `MockVoice` (scripted intake) | `WsVoice`: mic → PCM16 over `WS /voice/{session}` |
| `Logger` | Structured logs (`UiLogRecord`) | browser console | browser console + `HttpLogSink` → `POST /ui/logs` |

Settings come from `VITE_*` build variables ([src/config.ts](src/config.ts)). None of them is secret:

| Variable | Default |
|---|---|
| `VITE_DATA_SOURCE` | `live` (default: every port on the HTTP/WS adapters); `mock` = sample data for offline demos and tests |
| `VITE_BACKEND_URL` | `http://localhost:8000` |
| `VITE_VOICE_URL` | `http://localhost:8010` |
| `VITE_LOG_LEVEL` | `debug` in mock, `info` in live (`debug`, `info`, `warn`, `error`) |

### Connecting sources (multiviewer, probes)

The UI never talks to a multiviewer or a probe. The backend aggregates them behind its own adapters and serves one
`SourceState` per input:
- **Identity:** id, channel, side A/B, role, group.
- **Tally:** `on_air`.
- **Alarms:** black, freeze, silence, loudness, lip-sync, subtitles, no signal. Each carries the incident and MIVA's note.
- **Metrics:** loudness, L/R peak, lip-sync offset, format, encoder, timecode.
- **Thumbnail:** `thumbnail_url`.

The backend also serves each `WallLayout`, so the console matches the physical wall. A new vendor or probe means a new backend adapter that emits these models; the UI doesn't change.

### What the backend must provide for `live`

The wire models are Pydantic in [`libs/contracts/miva_contracts/console.py`](../../libs/contracts/miva_contracts/console.py),
mirrored field for field in [src/contracts.ts](src/contracts.ts). The fixture check keeps the two in step:
- `src/contracts.fixtures.test.ts` checks the mock payloads against the committed JSON in `libs/contracts/tests/fixtures/console/`.
- `libs/contracts/tests/test_console.py` validates the same JSON with the Pydantic models.

| Route | Request → reply |
|---|---|
| `GET /sre/overview?range=1h\|24h\|7d` | → `SreSnapshot` |
| `POST /sre/executor/approvals/{token}` | `ApprovalDecision` → `ActionResult` (the executor action waiting on it) |
| `GET /sre/summaries` | → `SummaryForReview[]` (drafted after a bridge call) |
| `POST /sre/summaries/{incident_id}` | `SummaryDecision` (the summary as approved, edited or not) → 200 |
| `GET /operator/overview?layout=<id>` | → `OperatorSnapshot` (seat, multiviewer, layout, approvals, bridges) |
| `GET /operator/sources` | → `SourceState[]` |
| `WS /operator/sources/stream` | `SourceStreamFrame` (changed sources only) |
| `GET /operator/sources/{id}` | → `SourceDetail` (pair, metric history, timeline) |
| `POST /operator/approvals/{token}` | `ApprovalDecision` → 204 |
| `GET /conversations?console=` · `PATCH` / `DELETE /conversations/{id}` | the conversations widget (`HttpConversations`) |
| `WS /events` | `ConsoleEvent`: both consoles refetch on each frame |
| `POST /ui/logs` | `UiLogBatch` → 202 (the consoles' log lines; fire and forget) |

Voice agent `WS /voice/{session}` (frames: `VoiceOutFrame` / `VoiceInFrame` in `contracts.ts`, `miva_contracts.voice`):
- **Browser → agent:**
  - binary PCM16 LE mono at 16 kHz, in 20 ms frames
  - `{"type":"context","console":"operator","source_id":…,"channels":[…],"alarms":[…]}`: first frame, and again
    whenever the selection, the wall or its alarms change (at most 20 alarms, selected source first). The SRE
    console sends `{"type":"context","console":"sre","widgets":[…],"range":"24h"}`: the dashboard's widgets (plus
    `notices` while the notifications panel is open), so the backend's context engine inserts what they show
  - `{"type":"stop"}` ends the turn
  - `{"type":"confirm","accept":true|false}`: Send / Cancel on the ticket card (works with the mic off: a short
    control-only socket carries the tap)
  - `{"type":"form_edit","field":…,"value":…}`: the operator corrected a field by typing
- **Agent → browser:**
  - binary PCM16 at 24 kHz
  - `{"type":"state",…}`, `{"type":"transcript","role":…,"text":…,"final":…}`
  - `{"type":"form","form":TicketFormView}`: the ticket form as MIVA fills it in
  - `{"type":"ticket","outcome":ReportOutcome}`: what the backend did (ticket raised or reused, severity, incident)
  - `{"type":"approval","approval":PendingAction}`: an action MIVA asked for waits for approval (SRE console)
  - `{"type":"approval_result","token","status","tool","detail"}`: approved and done / failed / rejected / expired
- **Browser → agent (approvals):** `{"type":"approval_decision","token":…,"approved":true|false}` from the card

On the SRE console, `sre/VoiceApprovals.tsx` shows an approval card as soon as MIVA asks (human in the loop):
Approve / Reject are the only way to approve; saying "approve" does not.

On the operator console the **Fault ticket** card (`operator/TicketCard.tsx`) appears in the rail when MIVA starts a
ticket. In sample mode, pressing talk plays a scripted intake (`MockVoice`), so the whole flow can be demoed.

Chat (`ChatLink`: `WsChat` live, `MockChatLink` in sample mode) runs on the voice agent's `WS /chat/{id | new}`
(`ChatOutFrame` / `ChatInFrame`, `miva_contracts.chat`): the same agent, ticket card and approval cards as voice.
It follows the voice source: live unless `VITE_VOICE_SOURCE=mock`. `useConversation` reopens this console's last
conversation (id in localStorage), "Close conversation" in the dock has the backend's compaction agent describe it,
and the **Conversations with MIVA** widget (SRE dashboard, operator rail; `chat/ConversationsPanel.tsx`) lists the
chats with their descriptions, to open, rename or delete. Voice turns still show in the dock but are not stored.

Every request sends cookies (`credentials: "include"`), so the backend needs CORS with credentials for the UI's origin.

## Logging

Both consoles log through one `Logger` ([src/lib/log.ts](src/lib/log.ts)). Pages and hooks get it with `useLog()`.
Every line is a `UiLogRecord` with the same correlation keys as the services' JSON logs:
- **Ids:** `session_id` (one per browser tab; also the voice session), plus `console` (`sre` / `operator`), `incident_id` and `source_id` when known.
- **Trace id:** each HTTP request sends a W3C `traceparent` header and logs `http.ok` / `http.failed` with the same `trace_id`, so a console line can be matched to the backend's lines for that request.

| Area | Events |
|---|---|
| App | `ui.start`, `page.view`, `ui.crash` (error boundary, with a reload prompt), `ui.error`, `ui.unhandled_rejection` |
| Data | `load.ok` (debug, with ms), `load.failed`, `sources.loaded` / `sources.failed`, `link.status` / `link.offline`, `ws.closed` / `ws.reconnected` |
| Operator | `wall.select` / `wall.deselect`, `wall.view`, `wall.layout` |
| SRE | `summary.approve` / `approved` / `failed` (incident id and the edited flag, never the text), `range.changed`, `customize.opened` / `closed`, `widget.added` / `removed` / `moved` / `resized` / `custom_added`, `layout.saved` |
| Both | `approval.decide` / `done` / `failed`, `chat.sent` / `replied` / `stopped` / `error` / `failed` / `widget_rejected`, `voice.state`, `voice.turn`, `voice.error` |

**What is never logged:**
- Chat text, transcripts or alarm notes. Only their length is logged: they are untrusted and may be personal. A test checks this.
- Whole approval tokens. Only a 6-character `token_ref` is logged, because the token is a short-lived capability.

In dev, React StrictMode runs effects twice, so some lines appear twice; a production build logs each once.
`HttpLogSink` batches (25 lines or 5 s), flushes on page hide with `keepalive`, and keeps at most 200 lines, reporting how many it `dropped`. It never retries in a loop.

## Safety rules the UI follows

- **Approver identity comes from the session.** An approval body is only `{"approved": bool}`. The operator console greys out Approve when the desk's role isn't in `approver_roles`, but that is a hint only: the MCP policy engine decides.
- **Chat and voice context is a pointer, never a permission.** It tells MIVA which source "this" means. It can't choose a tool or skip a check.
- **Text from people, logs and probes is rendered as text** (alarm notes, summaries, chat). Never use `dangerouslySetInnerHTML`.
- **MIVA-drafted widgets are data**: `WidgetSpec`, checked by `isWidgetSpec` and evaluated by `runSpec`. They are never code.
- **The kill switch is status only** in the UI.
- **Simulated estate only:** no real channel names, hosts or vendors in the sample data.

## Widgets (SRE console)

- **Layout:** the dashboard is a 12-column grid of placements (`{id, type, span}`). **Customize** lets you drag to reorder (or use the arrow buttons), resize, remove, and add from the library.
- **New built-in widget:** add an entry to [src/sre/widgets/registry.tsx](src/sre/widgets/registry.tsx).
