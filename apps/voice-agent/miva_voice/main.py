"""MIVA voice agent / Meet bot HTTP entrypoint.

- POST /join   {meet_url, incident_id, domain_restricted}  -> joins the call (bearer MEET_BOT_TOKEN if set)
- POST /leave
- GET  /status
- GET  /healthz

Local Mac:  make voice      (visible Chrome; sign in once with `make meet-signin`)
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from miva_config import settings
from miva_contracts import JoinRequest, MeetingStatus

from .application import VoiceAgentApplication
from .meet.join import JoinError


def create_app(factory: Callable[[], VoiceAgentApplication] = VoiceAgentApplication) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory() as va:
            app.state.va = va
            yield

    app = FastAPI(title="MIVA voice agent", lifespan=lifespan)

    def require_token(authorization: str = Header(default="")) -> None:
        tok = settings().meet_bot_token
        if tok and not secrets.compare_digest(authorization, f"Bearer {tok.get_secret_value()}"):
            raise HTTPException(status_code=401, detail="unauthorised")

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/status")
    def status(request: Request) -> MeetingStatus:
        return request.app.state.va.status()

    @app.post("/join", dependencies=[Depends(require_token)])
    async def join(req: JoinRequest, request: Request) -> MeetingStatus:
        va: VoiceAgentApplication = request.app.state.va
        try:
            session = await va.join(req)
        except JoinError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        except RuntimeError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        return session.status()

    @app.post("/leave", dependencies=[Depends(require_token)])
    async def leave(request: Request) -> MeetingStatus:
        await request.app.state.va.leave()
        return request.app.state.va.status()

    return app


app = create_app()
