"""MIVA knowledge ingestion service (port 8030). A separate component: the backend's learning loop calls it over
HTTP when a reviewed incident closes; people and scripts call it (or the CLI) to load past tickets and documents.

- GET  /healthz
- POST /ingest/incidents          <- list[IncidentRecord] (service token) -> IngestionRun (synchronous: seconds)
- POST /ingest/documents          <- DocumentIngestRequest (service token, a path under knowledge.docs_root)
                                     -> 202 {queued}; runs in the background (images take a while), then
                                     shows on GET /runs
- GET  /runs · GET /runs/{run_id} -> IngestionRun (this process's recent runs)
- GET  /stats                     -> KnowledgeStats: chunks per collection, nodes, relationships
Service token: bearer MEET_BOT_TOKEN when set (the same shared token the backend's service routes use).
Run: uv run --package miva-ingestion uvicorn miva_ingestion.main:app --port 8030   (make ingestion)
"""

from __future__ import annotations

import asyncio
import secrets
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from miva_config import settings
from miva_contracts.knowledge import (
    DocumentIngestRequest,
    ForgetOutcome,
    IncidentRecord,
    IngestionRun,
    KnowledgeStats,
    LearnedIncident,
    LearningOutcome,
)
from miva_observability import Observability, get_logger

from .application import IngestionApp

log = get_logger(__name__)
KEEP_RUNS = 50


def create_app(make: Callable[[], IngestionApp] = IngestionApp, *, observability: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            if observability:
                await stack.enter_async_context(Observability("ingestion"))
            app.state.ingestion = await stack.enter_async_context(make())
            app.state.runs = OrderedDict()
            app.state.tasks = set()
            yield
            for t in list(app.state.tasks):
                t.cancel()

    app = FastAPI(title="MIVA knowledge ingestion", lifespan=lifespan)

    def ing(request: Request) -> IngestionApp:
        return request.app.state.ingestion

    def keep(request: Request, run: IngestionRun) -> None:
        runs: OrderedDict = request.app.state.runs
        runs[run.run_id] = run
        while len(runs) > KEEP_RUNS:
            runs.popitem(last=False)

    def service_token(request: Request, authorization: str = Header(default="")) -> None:
        tok = ing(request).cfg.meet_bot_token
        if tok and not secrets.compare_digest(authorization, f"Bearer {tok.get_secret_value()}"):
            log.warning("ingestion call refused: bad or missing token", extra={"path": request.url.path})
            raise HTTPException(401, "unauthorised")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.post("/ingest/incidents", dependencies=[Depends(service_token)])
    async def ingest_incidents(body: list[IncidentRecord], request: Request, trigger: str = "api") -> IngestionRun:
        if not body or len(body) > 500:
            raise HTTPException(422, "send 1 to 500 incident records")
        trig = trigger if trigger in ("api", "learning_loop") else "api"
        run = await ing(request).incidents.ingest(body, trigger=trig)
        keep(request, run)
        return run

    @app.post("/learn/incident", dependencies=[Depends(service_token)])
    async def learn_incident(body: IncidentRecord, request: Request) -> LearningOutcome:
        """The backend's learning loop: a closed, reviewed incident -> known issue (linked) or new issue (learned)."""
        out = await ing(request).learner.learn(body)
        if out.run is not None:
            keep(request, out.run)
        return out

    @app.get("/knowledge/incidents", dependencies=[Depends(service_token)])
    async def learned(request: Request) -> list[LearnedIncident]:
        return await ing(request).store.learned_incidents()

    @app.delete("/knowledge/incidents/{incident_id}", dependencies=[Depends(service_token)])
    async def forget(incident_id: str, request: Request) -> ForgetOutcome:
        """Forget what MIVA learned from one incident (to run the learning loop again, e.g. for a demo)."""
        return await ing(request).store.forget_incident(incident_id)

    @app.post("/ingest/documents", status_code=202, dependencies=[Depends(service_token)])
    async def ingest_documents(body: DocumentIngestRequest, request: Request) -> dict:
        app_ = ing(request)
        root = app_.documents.root
        target = (root / body.path).resolve()
        if not target.is_relative_to(root) or not target.exists():
            raise HTTPException(404, "no such file or folder under the documents root")
        pipeline = app_.documents

        async def work() -> None:
            run = await pipeline.ingest(
                [Path(target)],
                doc_type=body.doc_type,
                title=body.title,
                tags=body.tags,
                access_level=body.access_level,
                trigger="api",
                force=body.force,
            )
            keep(request, run)

        task = asyncio.create_task(work(), name="ingest-documents")
        request.app.state.tasks.add(task)
        task.add_done_callback(request.app.state.tasks.discard)
        log.info("document ingestion queued", extra={"path": body.path})
        return {"queued": body.path}

    @app.get("/runs")
    def runs(request: Request) -> list[IngestionRun]:
        return list(reversed(request.app.state.runs.values()))

    @app.get("/runs/{run_id}")
    def run(run_id: str, request: Request) -> IngestionRun:
        r = request.app.state.runs.get(run_id)
        if r is None:
            raise HTTPException(404, "unknown run")
        return r

    @app.get("/stats")
    async def stats(request: Request) -> KnowledgeStats:
        return await ing(request).store.stats()

    return app


def _default() -> IngestionApp:
    return IngestionApp(settings())


app = create_app(_default)
