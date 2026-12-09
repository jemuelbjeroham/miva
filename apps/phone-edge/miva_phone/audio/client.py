"""The call audio client (systemd miva-phone-audio): every connected call's audio <-> MIVA's miva-wss.

For each call the edge reports connected (`CallTracker`), one `CallStream`: a WebSocket to miva-wss
(`audio_ws_url`, bearer PHONE_AUDIO_TOKEN, wire models miva_contracts.call_audio), `hello` first, then
- up:   20 ms frames of the caller's voice from the virtual speaker (pw-record <- miva_in) as binary frames;
- down: MIVA's voice (binary) into the virtual mic (pw-play -> miva_out); `flush` drops what is queued; `end` stops.
miva-wss unreachable or dropped mid-call: reconnect with backoff while the call lasts. The call ends: `end`, close.
The call is taken on the handset (the phone's call audio leaves the VM: `audio.transport_changed` idle while the
call is up): the stream stops without hanging up, and is not restarted for that call.
The other party's number crosses only this authenticated socket (MIVA needs it); it is never logged in full.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

from miva_contracts.call_audio import (
    CallAudioEnd,
    CallAudioFlush,
    CallAudioHello,
    CallAudioReady,
    frame_bytes,
    parse_control,
)
from miva_contracts.events import CloudEvent
from pydantic import ValidationError

from .calls import CallTracker, LiveCall
from .pipes import AudioPipes

log = logging.getLogger(__name__)


class Socket(Protocol):
    async def send(self, message: str | bytes) -> None: ...
    def __aiter__(self) -> AsyncIterator[str | bytes]: ...


Connector = Callable[[str, dict[str, str]], AbstractAsyncContextManager[Any]]


def websockets_connector(url: str, headers: dict[str, str]) -> AbstractAsyncContextManager[Any]:
    from websockets.asyncio.client import connect

    return connect(url, additional_headers=headers, open_timeout=5, max_size=1 << 20, ping_interval=10)


class CallStream:
    def __init__(self, call: LiveCall, *, url: str, token: str | None, connect: Connector,
                 pipes: Callable[[], AudioPipes], in_rate: int = 16_000, out_rate: int = 24_000, frame_ms: int = 20,
                 backoff_max_s: float = 10.0) -> None:  # fmt: skip
        self.call, self.url, self.connect, self.pipes = call, url, connect, pipes
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.hello = CallAudioHello(call_id=call.call_id, subject=call.subject, direction=call.direction,  # type: ignore[arg-type]
                                    number=call.number, name=call.name, in_rate=in_rate, out_rate=out_rate,
                                    frame_ms=frame_ms)  # fmt: skip
        self.frame = frame_bytes(in_rate, frame_ms)
        self.backoff_max_s = backoff_max_s
        self.stop = asyncio.Event()
        self.frames_up = self.bytes_down = self.flushes = self.connects = 0

    async def run(self) -> None:
        delay = 0.5
        while not self.stop.is_set():
            try:
                if await self._session():
                    return  # the call ended, or MIVA ended the session: do not reconnect
            except (OSError, TimeoutError, ValidationError) as e:
                log.warning("miva-wss unavailable during the call", extra={"subject": self.call.subject,
                            "error": type(e).__name__, "retry_s": delay})  # fmt: skip
            except Exception as e:  # noqa: BLE001 - a dropped socket (websockets.ConnectionClosed...) is retried
                log.warning("call audio session dropped", extra={"subject": self.call.subject,
                            "error": f"{type(e).__name__}: {str(e)[:120]}", "retry_s": delay})  # fmt: skip
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stop.wait(), delay)
            delay = min(delay * 2, self.backoff_max_s)

    async def _session(self) -> bool:
        async with self.connect(self.url, self.headers) as ws:
            self.connects += 1
            await ws.send(self.hello.model_dump_json())
            pipes = self.pipes()
            await pipes.start()
            log.info("call audio connected", extra={"subject": self.call.subject, "call_id": self.call.call_id})
            tasks = {asyncio.create_task(self._up(ws, pipes)), asyncio.create_task(self._down(ws, pipes))}
            stopper = asyncio.create_task(self.stop.wait())
            try:
                done, _ = await asyncio.wait(tasks | {stopper}, return_when=asyncio.FIRST_COMPLETED)
                if stopper in done:
                    with contextlib.suppress(Exception):
                        await ws.send(CallAudioEnd(reason="call ended").model_dump_json())
                    return True
                for t in done:
                    if t.exception() is not None:
                        raise t.exception()  # type: ignore[misc]
                    if t.result() == "end":
                        return True  # MIVA ended the session
                return False  # the socket closed: reconnect while the call lasts
            finally:
                for t in (*tasks, stopper):
                    t.cancel()
                await asyncio.gather(*tasks, stopper, return_exceptions=True)
                await pipes.close()
                log.info("call audio closed", extra={"subject": self.call.subject, "frames_up": self.frames_up,
                         "bytes_down": self.bytes_down, "flushes": self.flushes})  # fmt: skip

    async def _up(self, ws: Socket, pipes: AudioPipes) -> str:
        while True:
            pcm = await pipes.read(self.frame)
            if not pcm:
                raise RuntimeError("the capture from the virtual speaker stopped")
            await ws.send(pcm)
            self.frames_up += 1

    async def _down(self, ws: Socket, pipes: AudioPipes) -> str:
        async for msg in ws:
            if isinstance(msg, bytes):
                await pipes.write(msg)
                self.bytes_down += len(msg)
                continue
            ctl = parse_control(msg)
            if isinstance(ctl, CallAudioFlush):
                await pipes.flush()
                self.flushes += 1
            elif isinstance(ctl, CallAudioEnd):
                log.info("miva-wss ended the call audio", extra={"subject": self.call.subject, "reason": ctl.reason})
                return "end"
            elif isinstance(ctl, CallAudioReady):
                log.info("miva-wss ready", extra={"subject": self.call.subject, "agent": ctl.agent})
        return "closed"


class CallAudioClient:
    """Starts a `CallStream` when a call connects and stops it when the call ends."""

    HANDSET_GRACE_S = 2.0  # the call audio link settles in its first seconds: idle then is not the handset

    def __init__(
        self,
        events: Callable[[], AsyncIterator[list[CloudEvent] | CloudEvent]],
        stream: Callable[[LiveCall], CallStream],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.events, self.make_stream, self.clock = events, stream, clock
        self.tracker = CallTracker()
        self.streams: dict[str, tuple[CallStream, asyncio.Task]] = {}
        self.on_handset: set[str] = set()  # calls the owner took on the phone itself: MIVA stays off them
        self.started_at: dict[str, float] = {}

    def _start(self, call: LiveCall) -> None:
        if call.subject in self.streams or call.subject in self.on_handset:
            return
        s = self.make_stream(call)
        self.streams[call.subject] = (s, asyncio.create_task(s.run()))
        self.started_at[call.subject] = self.clock()
        log.info("call connected: streaming its audio", extra={"subject": call.subject})

    async def _stop(self, subject: str) -> None:
        entry = self.streams.pop(subject, None)
        self.started_at.pop(subject, None)
        if entry is None:
            return
        s, task = entry
        s.stop.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)
        log.info("call over: audio stream stopped", extra={"subject": subject})

    async def _handset(self) -> None:
        """The call audio left the VM while calls are up: the owner took the call on the phone."""
        now = self.clock()
        for subject in [s for s in self.streams if now - self.started_at.get(s, now) >= self.HANDSET_GRACE_S]:
            self.on_handset.add(subject)
            log.info("call taken on the handset: MIVA leaves it", extra={"subject": subject})
            await self._stop(subject)

    async def handle(self, item: list[CloudEvent] | CloudEvent) -> None:
        if isinstance(item, list):  # snapshot after a (re)connect: keep exactly the calls that are up now
            self.tracker = CallTracker.from_events(item)
            for subject in [s for s in self.streams if s not in self.tracker.live]:
                await self._stop(subject)
            for call in self.tracker.live.values():
                self._start(call)
            return
        if item.subject == "audio" and (item.data or {}).get("state") == "idle" and self.streams:
            await self._handset()
            return
        change = self.tracker.apply(item)
        if change is None:
            return
        if change[0] == "start" and change[1] is not None:
            self._start(change[1])
        else:
            self.on_handset.discard(item.subject)
            await self._stop(item.subject)

    async def run(self) -> None:
        try:
            async for item in self.events():
                await self.handle(item)
        finally:
            for subject in list(self.streams):
                await self._stop(subject)
