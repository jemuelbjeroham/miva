"""MIVA voice agent / Meet bot HTTP entrypoint.

- POST /join   {meet_url, incident_id, domain_restricted}  -> joins the call (bearer MEET_BOT_TOKEN if set)
- POST /leave
- /meet/*      in-call actions for the MCP server's MeetingRoom adapter (bearer MEET_BOT_TOKEN):
               POST /meet/chat, GET /meet/chat, POST /meet/chat/screen, POST /meet/participants, POST /meet/end
- WS   /voice/{session}?ticket=  push-to-talk from the operator / SRE console (frames: miva_contracts.voice). The
                          ticket (signed by the backend for the signed-in user, one minute, single use) says who is
                          talking and on which console; never a frame. No valid ticket: the socket is refused.
- WS   /chat/{id|new}    console chat (frames: miva_contracts.chat): the same agent, tools, ticket form and approval
                          cards as voice, in text; turns stored on the backend's conversation (compacted there).
- GET  /status
- GET  /healthz

Local Mac:  make voice      (visible Chrome; sign in once with `make meet-signin`)
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from miva_auth.tokens import TokenError, signing_key, verify
from miva_config import settings
from miva_contracts import (
    AddParticipantRequest,
    ChatSendRequest,
    JoinRequest,
    MeetActionResult,
    MeetingStatus,
    ScreenShareRequest,
)
from miva_contracts.auth import Principal
from miva_contracts.chat import NEW_CONVERSATION
from miva_contracts.conversations import CONVERSATION_ID_PATTERN
from miva_contracts.voice import INBOUND, VoiceContextFrame

from .application import VoiceAgentApplication
from .console.state import Console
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

    # ---- console push-to-talk (browser -> here). Gemini Live, the ticket form and confirmations live behind it.
    @app.websocket("/voice/{session_id}")
    async def console_voice(ws: WebSocket, session_id: str, ticket: str = "") -> None:
        who = await _admit(ws, ticket)
        if who is False:
            return
        await ws.accept()
        transport = WsConsoleTransport(ws)
        first = await transport.receive()
        console = who[1] if who else console_of(first)
        transport.push_back(first)
        log.info("console socket opened", extra={"console": console, "user": who[0].username if who else None})
        seat, principal = (who[0].seat, who[0]) if who else (CONSOLE_SEAT, None)
        await ws.app.state.va.console(session_id[:64], console, seat, transport, principal=principal)

    # ---- console chat (browser -> here): the console's MIVA in text, same tools, form and approvals as voice.
    @app.websocket("/chat/{conversation_id}")
    async def console_chat(ws: WebSocket, conversation_id: str, ticket: str = "") -> None:
        who = await _admit(ws, ticket)
        if who is False:
            return
        await ws.accept()
        transport = WsConsoleTransport(ws)
        first = await transport.receive()
        console = who[1] if who else console_of(first)
        transport.push_back(first)
        cid = None if conversation_id == NEW_CONVERSATION else conversation_id
        if cid is not None and not re.fullmatch(CONVERSATION_ID_PATTERN, cid):
            log.warning("chat socket with a malformed conversation id: starting a new one")
            cid = None
        log.info("chat socket opened", extra={"console": console, "resume": cid is not None,
                                               "user": who[0].username if who else None})  # fmt: skip
        seat, principal = (who[0].seat, who[0]) if who else (CONSOLE_SEAT, None)
        await ws.app.state.va.chat(cid, console, seat, transport, principal=principal)

    async def _admit(ws: WebSocket, ticket: str):
        """(principal, console) from a valid ticket; None when sign-in is off; False when refused (socket closed)."""
        cfg = settings()
        if not cfg.auth.enabled:
            return None
        try:
            claims = verify(ticket, ws.app.state.ticket_key, typ="ws", seen=ws.app.state.seen_tickets)
            return Principal.model_validate(claims["user"]), claims["console"]
        except (TokenError, KeyError, ValueError) as e:
            log.warning("console socket refused: no valid ticket", extra={"error": str(e)[:80]})
            await ws.close(code=4401, reason="sign in again")
            return False

    cfg = settings()
    app.state.ticket_key, source = signing_key(
        cfg.auth_secret.get_secret_value() if cfg.auth_secret else None,
        cfg.meet_bot_token.get_secret_value() if cfg.meet_bot_token else None,
    )
    app.state.seen_tickets = {}
    log.info("console socket tickets", extra={"key": source, "auth": cfg.auth.enabled})
    return app


CONSOLE_SEAT = "console:unverified"  # until console seats sign in; never taken from a frame


def console_of(first: bytes | str | None) -> Console:
    """The console page that opened the socket (its first frame is the context frame). Default: operator."""
    if isinstance(first, str):
        try:
            frame = INBOUND.validate_json(first)
        except ValueError:
            return "operator"
        if isinstance(frame, VoiceContextFrame):
            return frame.console
    return "operator"


class WsConsoleTransport:
    """FastAPI WebSocket -> ConsoleTransport (None when the browser goes away)."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self._first: list[bytes | str | None] = []

    def push_back(self, msg: bytes | str | None) -> None:
        self._first.append(msg)

    async def receive(self) -> bytes | str | None:
        if self._first:
            return self._first.pop()
        try:
            msg = await self.ws.receive()
        except (WebSocketDisconnect, RuntimeError):
            return None
        if msg.get("type") == "websocket.disconnect":
            return None
        return msg.get("bytes") if msg.get("bytes") is not None else msg.get("text")

    async def send_bytes(self, data: bytes) -> None:
        await self.ws.send_bytes(data)

    async def send_text(self, data: str) -> None:
        await self.ws.send_text(data)


app = create_app()
