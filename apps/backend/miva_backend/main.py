"""MIVA backend: the FastAPI app that connects every component.

Endpoints
- POST /ingest                 <- simulator logs (Pub/Sub push); runs monitor detectors -> orchestrator
- GET  /incidents/{id}         -> incident + timeline (UI)
- POST /approvals              <- voice agent / UI; speaker resolved from the session, relayed to MCP /internal
- WS   /events                 -> incident + agent-activity stream for the UI and the voice agent (speak first)

Run: uv run --package miva-backend uvicorn miva_backend.main:app --port 8000
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from miva_contracts import Incident, LogEvent
from miva_observability import Observability, get_logger

from .agents.orchestrator import Orchestrator
from .monitor.detectors import run_detectors

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Logging root for the backend: JSON lines, rotation, trace ids, pluggable sinks (see miva_observability).
    async with Observability("backend"):
        log.info("backend started")
        yield


app = FastAPI(title="MIVA backend", lifespan=lifespan)
orchestrator = Orchestrator()


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.post("/ingest")
async def ingest(event: LogEvent) -> dict:
    # TODO(day1): unwrap Pub/Sub push envelope; keep a per-channel sliding window
    signals = run_detectors([event])
    incidents = [await orchestrator.on_signal(s) for s in signals]
    return {"incidents": [i.id for i in incidents]}


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: str) -> Incident:
    inc = orchestrator.incidents.get(incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="incident not found")
    return inc


# TODO(day2): WS /events fan-out; TODO(day4): POST /approvals -> clients.mcp.MCPInternalClient.approve
