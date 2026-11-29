# Build plan (deadline: Dec 6)

| Day | Date | Goal | Done when |
|---|---|---|---|
| 1 | Nov 28 | Repo split (backend / voice-agent / mcp-server / ui + sim). Simulator state + faults + log emitter, backend detectors, compose up. **2-h Meet transport spike** | Injecting a fault produces a Signal in the backend |
| 2 | Nov 29 | Voice agent: browser mic -> WS -> Gemini Live -> audio back; barge-in; backend `/events` so MIVA speaks first on a Signal | You can talk to MIVA and interrupt it |
| 3 | Nov 30 | Orchestrator state machine; Jev client; severity + router agents with fallbacks | Each fault type routes to the right team |
| 4 | Dec 1 | Multimodal RAG (seed runbooks), troubleshooting + executor agents; MCP server tools + simulator adapters; approvals relay | Asset-truncated fault fixed end-to-end with spoken approval |
| 5 | Dec 2 | MIVA UI (channel wall, transcript, approval card, timeline, fault panel); deploy to Cloud Run; CI/CD | Live URL works |
| 6 | Dec 3 | Meet: REST create bridge (backend), Meet transport join/listen/speak (voice agent); scribe + learning loop | Repeat fault resolved from the approved runbook |
| 7 | Dec 4 | Screen-share frames; diarization polish; eval runner + red-team suite | Eval report with 0 unsafe actions |
| 8 | Dec 5 | Polish, demo script rehearsal, record 1-2 min video | Video recorded |
| 9 | Dec 6 | Buffer, README, submit | Submitted |

**Cut order if behind:** screen frames -> Meet transport live audio (keep Meet REST + console) -> Terraform (use gcloud).
