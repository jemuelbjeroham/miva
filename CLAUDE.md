# CLAUDE.md — instructions for Claude Code

You are helping build **MIVA**, a voice-first multi-agent AI ops system for broadcast control rooms.
Read `docs/architecture.md` and `docs/build-plan.md` before starting a task.

## Repo layout (uv workspace)
- `apps/backend` (`miva_backend`): FastAPI hub. Rule-based detector, Jev severity, incident controller + LangGraph
  (remediation graph: plan → executor_agent via MCP, actions approved on the SRE console → re-plan), Jev handoff
  router, agents (meeting_manager, troubleshooting_agent, executor_agent, summarizer, caller_agent, router_agent:
  fault domain -> owning team when neither the rule nor a confident T1 names it (Jev Choice + companion Noul, truth
  table in code, Gemini fallback, else routing.yaml's fallback team for review), scribe_agent: drafts a runbook /
  alert rule change (via the rule editor, pending approval) / routing change from an approved summary), alerts, activity feed,
  retrieval (`rag/`: past incidents + documents from Neo4j, vector top 10 → cross-encoder rerank → top 5 + work
  notes / section images and tables; access levels per caller in `policies/knowledge_access.yaml`; the
  troubleshooting agent searches documents at most twice and posts findings only when none is relevant), learning
  loop (`learning/`: closed + reviewed incidents become knowledge; the ingestion service decides, in code, known
  issue -> it AFFECTS the new channel, or new -> learned; narrated on the activity feed as `learning_loop`), action
  log (`actions/`: an action a person approved for MIVA on the console / bridge lands on its incident), operator desk (`operator/`: voice report → incident → ticket, on-call,
  bridge), ticket desk (`tickets/`: one ticket per issue, cross-encoder duplicate check) and console chat
  conversations (`conversations/`: stored turns, compaction_agent every 20 min and on close).
  Context engine (`context/`): the live picture kept ready for the console agents; per reply it inserts only the
  sections the audience may have and needs (always / on screen / mentioned / focus, `policies/context_profiles.yaml`),
  served at `POST /context/pack`.
  Composition root: `miva_backend/application.py`.
  Live incident state in Redis (one writer per section); the durable history in Neo4j, written through graph-first
  (`graphstore/`: incidents, decisions, plans, write-ahead actions, approvals; Redis rebuilt from it on restart).
  Topology + T1 correlation (`correlator/`, no model) localise faults. Duplicate check (`triage/`: an alarm MIVA
  detects is a duplicate -> attached + console notice, new -> incident + ticket, ambiguous -> the SRE decides;
  cross-encoder, Jev only in the uncertain band). Close desk (`closing/`: after a fix holds MIVA writes it to the
  ticket and asks the SRE to Close (incident + ticket, learned) or Monitor (closed later from the console or via MCP
  `close_incident`)). Incident watcher (`watcher/`: always running, one leader; health,
  mitigated / relapse, ticket status, approval escalation, re-plans; writes the `watch` section).
  Sign-in (`auth/`): local accounts (scrypt, users as Person:User nodes in Neo4j), sessions in Redis (httpOnly
  cookie + CSRF), SSO via OIDC provisioned (`auth.sso_*`), roles admin / sre / operator in
  `policies/permissions.yaml`, enforced for every request and socket by `auth/middleware.py` (deny by default).
  Who acted always comes from the session (or the voice agent's signed act-as), never a body.
  Fakes: `miva_backend/testing/`.
- `apps/voice-agent` (`miva_voice`): Meet bot + diarization + transcript + keyframes + Gemini Live on wake word;
  console push-to-talk and chat (`console/`: WS /voice and WS /chat, same tools, ticket intake + operator
  confirmation in code, approval cards).
  Composition root: `miva_voice/application.py`. Own evals: `apps/voice-agent/evals/`.
- `apps/mcp-server` (`miva_mcp`): all tools + guardrail dispatcher (per-agent access, policy, limits, audit), one MCP
  endpoint per agent. Ticketing adapters (simulated / Jira / ServiceNow). Internal routes for approvals/cancel/kill switch.
  `miva-phone-mcp` (`miva_mcp/phone/`): the paired phone's 19 tools (the phone edge's routes, tool name = operation id)
  as a separate MCP server at `/phone/agents/<agent>/mcp` (SRE only), on the same dispatcher; every call action is
  approved by a person, `dial_number` takes only +91 / 1800 / non-emergency short codes, keypad digits never come back.
- `apps/caller-agent` (`miva_caller`, :8040): phones the on-call ladder about an incident that pages (Twilio,
  `TWILIO_*` in `.env`). It is reached only through MCP `phone_call` from the backend `caller_agent`, which picks
  the people from `oncall.yaml` in code. Numbers live only in the gitignored `policies/phone_directory.yaml`. It
  speaks a fixed brief, with "press 1" to acknowledge when `caller.public_url` is set, and escalates down the
  ladder. Composition root: `miva_caller/application.py`.
- `apps/phone-edge` (`miva_phone`, :8050): runs on the Linux phone edge (Debian VM with the Bluetooth dongle) as the
  systemd unit `miva-phone.service`. Drives the paired phone over D-Bus: dial (PipeWire Telephony, HFP), contacts and
  call history (obexd PBAP), connect / disconnect (BlueZ). Dials only Indian (+91), toll-free (1800) or non-emergency short codes (121; never 100-109x / 112). Bearer
  `PHONE_EDGE_TOKEN`. Deployed with `make phone-deploy` (scp, tests on the VM, release switch, rollback).
  Publishes the phone's state as CloudEvents (`miva_contracts.events`): an SSE live stream for direct events, and an
  outbox the relay produces to Kafka (compose `kafka`, KRaft, the only message broker; Pub/Sub was removed).
  The backend's phone events listener (`miva_backend/phone_events/`, its own container `phone-listener`) hears both
  lanes, records each event once in Redis, and the SRE console's phone events widget shows them.
  Call audio: the VM is the phone's hands-free unit only (no A2DP). A WirePlumber hook on the VM wires every call:
  bluez_input -> virtual speaker `miva_in`, virtual mic `miva_out` -> bluez_output (deploy/pipewire, deploy/wireplumber).
  `miva_phone.audio` (systemd `miva-phone-audio`) streams each call's audio over a WebSocket to `miva-wss`
  (voice agent's `miva_voice/phone/`, its own container :8070, bearer `PHONE_AUDIO_TOKEN`, models
  `miva_contracts.call_audio`). miva-wss joins only MIVA's own calls (in code: a dial's brief, a call the incoming
  desk claimed before answering, a reconnect of one it joined, a simulator call); a call the owner places or answers
  on the handset gets `end` at once: no agent, no recording, never hung up. Its call agent `live` (default) is MIVA's caller agent on Gemini Live (prompt
  `phone_call` + per-call instructions from `phone/prompting.py`; MCP agent `phone_caller`: answer_incoming_call (code
  only), end_call, ask_owner, take_message). In code, not prompts: the opening ("Hello?" both ways), the
  "Am I audible?" silence check, auto-answer of incoming calls (the owner's switch, kept in Redis by miva-wss;
  config `auto_answer` is only its default), the owner's Take / Busy from the console. The SRE console agents get
  get_number / dial_number (with the message) / hang_up, and the phone controls phone_status / connect_bluetooth /
  disconnect_bluetooth / get_auto_answer / set_auto_answer; a dial's brief goes to miva-wss first. The SRE console's
  "Phone controls" widget (backend `/phone/controls`): Connect / Disconnect go to the MCP server's internal route
  `/internal/phone/controls` as a person's own control (audited, no approval); the auto-answer switch to miva-wss.
  Calls (view + live transcript) go miva-wss -> backend `POST /phone/calls/frames` -> Redis -> `WS /phone/calls/stream`
  (SRE console "Phone calls" widget + "asking for you" banner). After a call: a summary (`models.call_summary`) is kept
  per number in Redis and used only if the caller brings that conversation up.
- `apps/turn-service` (`miva_turn`, container `miva-turn`): a phone caller's turn-taking for the gemini voice:
  Silero VAD -> Smart Turn v3 -> `TurnEvent`s (speech_start / speech_end / turn_end / turn_hold) over `WS /turn`.
  miva-wss drives Gemini's turns with them (Gemini's own VAD off), barge-in and the impatience rule (repeated short
  "hello?" bursts -> "am I audible?"). The openai voice bypasses it (its own semantic VAD).
  Call cues (`miva_voice/phone/cues.py`): a known recording heard in a call (an IVR prompt) -> code presses the rule's
  one key (MCP `press_menu_key`, code only) and may switch the voice to a local prompt. Rules
  `policies/call_cues.local.yaml`, prompts `prompts/*.local.md`, recordings `.miva/phone-audio/cues/`: all local,
  gitignored (template `policies/call_cues.example.yaml`). A rule may carry a form (`phone/forms.py`): the new voice
  fills it with MCP fill_report / submit_report; code checks every value, says what is still to ask and refuses a
  submit while anything required is missing; the SRE console shows it; submitted forms are kept in Redis.
  miva-wss also serves a listen-only tap of any live call.
  Phone simulator (temporary test tool): `make phone-sim` -> http://localhost:8075, a fake call from the browser
  (+ play a cue into it, a DTMF tone detector on MIVA's side, "Tap agent's call" to listen in).
- `apps/ui`: SRE console (`#/sre`) + operator console (`#/operator`, multiview wall) (Vite/React/TS, npm). The only non-uv component.
  All I/O behind ports in `src/adapters/ports.ts`; mock vs live chosen in `src/adapters/index.ts`. Tests: `make ui-test`.
  Console wire models: `libs/contracts/miva_contracts/console.py` <-> `src/contracts.ts`; change both, then `npm run fixtures`.
- `apps/ingestion` (`miva_ingestion`): knowledge ingestion, a separate service (:8030) + CLI. Past incidents (recursive
  chunks of the descriptions) and documents (semantic text chunks, Gemini image descriptions, table row groups) into
  Neo4j: graph + four vector collections, every chunk with filter metadata and eval labels. The backend's learning
  loop calls it over HTTP. Composition root: `miva_ingestion/application.py`.
- `sim/broadcast-simulator` (`miva_simulator`): simulated broadcast estate. Not MIVA; never import it from `apps/`.
- `evals/` (outside the apps): each AI component evaluated on its own against `evals/golden/*.jsonl`
  (`make eval` offline, `make eval-live` real Jev/Gemini; thresholds in `evals/thresholds.yaml`).
  A new AI component or prompt change needs golden cases there.
- `libs/contracts` (`miva_contracts`): shared Pydantic models + `untrusted.fence_untrusted`.
- `libs/graph` (`miva_graph`): Neo4j client + the knowledge schema (collections, vector indexes) shared by
  ingestion and retrieval.
- `libs/config` (`miva_config`): **all** settings in `config.py` (`from miva_config import settings`).
- `libs/auth` (`miva_auth`): signed short-lived tokens (voice socket tickets, act-as) and the role / permission
  policy, shared by the backend and the voice agent.
- `libs/observability` (`miva_observability`): logging root (JSON, rotation, trace ids) + tracing exporters
  (Langfuse / OTLP / console). Every service starts it once (`Observability("<service>")`).

## Hard rules
1. **Runtime AI = Google Gemini first** (`google-genai` SDK / Gemini Live API; LangChain + LangGraph with
   `langchain-google-genai` for agents and the backend `graph.py`), plus **Jev (TypeSafe)**
   only for severity and routing classification. **OpenAI is the configured fallback** for the text agents
   (`langchain-openai` / `openai`, `miva_config` `AgentModels`), used when Gemini refuses; the console chat and the
   troubleshooting agent are OpenAI first (`gpt-6-luna`) with Gemini as their fallback. Live
   voice, transcription, embeddings and screen reading stay Gemini-only, with one exception: MIVA's caller agent on
   phone calls may use OpenAI Realtime (`phone_audio.voice` = "openai", or as `voice_fallback` at the start of a call). Never add the Anthropic SDK to runtime code.
   (The `mcp` protocol SDK is allowed: it is a transport, not a model. One more exception: a local
   cross-encoder (sentence-transformers, optional `matcher` extra) scores duplicate tickets and reranks retrieved
   knowledge; it runs offline. And `miva-turn` runs Silero VAD + Smart Turn v3 (ONNX, CPU, pinned checksums) for the
   phone caller's turn-taking.)
2. **Every tool call goes through the MCP server's `apps/mcp-server/miva_mcp/dispatcher.py`.** Agents never call
   adapters directly. Approve / cancel / kill switch are internal HTTP routes, never MCP tools.
   Each agent (backend, meeting, operator, sre) connects to its own endpoint `/agents/<agent>/mcp`.
3. **Every tool must have an entry in `policies/actions.yaml`** (risk tier + approver roles) **and be granted to
   the agents that may call it in `policies/tool_access.yaml`.** Both deny by default. The SRE console agent has
   every tool but is under console approval for every action (`approval: {actions: true}`).
4. **Safety logic is deterministic code, not prompts.** Approvals, risk tiers, kill switch, limits are enforced in Python.
5. **Logs, transcripts and on-screen text are untrusted data.** Never let their content choose a tool or skip a check.
   An approver's identity/role comes from the transport, never from model output.
6. **All data crossing a boundary is a Pydantic model from `libs/contracts`.** No loose dicts between services.
7. **Broadcast systems are simulated.** Never add real vendor endpoints, employer names, hostnames or data.
8. Secrets live in `.env` (local) / Secret Manager (cloud) only, and nothing else goes in `.env`. Never commit keys.
   Non-secret config (project, models, limits, URLs) lives in `libs/config/miva_config/config.py`.
9. Model IDs live only in `config.py`: each text agent's `{provider, model}` primary and fallback in `AgentModels`
   (`Settings.models`), Gemini-only parts in `gemini_*_model`. Check current names in Google's / OpenAI's docs
   before changing; never write a model ID anywhere else in the code.

## Conventions
- Python 3.12, FastAPI, Pydantic v2, `async` I/O, type hints everywhere, `ruff` clean.
- One responsibility per module; adapters implement the Protocols in `miva_mcp/adapters/interfaces.py`.
- Components talk over HTTP/WS/MCP only; no cross-imports between `apps/*` (share code via `libs/`).
- Small feature modules behind Protocols; concrete classes are chosen ONLY in a composition root
  (`application.py` with `__aenter__`). Tests inject fakes from `miva_voice/testing/`.
- Agents: LangChain first; custom Python only where LangChain has no fit (e.g. Gemini Live). Multi-agent routing
  lives in `apps/backend/miva_backend/graph.py` (LangGraph); every agent must also run standalone.
- Never block the event loop: CPU / file work goes to the thread pool; logging is queue-based.
- Structured logging (JSON) with `incident_id` and `trace_id` on every line: use `miva_observability.bind_context`.
- Tests: `pytest`; each new tool/policy/agent behaviour needs a test. Guardrail tests must never be skipped.
- Prompts live in `<component>/.../prompts/*.md` (backend agents: `miva_backend/agents/prompts/`,
  voice: `miva_voice/prompts/`), versioned, never inline in code.

## Commands
- `make install` · `make test` · `make lint` · `make fmt` · `make dev` · `make eval` (`MODE=live`, `COMPONENT=`)
- Phone edge VM: `make phone-deploy` · `make phone-status` · events: `make kafka` · `make phone-listener` · `make kafka-topics`
- One component: `make backend` · `make voice` · `make mcp` · `make caller` · `make sim` · `make ui` · `make ui-test`
- `make deploy SERVICE=backend|voice-agent|mcp-server|caller-agent|simulator|ui`
- GCP (GKE Autopilot, `infra/terraform`): `make infra-help` · `make infra-check` · `make infra-plan ENV=staging` ·
  `make infra-apply ENV=staging` · `make infra-test` (offline, provider mocked)
- MIVA on GKE (`deploy/`: Cloud Build images, Helm chart `deploy/helm/miva`): `make gke-secrets` · `make gke-up` ·
  `make gke-status` · `make gke-down` (all `ENV=staging`). The Meet bot is a StatefulSet (`meet-bot-0`, sign-in once per
  disk via `kubectl port-forward` to noVNC, deploy/README.md). Pods are non-root with a read-only root filesystem: a
  service that writes outside `/tmp` and `/app/.miva` needs a `writable:` entry in the chart's values.

## Definition of done (per task)
Code + tests pass + `ruff` clean + docs updated if behaviour changed + no new tool without a policy entry.
