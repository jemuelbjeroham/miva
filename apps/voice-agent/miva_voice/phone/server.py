"""miva-wss: the phone edge's call audio (`WS /phone/call-audio`, one socket per call) and the caller agent's desk.

Socket handshake, in code: bearer PHONE_AUDIO_TOKEN (checked before accept; no token configured = every socket
refused), then the edge's `hello` (call, party, formats). Formats must match phone_audio. Then, only for MIVA's own
calls, `ready`, and the call agent runs: binary in = the caller; binary out = MIVA's voice; `flush` = drop MIVA's
queued voice; `end` either way. A call is cut after phone_audio.max_call_s.

MIVA's own calls (decided in code, `is_mivas`): an outgoing call with a brief (MIVA dialled it: dial_number leaves one
before every dial), an incoming call the incoming desk claimed just before it answered, a call MIVA already joined
(a reconnect mid-call), or a phone simulator call. Any other call is the owner's (placed or answered on the handset):
miva-wss answers `end` at once (the edge stops streaming that call and never hangs it up); no agent, no recording,
nothing on the console. When the store cannot say, the call is treated as the owner's.

HTTP (same bearer; the MCP server's tools and the backend):
- POST /phone/briefs                          CallBrief: why MIVA is calling (dial_number, before it rings)
- POST /phone/calls/{session_id}/owner-request OwnerRequest: the caller wants the owner (tool ask_owner)
- POST /phone/calls/{session_id}/messages      TakenMessage: a message for the owner (tool take_message)
- POST /phone/calls/{session_id}/owner-reply   OwnerReply: the owner's Take / Busy from the SRE console
- POST /phone/calls/{session_id}/report        ReportUpdate: fill / submit the call's form (fill_report, submit_report)
- GET  /phone/calls/live                       LiveCalls: the calls on now (party masked)
- WS   /phone/calls/{session_id}/listen        listen in on one call (both sides; never takes audio in)
- GET  /healthz                                up, the agent, how many calls are connected (no call data)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from miva_config import Settings
from miva_contracts.call_audio import (
    AUTO_ANSWER_PATH,
    CALL_AUDIO_PATH,
    LIVE_CALLS_PATH,
    TAP_CALLER,
    TAP_MIVA,
    AutoAnswerChange,
    AutoAnswerState,
    CallAudioEnd,
    CallAudioFlush,
    CallAudioHello,
    CallAudioReady,
    CallBrief,
    CallDeskResult,
    LiveCall,
    LiveCalls,
    OwnerReply,
    OwnerRequest,
    ReportResult,
    ReportUpdate,
    TakenMessage,
    TapHello,
    parse_control,
)
from miva_contracts.phone import mask
from pydantic import ValidationError

from .agents import CallAgent
from .auto_answer import AutoAnswerSwitch
from .recorder import CallRecorder
from .reporter import CallReporter, MemoryReporter
from .session import CallSession, now
from .store import CallStore, MemoryCallStore, SavedReport

log = logging.getLogger(__name__)
POLICY_VIOLATION = 1008


@dataclass
class PhoneDeps:
    agent: Callable[[], CallAgent]
    store: CallStore = field(default_factory=MemoryCallStore)
    reporter: CallReporter = field(default_factory=MemoryReporter)
    background: list[Callable[[], Awaitable[None]]] = field(default_factory=list)  # e.g. the incoming desk
    closers: list[Callable[[], Awaitable[None]]] = field(default_factory=list)
    auto_answer: AutoAnswerSwitch | None = None  # None: a switch on `store`, defaulting to phone_audio.auto_answer


class Taps:
    """Listeners on a call (listen only). Each gets its own small queue; a slow listener loses audio, never the call."""

    def __init__(self) -> None:
        self.by_call: dict[str, set[asyncio.Queue]] = {}

    def add(self, session_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=400)
        self.by_call.setdefault(session_id, set()).add(q)
        return q

    def remove(self, session_id: str, q: asyncio.Queue) -> None:
        self.by_call.get(session_id, set()).discard(q)

    def push(self, session_id: str, item: bytes | str | None) -> None:
        for q in self.by_call.get(session_id, ()):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(item)

    def close(self, session_id: str) -> None:
        self.push(session_id, None)
        self.by_call.pop(session_id, None)


class _Output:
    def __init__(self, ws: WebSocket, recorder: CallRecorder | None = None,
                 tap: Callable[[bytes | str], None] | None = None) -> None:  # fmt: skip
        self.ws, self.recorder, self.tap = ws, recorder, tap
        self.bytes = self.flushes = 0

    async def send_pcm(self, pcm: bytes) -> None:
        await self.ws.send_bytes(pcm)
        self.bytes += len(pcm)
        if self.recorder is not None:
            self.recorder.miva(pcm)
        if self.tap is not None:
            self.tap(bytes([TAP_MIVA]) + pcm)

    async def flush(self) -> None:
        await self.ws.send_text(CallAudioFlush().model_dump_json())
        self.flushes += 1
        if self.tap is not None:
            self.tap(CallAudioFlush().model_dump_json())


def create_app(cfg: Settings, deps: PhoneDeps) -> FastAPI:
    pa = cfg.phone_audio
    token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else ""
    sessions: dict[str, CallSession] = {}
    taps = Taps()
    switch = deps.auto_answer or AutoAnswerSwitch(deps.store, pa.auto_answer)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        tasks = [asyncio.create_task(job()) for job in deps.background]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for close in deps.closers:
                with contextlib.suppress(Exception):
                    await close()

    app = FastAPI(title="miva-wss (phone call audio + the caller agent)", lifespan=lifespan)
    app.state.calls = sessions

    def bearer(authorization: str = Header(default="")) -> None:
        if not token or not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise HTTPException(status_code=401, detail="unauthorised")

    def session_of(session_id: str) -> CallSession:
        s = sessions.get(session_id)
        if s is None:
            raise HTTPException(status_code=404, detail="no such call (it may have ended)")
        return s

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "agent": pa.agent, "calls": len(sessions)}

    @app.post("/phone/briefs", dependencies=[Depends(bearer)])
    async def put_brief(brief: CallBrief) -> CallDeskResult:
        await deps.store.put_brief(brief)
        log.info("call brief stored", extra={"to": mask(brief.number), "chars": len(brief.message or "")})
        return CallDeskResult(ok=True, detail="MIVA will deliver the message when the call connects")

    @app.post("/phone/calls/{session_id}/owner-request", dependencies=[Depends(bearer)])
    async def owner_request(session_id: str, req: OwnerRequest) -> CallDeskResult:
        session_of(session_id).owner_asked(req.reason)
        log.info("owner asked for on a call", extra={"session_id": session_id})
        return CallDeskResult(ok=True, detail=f"{pa.owner_name} is notified on the console. Ask the caller to hold "
                                              "on; you will get a note with the answer.")  # fmt: skip

    @app.post("/phone/calls/{session_id}/messages", dependencies=[Depends(bearer)])
    async def take_message(session_id: str, msg: TakenMessage) -> CallDeskResult:
        session_of(session_id).message_taken(msg.message, msg.caller_name, msg.callback)
        return CallDeskResult(ok=True, detail=f"the message is on {pa.owner_name}'s console")

    @app.post("/phone/calls/{session_id}/owner-reply", dependencies=[Depends(bearer)])
    async def owner_reply(session_id: str, reply: OwnerReply) -> CallDeskResult:
        session_of(session_id).owner_replied(reply)
        log.info("owner replied on a call", extra={"session_id": session_id, "decision": reply.decision})
        return CallDeskResult(ok=True, detail=reply.decision)

    @app.post("/phone/calls/{session_id}/report", dependencies=[Depends(bearer)])
    async def report(session_id: str, upd: ReportUpdate) -> ReportResult:
        session = session_of(session_id)
        res = session.report(upd)
        log.info("call form", extra={"session_id": session_id, "fields": [e.field for e in upd.entries],
                 "submit": upd.submit, "complete": res.complete, "submitted": res.submitted})  # fmt: skip
        if upd.submit and res.ok and res.submitted and session.view.report is not None:
            await deps.store.save_report(SavedReport(session_id=session_id, at=now(), direction=session.view.direction,
                                                     party=session.view.party, report=session.view.report))  # fmt: skip
        return res

    @app.get(AUTO_ANSWER_PATH, dependencies=[Depends(bearer)])
    async def auto_answer() -> AutoAnswerState:
        return await switch.state()

    @app.post(AUTO_ANSWER_PATH, dependencies=[Depends(bearer)])
    async def set_auto_answer(change: AutoAnswerChange) -> AutoAnswerState:
        return await switch.set(change)

    @app.get(LIVE_CALLS_PATH, dependencies=[Depends(bearer)])
    def live_calls() -> LiveCalls:
        return LiveCalls(calls=[LiveCall(session_id=s.session_id, direction=s.view.direction, party=s.view.party,
                                         started_at=s.view.started_at, status=s.view.status,
                                         simulated=s.hello.simulated) for s in sessions.values()])  # fmt: skip

    @app.websocket("/phone/calls/{session_id}/listen")
    async def listen(ws: WebSocket, session_id: str) -> None:
        given = ws.headers.get("authorization", "")
        if not token or not secrets.compare_digest(given, f"Bearer {token}"):
            await ws.close(code=POLICY_VIOLATION)
            return
        session = sessions.get(session_id)
        if session is None:
            await ws.close(code=POLICY_VIOLATION, reason="no such call")
            return
        await ws.accept()
        q = taps.add(session_id)
        log.info("call tap opened", extra={"session_id": session_id})
        hello = TapHello(session_id=session_id, in_rate=session.hello.in_rate, out_rate=session.hello.out_rate)
        await ws.send_text(hello.model_dump_json())

        async def drain() -> None:  # listen only: whatever the listener sends is ignored; it closing ends the tap
            while (await ws.receive())["type"] != "websocket.disconnect":
                pass

        reader = asyncio.create_task(drain())
        try:
            while not reader.done():
                get = asyncio.create_task(q.get())
                done, _ = await asyncio.wait({get, reader}, return_when=asyncio.FIRST_COMPLETED)
                if get not in done:
                    get.cancel()
                    break
                item = get.result()
                if item is None:
                    await ws.send_text(CallAudioEnd(reason="call ended").model_dump_json())
                    break
                await (ws.send_bytes(item) if isinstance(item, bytes) else ws.send_text(item))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            taps.remove(session_id, q)
            with contextlib.suppress(Exception):
                await ws.close()
            log.info("call tap closed", extra={"session_id": session_id})

    @app.websocket(CALL_AUDIO_PATH)
    async def call_audio(ws: WebSocket) -> None:
        given = ws.headers.get("authorization", "")
        if not token or not secrets.compare_digest(given, f"Bearer {token}"):
            log.warning("call audio socket refused: bad or missing token")
            await ws.close(code=POLICY_VIOLATION)
            return
        await ws.accept()
        try:
            hello = parse_control(await asyncio.wait_for(ws.receive_text(), 5))
        except (TimeoutError, ValidationError, WebSocketDisconnect, KeyError) as e:
            log.warning("call audio socket refused: no hello", extra={"error": type(e).__name__})
            with contextlib.suppress(Exception):
                await ws.close(code=POLICY_VIOLATION)
            return
        if not isinstance(hello, CallAudioHello):
            await ws.close(code=POLICY_VIOLATION)
            return
        if (hello.in_rate, hello.out_rate, hello.frame_ms) != (pa.in_rate, pa.out_rate, pa.frame_ms):
            await ws.send_text(CallAudioEnd(reason="audio format mismatch").model_dump_json())
            await ws.close(code=POLICY_VIOLATION)
            return
        if not await is_mivas(hello):
            log.info("call audio: the owner's call, MIVA stays off it", extra={"subject": hello.subject,
                     "direction": hello.direction})  # fmt: skip
            with contextlib.suppress(Exception):
                await ws.send_text(CallAudioEnd(reason="not MIVA's call").model_dump_json())
                await ws.close()
            return
        await serve_call(ws, hello)

    async def is_mivas(hello: CallAudioHello) -> bool:
        if hello.simulated:
            return True
        try:
            mine = await deps.store.is_claimed(hello.subject) or (
                hello.direction == "outgoing" and bool(hello.number) and await deps.store.has_brief(hello.number or "")
            )
            if mine:  # remembered for the call's length: a reconnect mid-call (brief already taken) is joined again
                await deps.store.claim_call(hello.subject, pa.max_call_s)
            return mine
        except Exception as e:  # noqa: BLE001 - cannot tell: never take over what may be the owner's own call
            log.warning("call audio: cannot tell whose call it is, MIVA stays off it",
                        extra={"subject": hello.subject, "error": type(e).__name__})  # fmt: skip
            return False

    async def serve_call(ws: WebSocket, hello: CallAudioHello) -> None:
        session = CallSession(f"PCA-{uuid.uuid4().hex[:12]}", hello, deps.reporter)
        sessions[session.session_id] = session
        agent = deps.agent()
        rec = (
            CallRecorder(pa.record_dir, session.session_id, hello.in_rate, hello.out_rate) if pa.record_calls else None
        )
        out = _Output(ws, rec, tap=lambda item: taps.push(session.session_id, item))
        queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)  # ~10 s of 20 ms frames
        state = {"frames": 0, "dropped": 0, "ended_by": "edge"}

        async def inbound() -> AsyncIterator[bytes]:
            while (pcm := await queue.get()) is not None:
                yield pcm

        async def reader() -> None:
            try:
                while True:
                    msg = await ws.receive()
                    if msg["type"] == "websocket.disconnect":
                        return
                    if (data := msg.get("bytes")) is not None:
                        state["frames"] += 1
                        if rec is not None:
                            rec.caller(data)
                        taps.push(session.session_id, bytes([TAP_CALLER]) + data)
                        if queue.full():  # the agent is behind: drop the oldest audio, never block the socket
                            queue.get_nowait()
                            state["dropped"] += 1
                        queue.put_nowait(data)
                    elif (text := msg.get("text")) is not None and isinstance(parse_control(text), CallAudioEnd):
                        return
            except (WebSocketDisconnect, ValidationError):
                return
            finally:
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

        log.info("call audio connected", extra={"session_id": session.session_id, "subject": hello.subject,
                 "call_id": hello.call_id, "direction": hello.direction, "agent": agent.name,
                 "party": mask(hello.number) if hello.number else None})  # fmt: skip
        session.publish()
        await ws.send_text(CallAudioReady(session_id=session.session_id, agent=agent.name).model_dump_json())  # type: ignore[arg-type]
        read = asyncio.create_task(reader())
        run = asyncio.create_task(agent.run(session, inbound(), out))
        try:
            done, _ = await asyncio.wait({read, run}, timeout=pa.max_call_s, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                state["ended_by"] = "max_call_s"
            elif run in done and read not in done:
                state["ended_by"] = "agent"
                if (err := run.exception()) is not None:
                    log.warning(
                        "call agent failed",
                        extra={"session_id": session.session_id, "error": f"{type(err).__name__}: {str(err)[:200]}"},
                    )
            if state["ended_by"] != "edge":
                with contextlib.suppress(Exception):
                    await ws.send_text(CallAudioEnd(reason=state["ended_by"]).model_dump_json())
            else:  # the edge ended it: let the agent finish its bookkeeping
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(run), 3)
        finally:
            for t in (read, run):
                t.cancel()
            await asyncio.gather(read, run, return_exceptions=True)
            sessions.pop(session.session_id, None)
            taps.close(session.session_id)
            if rec is not None:
                with contextlib.suppress(Exception):
                    saved = await rec.save()
                    log.info(
                        "call recorded", extra={"session_id": session.session_id, "files": [p.name for p in saved]}
                    )
            if session.view.status != "ended" and agent.name != "live":  # the caller agent wraps up on its own
                session.update(status="ended", end_reason=state["ended_by"])
            with contextlib.suppress(Exception):
                await ws.close()
            log.info("call audio closed", extra={"session_id": session.session_id, "subject": hello.subject,
                     "frames_in": state["frames"], "dropped_in": state["dropped"], "bytes_out": out.bytes,
                     "flushes": out.flushes, "ended_by": state["ended_by"]})  # fmt: skip

    return app
