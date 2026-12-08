"""miva_phone HTTP entrypoint (:8050). Every route but /healthz needs `Authorization: Bearer PHONE_EDGE_TOKEN`.
Each route's operation id is the tool name MIVA uses.

- POST /calls                     dial_number          {number}: an Indian (+91) or toll-free (1800) number
- POST /calls/contact             dial_contact         {name, label?}: a contact from the phonebook cache
- GET  /calls                     list_calls           the calls the phone has now
- POST /calls/answer              answer_call          {call_id?}: answer the ringing call (a waiting one: the
                                                       active call goes on hold)
- POST /calls/hangup              hang_up              {call_id?}: hang up one call
- POST /calls/hangup-all          hang_up_all          hang up every call (a conference call included)
- POST /calls/hold                put_on_hold          hold the active call
- POST /calls/unhold              release_on_hold      resume the held call (an active one swaps onto hold)
- POST /calls/tones               send_tones           {tones}: keypad presses on the active call (0-9 * # A-D)
- GET  /calls/missed?limit=10     get_missedcalls      missed calls, newest first
- GET  /calls/last                last_called          the last number dialled from the phone
- GET  /contacts?refresh=false     get_contacts         the whole contacts cache (pulled first if empty)
- GET  /contacts/{name}/number    get_number           a contact's numbers (several matches: all of them)
- POST /contacts/refresh          refresh_contacts     pull the phonebook again
- POST /bluetooth/connect         connect_bluetooth
- POST /bluetooth/disconnect      disconnect_bluetooth
- GET  /status                    phone_status         adapter, phone, telephony, audio link, calls, cache
- GET  /healthz

Run: python -m miva_phone   (systemd: miva-phone.service on the phone edge VM)
"""

import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from miva_contracts.phone import (
    BluetoothState,
    CallActionResult,
    CallHistoryEntry,
    CallTarget,
    ContactList,
    ContactMatch,
    ContactsRefreshResult,
    DialContactRequest,
    DialNumberRequest,
    DialResult,
    PhoneCall,
    PhoneStatus,
    SendTonesRequest,
)
from miva_observability import get_logger

from .application import PhoneApplication
from .desk import PhoneDesk
from .errors import PhoneError

log = get_logger(__name__)


def create_app(factory: Callable[[], PhoneApplication] = PhoneApplication) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory() as pa:
            app.state.pa = pa
            yield

    app = FastAPI(title="MIVA phone edge (miva_phone)", lifespan=lifespan)

    @app.exception_handler(PhoneError)
    async def phone_error(_: Request, e: PhoneError) -> JSONResponse:
        return JSONResponse(status_code=e.status, content={"detail": e.detail, **e.extra})

    def require_token(request: Request, authorization: str = Header(default="")) -> None:
        tok = request.app.state.pa.cfg.phone_edge_token
        if tok is None or not secrets.compare_digest(authorization, f"Bearer {tok.get_secret_value()}"):
            raise HTTPException(status_code=401, detail="unauthorised")

    def desk(request: Request) -> PhoneDesk:
        return request.app.state.pa.desk

    auth = [Depends(require_token)]

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.get("/status", dependencies=auth, operation_id="phone_status")
    async def status(request: Request) -> PhoneStatus:
        return await desk(request).status()

    @app.post("/calls", dependencies=auth, operation_id="dial_number")
    async def dial_number(req: DialNumberRequest, request: Request) -> DialResult:
        return await desk(request).dial_number(req.number)

    @app.post("/calls/contact", dependencies=auth, operation_id="dial_contact")
    async def dial_contact(req: DialContactRequest, request: Request) -> DialResult:
        return await desk(request).dial_contact(req.name, req.label)

    @app.get("/calls", dependencies=auth, operation_id="list_calls")
    async def list_calls(request: Request) -> list[PhoneCall]:
        return await desk(request).calls()

    @app.post("/calls/answer", dependencies=auth, operation_id="answer_call")
    async def answer_call(request: Request, req: CallTarget | None = None) -> CallActionResult:
        return await desk(request).answer_call(req.call_id if req else None)

    @app.post("/calls/hangup", dependencies=auth, operation_id="hang_up")
    async def hang_up(request: Request, req: CallTarget | None = None) -> CallActionResult:
        return await desk(request).hang_up(req.call_id if req else None)

    @app.post("/calls/hangup-all", dependencies=auth, operation_id="hang_up_all")
    async def hang_up_all(request: Request) -> CallActionResult:
        return await desk(request).hang_up_all()

    @app.post("/calls/hold", dependencies=auth, operation_id="put_on_hold")
    async def put_on_hold(request: Request) -> CallActionResult:
        return await desk(request).put_on_hold()

    @app.post("/calls/tones", dependencies=auth, operation_id="send_tones")
    async def send_tones(req: SendTonesRequest, request: Request) -> CallActionResult:
        return await desk(request).send_tones(req.tones)

    @app.post("/calls/unhold", dependencies=auth, operation_id="release_on_hold")
    async def release_on_hold(request: Request) -> CallActionResult:
        return await desk(request).release_on_hold()

    @app.get("/calls/missed", dependencies=auth, operation_id="get_missedcalls")
    async def missed(request: Request, limit: int = Query(default=10, ge=1, le=50)) -> list[CallHistoryEntry]:
        return await desk(request).missed_calls(limit)

    @app.get("/calls/last", dependencies=auth, operation_id="last_called")
    async def last_called(request: Request) -> CallHistoryEntry | None:
        return await desk(request).last_called()

    @app.get("/contacts", dependencies=auth, operation_id="get_contacts")
    async def get_contacts(request: Request, refresh: bool = False) -> ContactList:
        return await desk(request).get_contacts(refresh)

    @app.get("/contacts/{name}/number", dependencies=auth, operation_id="get_number")
    async def get_number(name: str, request: Request) -> ContactMatch:
        return await desk(request).get_number(name)

    @app.post("/contacts/refresh", dependencies=auth, operation_id="refresh_contacts")
    async def refresh_contacts(request: Request) -> ContactsRefreshResult:
        return await desk(request).refresh_contacts()

    @app.post("/bluetooth/connect", dependencies=auth, operation_id="connect_bluetooth")
    async def connect(request: Request) -> BluetoothState:
        return await desk(request).connect()

    @app.post("/bluetooth/disconnect", dependencies=auth, operation_id="disconnect_bluetooth")
    async def disconnect(request: Request) -> BluetoothState:
        return await desk(request).disconnect()

    return app


app = create_app()
