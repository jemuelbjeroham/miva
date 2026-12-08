"""The listener process's HTTP face: GET /healthz only (200 while a lane is live, 503 when every lane is down).
What it hears is served by the backend (GET /phone/events, WS /phone/events/stream), not here.

Run: python -m miva_backend.phone_events   (compose: phone-listener)
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from miva_observability import Observability

from .application import ListenerApplication


def create_app(factory: Callable[[], ListenerApplication] = ListenerApplication, observability: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        obs = Observability("phone-listener").start() if observability else None
        try:
            async with factory() as la:
                app.state.la = la
                yield
        finally:
            if obs is not None:
                obs.stop()

    app = FastAPI(title="MIVA phone events listener", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz(request: Request) -> JSONResponse:
        listener = request.app.state.la.listener
        snap = await listener.current()
        return JSONResponse(snap.model_dump(mode="json"), status_code=200 if listener.healthy else 503)

    return app
