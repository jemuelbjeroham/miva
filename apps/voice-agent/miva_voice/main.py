"""MIVA voice agent / Meet bot HTTP entrypoint.

- POST /join   {meet_url, incident_id, domain_restricted}  -> joins the call (bearer MEET_BOT_TOKEN if set)
- POST /leave
- /meet/*      in-call actions for the MCP server's MeetingRoom adapter (bearer MEET_BOT_TOKEN):
               POST /meet/chat, GET /meet/chat, POST /meet/chat/screen, POST /meet/participants, POST /meet/end
- GET  /status
- GET  /healthz

Local Mac:  make voice      (visible Chrome; sign in once with `make meet-signin`)
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from miva_config import settings
from miva_contracts import (
    AddParticipantRequest,
    ChatSendRequest,
    JoinRequest,
    MeetActionResult,
    MeetingStatus,
    ScreenShareRequest,
)

from .application import VoiceAgentApplication
from .meet.actions import MeetingActions
from .meet.controls import MeetControlError
from .meet.join import JoinError

log = logging.getLogger(__name__)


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

    # ---- in-call actions (MCP server -> here). The MCP dispatcher already applied policy, limits and audit.
    def _actions(request: Request) -> MeetingActions:
        session = getattr(request.app.state.va, "session", None)
        if session is None or not session.active or session.page_parts is None or session.page_parts.actions is None:
            raise HTTPException(status_code=409, detail="not in a meeting")
        return session.page_parts.actions

    async def _run(coro) -> MeetActionResult:
        try:
            return await coro
        except MeetControlError as e:
            return MeetActionResult(ok=False, detail=str(e))
        except Exception as e:  # noqa: BLE001 - a failed click is a result for the model, not a 500
            log.warning("meeting action failed", exc_info=True)
            return MeetActionResult(ok=False, detail=f"Meet action failed: {type(e).__name__}")

    @app.post("/meet/chat", dependencies=[Depends(require_token)])
    async def chat_send(body: ChatSendRequest, request: Request) -> MeetActionResult:
        return await _run(_actions(request).send_chat(body.text))

    @app.get("/meet/chat", dependencies=[Depends(require_token)])
    async def chat_read(request: Request, limit: int = Query(20, ge=1, le=100)) -> MeetActionResult:
        return await _run(_actions(request).read_chat(limit))

    @app.post("/meet/chat/screen", dependencies=[Depends(require_token)])
    async def chat_screen(body: ScreenShareRequest, request: Request) -> MeetActionResult:
        return await _run(_actions(request).share_screen(body.mode, body.focus))

    @app.post("/meet/participants", dependencies=[Depends(require_token)])
    async def add_participant(body: AddParticipantRequest, request: Request) -> MeetActionResult:
        return await _run(_actions(request).add_participant(body.email))

    @app.post("/meet/end", dependencies=[Depends(require_token)])
    async def end_meeting(request: Request) -> MeetActionResult:
        va: VoiceAgentApplication = request.app.state.va
        result = await _run(_actions(request).end_meeting())
        if result.ok:  # the call is over for MIVA: stop the session once this response is on its way

            async def leave_soon() -> None:
                await asyncio.sleep(1.0)
                await va.leave()

            request.app.state.ending = asyncio.create_task(leave_soon(), name="leave-after-end")
        return result

    return app


app = create_app()
