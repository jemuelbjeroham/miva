"""miva_phone HTTP entrypoint (:8050). Every route but /healthz needs `Authorization: Bearer PHONE_EDGE_TOKEN`.
Each route's operation id is the tool name MIVA uses.

- POST /calls                     dial_number          {number}: +91, toll-free (1800) or a short code (121)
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
- GET  /events?types=call.,phone.  stream_events        live CloudEvents (SSE; direct events; Last-Event-ID replays)
- GET  /events/recent?limit=50     recent_events        the last events of every kind (Kafka-only ones too)
- GET  /events/relay              relay_status         the Kafka relay: connected, sent, how far behind
- GET  /healthz

Run: python -m miva_phone   (systemd: miva-phone.service on the phone edge VM)
"""

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from miva_contracts.events import CloudEvent, KafkaRelayStatus, event_name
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


def sse_frame(ev: CloudEvent) -> str:
    """One Server-Sent Event: the CloudEvent as JSON, with its id (for Last-Event-ID) and type."""
    return f"id: {ev.id}\nevent: {ev.type}\ndata: {ev.model_dump_json()}\n\n"


def _wanted(ev: CloudEvent, prefixes: list[str] | None) -> bool:
    return not prefixes or any(event_name(ev.type).startswith(p) for p in prefixes)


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

    @app.get("/events", dependencies=auth, operation_id="stream_events")
    async def stream_events(
        request: Request, types: str | None = None, last_event_id: str | None = Header(default=None)
    ) -> StreamingResponse:
        pa = request.app.state.pa
        wanted = [t.strip() for t in types.split(",") if t.strip()] if types else None
        keepalive = pa.cfg.phone_edge.events_keepalive_s

        async def frames():
            replay, q = pa.direct.open(last_event_id)
            try:
                for ev in replay:
                    if _wanted(ev, wanted):
                        yield sse_frame(ev)
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), keepalive)
                    except TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": keepalive\n\n"
                        continue
                    if ev is None:  # cut off for falling behind: reconnect with Last-Event-ID
                        return
                    if _wanted(ev, wanted):
                        yield sse_frame(ev)
            finally:
                pa.direct.close(q)

        return StreamingResponse(frames(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})  # fmt: skip

    @app.get("/events/recent", dependencies=auth, operation_id="recent_events")
    async def recent_events(
        request: Request, limit: int = Query(default=50, ge=1, le=1000), type: str | None = None
    ) -> list[CloudEvent]:
        evs = [e for e in request.app.state.pa.direct.recent if _wanted(e, [type] if type else None)]
        return evs[-limit:]

    @app.get("/events/relay", dependencies=auth, operation_id="relay_status")
    async def relay_status(request: Request) -> KafkaRelayStatus:
        pa = request.app.state.pa
        relay = pa.relay
        if relay is None:
            return KafkaRelayStatus(enabled=False)
        st = relay.status
        outbox = {t: pa.outbox.last_offset(t) for t in relay.topics}
        sent_at = datetime.fromtimestamp(st.last_sent_at, UTC) if st.last_sent_at else None
        return KafkaRelayStatus(enabled=True, connected=st.connected, bootstrap=pa.cfg.phone_edge.kafka_bootstrap,
                                sent=st.sent, positions=dict(st.positions), outbox=outbox,
                                lag=sum(max(0, outbox[t] - st.positions.get(t, -1)) for t in outbox),
                                last_error=st.last_error, last_sent_at=sent_at)  # fmt: skip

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
