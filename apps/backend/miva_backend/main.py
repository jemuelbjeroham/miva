"""MIVA backend: the FastAPI app that connects every component (built in `application.BackendApp`).

Endpoints
- POST /ingest, /ingest/batch           <- simulator logs; rule-based detector -> incident controller
- GET  /incidents                       -> recent incident states
- GET  /incidents/{id}[/state]          -> live incident state (`?since=<version>` -> 204 when unchanged)
- POST /sre/alerts/{id}/ack             <- SRE console acknowledges a critical alert
- GET  /detector/rules                  -> current rule set
- POST /detector/rules/proposals        <- rule change request from chat / voice -> pending proposal + dry run
- GET  /detector/rules/proposals        -> proposals (applying one needs the approval pipeline: TODO)
- WS   /events                          -> ConsoleEvent / AlertEvent frames (consoles, voice agent)

Identity: there is no sign-in yet, so acknowledgements and rule requests are recorded as "console:unverified".
When auth lands, the identity comes from the session here, never from the request body.

Run: uv run --package miva-backend uvicorn miva_backend.main:app --port 8000
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from miva_contracts import LogEvent
from miva_contracts.incident import AlertSection, IncidentState, RuleChangeProposal, RuleSet
from miva_observability import Observability, get_logger
from pydantic import BaseModel, Field

from .application import BackendApp
from .detector.rule_editor import RuleEditorUnavailable

log = get_logger(__name__)
UNVERIFIED = "console:unverified"


class IngestResult(BaseModel):
    incidents: list[str]
    merged: list[str] = Field(default_factory=list)


class RuleRequest(BaseModel):
    text: str = Field(min_length=3, max_length=1000)


def create_app(make_backend: Callable[[], BackendApp] = BackendApp, *, observability: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if observability:
            async with Observability("backend"), make_backend() as backend:
                app.state.backend = backend
                yield
        else:
            async with make_backend() as backend:
                app.state.backend = backend
                yield

    app = FastAPI(title="MIVA backend", lifespan=lifespan)

    def be(request: Request) -> BackendApp:
        return request.app.state.backend

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    async def _ingest(backend: BackendApp, events: list[LogEvent]) -> IngestResult:
        out = IngestResult(incidents=[])
        for e in events:
            for o in await backend.ingest(e):
                (out.merged if o.merged else out.incidents).append(o.incident_id)
        log.debug("ingested", extra={"events": len(events), "opened": len(out.incidents), "merged": len(out.merged)})
        return out

    @app.post("/ingest")
    async def ingest(event: LogEvent, request: Request) -> IngestResult:
        return await _ingest(be(request), [event])

    @app.post("/ingest/batch")
    async def ingest_batch(events: list[LogEvent], request: Request) -> IngestResult:
        if len(events) > 1000:
            raise HTTPException(413, "at most 1000 events per batch")
        return await _ingest(be(request), events)

    @app.get("/incidents")
    async def incidents(request: Request, limit: int = 50) -> list[IncidentState]:
        return await be(request).store.list_recent(min(max(limit, 1), 200))

    @app.get("/incidents/{incident_id}")
    @app.get("/incidents/{incident_id}/state")
    async def incident_state(incident_id: str, request: Request, since: int | None = None):
        st = await be(request).store.get(incident_id)
        if st is None:
            raise HTTPException(404, "incident not found")
        if since is not None and st.version <= since:
            return Response(status_code=204)
        return st

    @app.post("/sre/alerts/{incident_id}/ack")
    async def ack_alert(incident_id: str, request: Request) -> AlertSection:
        try:
            return await be(request).alerts.acknowledge(incident_id, UNVERIFIED)
        except KeyError:
            raise HTTPException(404, "no alert for this incident") from None

    @app.get("/detector/rules")
    async def rules(request: Request) -> RuleSet:
        return be(request).engine.rules

    @app.post("/detector/rules/proposals", status_code=201)
    async def propose_rule(body: RuleRequest, request: Request) -> RuleChangeProposal:
        try:
            return await be(request).rule_editor.propose(body.text, UNVERIFIED)
        except RuleEditorUnavailable as e:
            raise HTTPException(503, str(e)) from None
        except Exception:  # noqa: BLE001 - model or validation failure: nothing was proposed
            log.warning("rule editor failed", exc_info=True)
            raise HTTPException(502, "could not draft a rule change from that request") from None

    @app.get("/detector/rules/proposals")
    async def proposals(request: Request) -> list[RuleChangeProposal]:
        return list(be(request).rule_editor.proposals.values())

    @app.websocket("/events")
    async def events(ws: WebSocket) -> None:
        await ws.accept()
        backend: BackendApp = ws.app.state.backend
        log.info("events socket opened", extra={"client": ws.client.host if ws.client else None})
        try:
            async for frame in backend.bus.subscribe():
                await ws.send_text(frame.model_dump_json())
        except WebSocketDisconnect:
            log.info("events socket closed")
            return

    return app


app = create_app()
