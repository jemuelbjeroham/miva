# MIVA — Monitoring Intelligent Voice Assistant

A voice-first, multi-agent AI operations system for broadcast SREs and operators.
Built for the *Build with Google Gemini* hackathon (Track 2: Voice-Driven Agentic Workflow Automation).

MIVA watches broadcast system logs, **speaks first** when something looks wrong, talks hands-free
with the control room (real-time barge-in, diarized speakers), works out whether the fault is at the
**source**, in **playout** or in **monitoring**, routes it to the owning team, plans and executes fixes
with spoken approval, joins the team's **Google Meet** bridge, and **learns** from every incident.

## Components
| Component | Path | Package | Port | Job |
|---|---|---|---|---|
| **MIVA Backend** | `apps/backend` | `miva_backend` | 8000 | FastAPI hub: log ingest + deterministic detectors, incident orchestrator, reasoning agents, RAG, Meet REST, approvals relay, event stream |
| **MIVA Voice Agent** | `apps/voice-agent` | `miva_voice` | 8010 | Gemini Live: talk/listen, barge-in, speaks first. Transports: browser console, Google Meet bot |
| **MIVA MCP Server** | `apps/mcp-server` | `miva_mcp` | 8020 | Every tool, behind the guardrail dispatcher (policy, approvals, kill switch, limits, audit) |
| **MIVA UI** | `apps/ui` | — (Vite/React) | 5173 | Operator console: channel wall, transcript, approval card, timeline, fault panel |
| Broadcast simulator | `sim/broadcast-simulator` | `miva_simulator` | 8001 | Simulated broadcast estate + fault injection. **Not part of MIVA**; stands in for vendor systems |

Shared Pydantic contracts: `libs/contracts`. Configuration: `libs/config/miva_config/config.py`. Guardrail policy: `policies/`. Evals: `evals/`.

## Agents
| Agent | Lives in | Model | Job |
|---|---|---|---|
| Voice | voice-agent | Gemini Live API | Talks/listens, barge-in, diarization, sees shared screens |
| Orchestrator | backend | ADK | Hands work between agents, owns the incident state machine |
| Severity | backend | Jev (TypeSafe) | SEV1–SEV4 with confidence |
| Router | backend | Jev (TypeSafe) | Fault domain → owning team |
| Planner | backend | Gemini reasoning model + multimodal RAG | Typed, risk-tiered troubleshooting plan |
| Executor | backend | Small Gemini model | Runs the plan step by step via MCP tools |
| Scribe | backend | Gemini reasoning model | Review, runbook, alert rule, routing rule → learning loop |

## Quick start (uv)
```bash
cp .env.example .env          # secrets only (API keys, tokens)
# project ID, models, limits: edit libs/config/miva_config/config.py
make install                  # uv sync --all-packages
make test                     # unit + guardrail tests
make dev                      # docker compose: all components + emulators
# or run one component locally: make backend | make voice | make mcp | make sim | make ui
```

See `docs/architecture.md`, `docs/build-plan.md` and `CLAUDE.md`.

> Broadcast systems are **simulated** behind adapter interfaces. No employer systems, data or code are used.
