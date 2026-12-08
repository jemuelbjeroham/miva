"""miva-wss: the phone edge's call audio arrives here (`WS /phone/call-audio`), one socket per call.

Handshake, in code: bearer PHONE_AUDIO_TOKEN (checked before accept; no token configured = every socket refused),
then the edge's `hello` (call id, subject, formats). Formats must match phone_audio (in_rate, out_rate, frame_ms).
Then `ready`, and the call agent runs: binary frames in = the caller; binary frames out = MIVA's voice;
`flush` = drop MIVA's queued voice; `end` either way. A call is cut after phone_audio.max_call_s.

GET /healthz: up, and how many calls are connected (no call data).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import uuid
from collections.abc import AsyncIterator, Callable

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from miva_config import Settings
from miva_contracts.call_audio import (
    CALL_AUDIO_PATH,
    CallAudioEnd,
    CallAudioFlush,
    CallAudioHello,
    CallAudioReady,
    parse_control,
)
from pydantic import ValidationError

from .agents import CallAgent

log = logging.getLogger(__name__)
POLICY_VIOLATION = 1008


class _Output:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.bytes = self.flushes = 0

    async def send_pcm(self, pcm: bytes) -> None:
        await self.ws.send_bytes(pcm)
        self.bytes += len(pcm)

    async def flush(self) -> None:
        await self.ws.send_text(CallAudioFlush().model_dump_json())
        self.flushes += 1


def create_app(cfg: Settings, agent_factory: Callable[[], CallAgent]) -> FastAPI:
    pa = cfg.phone_audio
    token = cfg.phone_audio_token.get_secret_value() if cfg.phone_audio_token else ""
    app = FastAPI(title="miva-wss (phone call audio)")
    app.state.calls = {}

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "agent": pa.agent, "calls": len(app.state.calls)}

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
        await serve_call(ws, hello)

    async def serve_call(ws: WebSocket, hello: CallAudioHello) -> None:
        session_id = f"PCA-{uuid.uuid4().hex[:12]}"
        agent = agent_factory()
        app.state.calls[session_id] = hello.subject
        out = _Output(ws)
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

        log.info("call audio connected", extra={"session_id": session_id, "subject": hello.subject,
                 "call_id": hello.call_id, "direction": hello.direction, "agent": agent.name})  # fmt: skip
        await ws.send_text(CallAudioReady(session_id=session_id, agent=agent.name).model_dump_json())  # type: ignore[arg-type]
        read = asyncio.create_task(reader())
        run = asyncio.create_task(agent.run(hello, inbound(), out))
        try:
            done, _ = await asyncio.wait({read, run}, timeout=pa.max_call_s, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                state["ended_by"] = "max_call_s"
            elif run in done and read not in done:
                state["ended_by"] = "agent"
                if (err := run.exception()) is not None:
                    log.warning(
                        "call agent failed",
                        extra={"session_id": session_id, "error": f"{type(err).__name__}: {str(err)[:200]}"},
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
            app.state.calls.pop(session_id, None)
            with contextlib.suppress(Exception):
                await ws.close()
            log.info("call audio closed", extra={"session_id": session_id, "subject": hello.subject,
                     "frames_in": state["frames"], "dropped_in": state["dropped"], "bytes_out": out.bytes,
                     "flushes": out.flushes, "ended_by": state["ended_by"]})  # fmt: skip

    return app
