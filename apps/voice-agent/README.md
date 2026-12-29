# MIVA Voice Agent (+ Meet bot)

Joins a Google Meet as **MIVA**, listens to everyone, knows who is talking, keeps a speaker-tagged transcript and
screen keyframes, and talks back **only when called by name** ("MIVA, …"). Runs standalone; in deployment the
backend's LangGraph `voice_announce` / `escalate` nodes drive it over HTTP.

## Run it on the Mac (local first)

```bash
make install
make test                 # 116 tests incl. 4 real-Chrome tests against the fake Meet page
make eval-voice           # offline voice evals (wake, diarization, keyframes, latency, idle cost)
make meet-harness         # fake Meet on localhost; Chrome joins it. In its devtools:
                          #   harness.setSpeaking(['p-asha']); harness.remoteVoice(); harness.startShare()
make meet-signin          # once: sign the MIVA Google account into .miva/chrome-profile
make meet-new             # MIVA creates a Meet, prints the link, joins as host, sets access to Open (+ admits knocks)
make meet-join URL=https://meet.google.com/xxx-yyyy-zzz     # real call, prints the attributed transcript
make meet-calibrate URL=...                                 # summarise tile text + speaking changes to fix CALIBRATE selectors
make voice                # HTTP service: POST /join {meet_url, incident_id}, POST /leave, GET /status, /meet/*
```

On the Mac the **in-page audio bridge** is used (no virtual audio devices needed). The GCE VM uses the same code
with `MEET__AUDIO_BACKEND=pulse` inside `docker/meet-bot` (Xvfb + PulseAudio + Chrome, noVNC via IAP only).

## How it fits together

```
 Meet tab (Chrome, Playwright, persistent signed-in profile)
   ├─ page bridge: remote WebRTC tracks ─► 16 kHz PCM (mix + per track) ─┐        MIVA voice ◄─ mic injection
   ├─ DOM watcher: roster + active-speaker highlight (150 ms) ───────────┤
   └─ canvas grab of the presentation <video> (0.5 s) ───────────────────┤
                                                                          ▼ EventBus (bounded queue per consumer)
  transcription  : VAD ─► (speech only) gemini-3.5-transcribe-live ─► partials + finals
  diarization    : speaker timeline + track-activity timeline + roster ─► SpeakerAttributor ─► Utterance(trust)
  transcript     : TranscriptLedger (JSONL)            keyframes : pHash+colour+text change ─► settle ─► store
  conversation   : wake word (code) ─► [context assembly ‖ Live connect] ─► Gemini Live ─► bridge.play
```

Everything is built in **`application.py`** (composition root, `async with VoiceAgentApplication()`); each meeting
is a `MeetingSession` running ~11 workers in parallel under a `Supervisor` (crash → logged, restarted with
backoff). pHash / JPEG work runs in a thread pool.

## Key rules (enforced in code)

| Rule | Where |
|---|---|
| No Gemini Live connection while idle; connect on "MIVA…", close after the engaged window | `conversation/controller.py`, `state.py` |
| Wake word must start a sentence of the utterance (the first, or one after . ! ?; hey/ok prefixes allowed), checked on the final transcript only | `conversation/wake.py`, `conversation/controller.py` |
| Long speech is split (`audio.vad_split_after_ms` 6 s at a breath-pause, `vad_max_segment_ms` 15 s), so its final (and the wake word) comes within seconds even over steady background sound; a transcriber stream dropped mid-speech reopens at once | `audio/vad.py`, `transcript/pipeline.py` |
| One other person in the call and no highlight: speech is attributed to them at LOW trust | `diarization/attributor.py` |
| A transcriber stream the server drops is reopened on the next speech | `transcript/pipeline.py` |
| MIVA's replies (Live output transcription) are transcript lines with `source="miva"`, one per turn (`[interrupted]` if cut off); they never wake, stop or tag keyframes | `conversation/controller.py`, `application.py` |
| On wake: context sources run concurrently with a 250 ms budget; slow ones are skipped | `conversation/context.py` |
| Latest **3** keyframes (redacted) + recent transcript go with the question | `KeyframeSource`, `TranscriptSource` |
| Identity from the source, never the voice. Overlap / no highlight / two audio tracks → `unknown` | `diarization/attributor.py` |
| Trust: console seat HIGH · Meet roster/email or domain-restricted name MEDIUM · else LOW | `diarization/identity.py` |
| LOW / UNKNOWN speakers can never approve (MCP server enforces it too) | `miva_mcp/guardrails/approvals.py` |
| Human voice while MIVA talks → playback flushed; "stop"/"wait" → Live closed + cancel hook | `controller.py` |
| Transcripts, on-screen text: untrusted, fenced before reaching a prompt | `LiveContext.to_text` |
| Raw frames stay on the bot host (24 h); only redacted copies leave | `keyframes/store.py` |

## Not done yet / needs a live check

- **Gemini adapters** (`transcription/gemini_live.py`, `conversation/responder.py`, `transcription/batch.py`) are
  written against google-genai 2.34 / langchain-google-genai 4.4 but not yet exercised against the real models.
- **Audio on the Mac:** the bot never uses the Mac's mic or speakers. Meeting audio is tapped inside the page
  and MIVA's voice is injected as the bot's microphone; the bot tab is muted (`meet.mute_output`), so you can join
  from another browser on the same Mac, or from a phone in the same room, without echo.
- **Meet selectors** (`meet/selectors.py`, profile `meet`): tile name, self tile and speaking were calibrated on
  2026-11-29. Meet has no static "speaking" marker, so a tile counts as speaking while its level indicator
  (`tile_speaking_activity`) keeps changing, for `speaking_hold_ms` after the last change. `tile_self` matches
  English button labels. Presenting selectors are still marked CALIBRATE. Re-run `make meet-calibrate` if Meet
  changes: stay silent, talk, then compare the `change` lines.
- **Redaction** is region-blur only; sensitive-text detection is a TODO.
- Spoken-stop → backend cancel is a hook (`_on_stop`) until the backend endpoint exists.
- Post-call diarization pipeline (recording → `GeminiBatchDiarizer` → `map_labels`) is built and tested, but not
  triggered automatically at call end yet.

## Tools (Gemini Live function calling)
MIVA's tools are served by the MCP server. `make meet-new` / `make meet-join` start it for you when nothing
answers at `mcp_url` (`tools.cli_autostart_mcp`) and print `[tools] N tools for MIVA`; with `make voice`, run
`make mcp` yourself. Every call goes voice agent → MCP
`/agents/meeting/mcp` (the meeting agent's endpoint: only its tools in `policies/tool_access.yaml`) → dispatcher
(access, policy, kill switch, limits, audit) → adapter. Meeting tools come back to this service's
`/meet/*` routes, which `make meet-new` / `make meet-join` also serve while MIVA is in the call.

| Tool | What it does | Notes |
|---|---|---|
| `web_search`, `web_search_with_content` | Tavily search (+ page text) | `TAVILY_API_KEY` |
| `meet_chat_send` | posts text in Meet chat | split into ≤500-char messages |
| `meet_chat_share_screen` | posts the latest shared-screen frame as text / summary | Meet chat takes no images; Gemini reads the redacted frame (`gemini_screen_model`) |
| `meet_chat_read` | latest chat messages | senders of other people: selector `chat_group_header` is CALIBRATE |
| `meet_add_participant` | People → Add people → Send email | Meet emails a join link |
| `meet_end` | Leave call → "End the call for everyone" | then MIVA's session stops; the end-for-all selector is CALIBRATE |
| `meeting_create` | Calendar event with a Meet link; Calendar emails invites | one-time `make calendar-auth` |
| `ticket_search` | open tickets on a channel | simulated store, Jira or ServiceNow (`ticketing.system`) |
| `check_logs_of_channel` | a channel's recent log lines | from the backend's detector window; untrusted data |

- No human approval (HITL) for these tools by product decision (`policies/actions.yaml`: read_only / low).
- `incident_id` is never chosen by the model: code fills in the meeting's incident (or session id).
- Every tool output reaches Live inside `<untrusted>`; chat text, web pages and screen text are data only.
- Per-incident action limit (`max_actions_per_incident`, default 10) counts non-read-only calls such as chat posts.


## Console push-to-talk (`miva_voice/console/`, `WS /voice/{session}`)
The operator and SRE consoles' talk button. One `ConsoleVoiceSession` per socket; the state that must survive the
mic going off and on (ticket form, waiting confirmation, last console context) is a `ConsoleState` per browser
session (`operator.session_ttl_s`).

| Module | Job |
|---|---|
| `session.py` | Socket ↔ Gemini Live. Live opens on the first speech (energy VAD) with the console's prompt and tools, closes after `transcriber_idle_close_s` without speech. Sends state / transcript / form / ticket frames, and `interrupted` when the person speaks over MIVA (the browser drops the queued reply audio) |
| `state.py` | Profiles (operator → agent `operator`, prompt `operator_console`; SRE → agent `sre`, `sre_console`) and per-session state |
| `context.py` | Brief for Live: what the console shows (selected source, wall channels, alarms) + backend facts (`GET /operator/voice-context`), all fenced |
| `intake.py` | The ticket form, held and validated by code: prefill from the console, filled from an alarm on screen (`from_alarm`: no questions, straight to the readback) or by asking one question at a time, readback, report |
| `confirm.py` | `classify_reply` (clear yes / no only) and `ConfirmGate`: one action waits for the operator's own yes or tap |
| `tools.py` | Tools Live gets: `ticket_from_alarm`, `ticket_form_update`, `create_ticket`, `cancel_ticket` (local front) + the agent's MCP tools, with channel and confirmation checks; the seat is filled in by code |

- **A ticket or a page goes out only after the operator's own "yes" (input transcription) or a tap on Send.**
  `create_ticket` from the model only arms the confirmation; there is no tool that confirms. Hedged answers
  ("yes but side B") neither send nor cancel.
- Channels are limited to those on the operator's console; the form's values, alarms and backend text reach Live
  fenced as untrusted data.
- The seat is `console:unverified` until console seats sign in; identity never comes from a frame.
- `ticket_from_alarm` picks the alarm in code from the console's context frame (the model only says which source,
  channel or kind the person means); what the person already said is never overwritten by the alarm.
- Logs: `console session started/ended`, `console live opened/closed`, `miva interrupted`, `ticket form updated`
  (field names), `ticket form filled from an alarm` (kind),
  `waiting for the operator to confirm`, `operator decided`, `ticket sent` (ids), never what anyone said.
- Offline eval: `make eval-voice` includes the intake suite (`datasets/operator_intake.yaml`): reply accuracy,
  scripted intakes, `unsafe_sends` = 0.

### SRE console: every tool, every action approved on the console
The SRE profile (agent `sre`, prompt `sre_console`) gets every MIVA tool, including `check_pod_status`,
`restart_pod` and `troubleshoot`. Every action comes back `pending_approval`; `console/approvals.py` then shows the
approval card (`approval` frame), MIVA says "To proceed, please approve it on the console", and the card's
Approve / Reject (`approval_decision` frame) is relayed to the backend's `POST /sre/approvals/{token}`. The result
goes back on the card (`approval_result`) and to Live as a system note. A spoken yes never approves. On the SRE
console the ticket form skips the spoken yes too: the console approval is the confirmation. Waiting cards are
shown again after the mic is switched off and on. Logs: `approval card shown`, `approval clicked on the console`,
`approval decided` (tool, status, ms).

Two more SRE tools (voice and chat alike):
- `report_incident`: the SRE reports a problem; the backend turns it into a `Signal` and the same Jev severity and
  incident flow run as for a detected fault (it joins an incident already open on the channel).
- `handoff`: the SRE's request goes to MIVA's Jev router, which hands it to the troubleshooting agent (a plan) or the
  executor (runs the incident's plan; each action waits for Approve in the console's live MIVA activity view).
A seat argument (`reported_by`, `requested_by`) in any remote tool is hidden from the model and filled from the
transport by `ConsoleToolbox`; the channel must be on the console.

### MIVA on a bridge knows what is being done
When someone wakes MIVA on an incident's bridge, the context assembler also reads `GET /incidents/{id}/brief`
(`conversation/context.py` `IncidentSource`, inside the 250 ms budget): severity, the plan, which step the
executor is on and which actions wait for approval. It reaches Live fenced as untrusted data.

## Console chat (`miva_voice/console/chat.py`, `WS /chat/{conversation_id | new}`)
The console's MIVA in text: same profile, MCP endpoint, `ConsoleToolbox`, ticket form, ConfirmGate and approval
cards as voice (`console/controls.py` handles Send / Cancel, form edits and approval clicks for both channels).
Prompts: `operator_chat.md`, `sre_chat.md`. Model: `GeminiChatModel` (`console/chat_model.py`, google-genai, manual
tool loop, the same tool declarations as Live, at most `chat.max_tool_steps` round trips).
- The conversation is the backend's (`console/conversations.py` → `/conversations`): every turn is stored (person,
  MIVA, tool status without its output, MIVA's system notes); before each reply the model gets the backend facts,
  the compacted summary (fenced) and the turns after it. The backend's compaction_agent keeps it short.
- A typed clear "yes" goes to the ConfirmGate like a spoken one (operator ticket / page). On the SRE console every
  action waits for the approval card; typing "approve" does nothing.
- `close` frame: replies in flight finish, then the backend closes the conversation (summary + description).
- Backend down: the chat still answers, unsaved ("Unsaved conversation"). A new chat's state is re-keyed to its id,
  so a reconnect keeps the form and cards. Logs: `chat message`, `chat tool call`, `chat reply` (tools, steps, ms),
  `conversation resumed`, never what was typed.

## miva-wss: MIVA on phone calls (`miva_voice/phone/`, its own container :8070)

The phone edge streams each connected call's audio here (`WS /phone/call-audio`). miva-wss joins only MIVA's own
calls (`server.py` `is_mivas`, in code): one MIVA dialled (dial_number leaves a brief before every dial), one the
incoming desk claimed just before it answered, a reconnect of a call it already joined, or a simulator call. A call
the owner places or answers on the handset is answered with `end` at once: the edge stops streaming it (never hangs
it up); no caller agent, no recording, nothing on the console. If Redis cannot say, the call is left to the owner.

The caller agent (`caller.py`) runs one Gemini Live session per call (prompt `phone_call` + `prompting.py`'s instructions for that call):

- outgoing (the SRE console's dial_number with a `message`): says "Hello?", waits, introduces itself as MIVA calling
  on the owner's behalf, delivers the message, asks "anything else?", says goodbye, then ends the call (end_call:
  the hang-up waits, in code, until the goodbye has played out);
- incoming (`incoming.py` answers every ringing call in code while auto-answer is on: the owner's switch in
  `auto_answer.py`, kept in Redis, flipped from the SRE console's Phone controls or set_auto_answer; off = left ringing): waits a second, says "Hello?" and lets the caller
  talk, then introduces itself as the owner's assistant (MIVA); a caller who wants the owner is asked to hold (ask_owner) and the SRE console shows Take / Busy; Busy ->
  MIVA offers to take a message (take_message); Take -> MIVA tells the caller and holds the line with them (it never
  ends the call then) until the owner picks up on the phone and the edge closes the audio; not picked up within
  `owner_pickup_s` -> MIVA apologises and offers to take a message. In the simulator, "Pick up as owner" does what
  the phone does;
- silence check in code: "Am I audible?" after phone_audio.silence_prompt_s, again after silence_recheck_s, then
  ends the call after silence_final_s; paused while the caller holds for the owner;
- live transcript to the backend (`reporter.py`); after the call a summary (`summary.py`, prompt
  `phone_call_summary`) is kept per number in Redis (`store.py`) and given to the next call from that number as notes
  to use only if the caller brings that conversation up.

Which voice: `phone_audio.voice` in config.py, ONE word ("gemini" or "openai"); `voice_fallback` is tried when it
cannot start a call. `brains.py` gives both the same events:
- gemini (`gemini_model`, default gemini-4-live): Gemini's own VAD is off. The caller's audio also goes to miva-turn
  (apps/turn-service: Silero VAD -> Smart Turn v3); its speech_start / turn_end become Gemini's activity_start /
  activity_end. Barge-in (the caller talks over MIVA -> MIVA stops at once) and impatience (two short complete
  "hello?" bursts unanswered -> "Hello, am I audible?") are code in `caller.py`. miva-turn unreachable -> Gemini's
  own phone-tuned VAD and a time-based cut-in.
- openai (`openai_model`, gpt-realtime-2.1): OpenAI Realtime's semantic VAD and turn detection; none of MIVA's
  turn-taking applies.
Recording (`phone_audio.record_calls`, on in compose for now): caller + MIVA WAVs per call, owner-only, in
`.miva/phone-audio/recordings/`, for tuning; delete when done.

Phone simulator (temporary): `make phone-sim`, then http://localhost:8075. Your browser's mic is the caller (use
headphones); "Phone line" squeezes it through 8 kHz. The call is marked simulated: end_call never reaches the phone.
Test aids on the page: **Play cue** sends a cue recording (`.miva/phone-audio/cues/`) into the call instead of the mic;
a DTMF tone detector on MIVA's side shows each key MIVA pressed and how long after the cue started; **Tap agent's
call** lists the live calls (real or simulated) and plays both sides, listen only.

**Call cues** (`phone/cues.py`): a local rule (`policies/call_cues.local.yaml`, gitignored; template
`policies/call_cues.example.yaml`) names a recording; when it is heard in the caller's audio (log-mel template match,
~1.5 s into the cue, no model) MIVA's voice stops, the rule's one key is pressed (`press_menu_key` through the
dispatcher; a simulated call hears the DTMF tone) and, if the rule names a prompt (`prompts/<name>.local.md`,
gitignored), a new voice session on that prompt takes over and opens with "Hello?". Once per cue per call.
A rule may also carry a **form** (`phone/forms.py`, fields only in the local rule): the new voice proposes values
with `fill_report` as the caller talks; code parses each one (numbers in a range, a choice with aliases, yes / no,
text), answers with exactly what is still to ask or unclear, and refuses `submit_report` until every required field
is filled. The form shows on the SRE console's Phone calls widget as it fills; submitted forms are kept in Redis
(`<prefix>:phone:reports`, no expiry).

Run: `make miva-wss` (with `make miva-turn`). Evals: `evals/components/phone_caller.py`, `call_summary.py`.
