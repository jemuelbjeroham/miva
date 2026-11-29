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
| Wake word must start the utterance (hey/ok prefixes allowed), checked on the final transcript only | `conversation/wake.py`, `conversation/controller.py` |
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
`/mcp` → dispatcher (policy, kill switch, limits, audit) → adapter. Meeting tools come back to this service's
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
| `ticket_create/update/search` | placeholders | always fail with "not connected"; MIVA never claims a ticket exists |

- No human approval (HITL) for these tools by product decision (`policies/actions.yaml`: read_only / low).
- `incident_id` is never chosen by the model: code fills in the meeting's incident (or session id).
- Every tool output reaches Live inside `<untrusted>`; chat text, web pages and screen text are data only.
- Per-incident action limit (`max_actions_per_incident`, default 10) counts non-read-only calls such as chat posts.

