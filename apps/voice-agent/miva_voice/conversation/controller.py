"""Conversation controller: the only component allowed to open Gemini Live.

LISTENING: watch partial + final transcripts for the wake word. Zero Live calls.
On wake  : in PARALLEL -> (a) assemble context, (b) connect Live. Then send context (+ latest keyframes),
           then the buffered audio from just before the wake word, then live meeting audio.
ENGAGED  : stream audio; play responses; any human speech while MIVA talks -> flush playback.
Timeout  : close Live, back to LISTENING. "stop"/"wait" -> flush + close immediately.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Protocol

from miva_observability import bind_context, get_tracer

from ..audio.ring_buffer import RollingAudioBuffer
from ..core.bus import Subscription
from ..core.clock import Clock
from ..core.events import AudioChunk, PartialTranscript, UtteranceEvent
from .context import ContextAssembler, WakeTrigger
from .responder import Responder, ResponderSession
from .state import ConversationStateMachine, ConvState
from .wake import WakeWordDetector, is_stop

log = logging.getLogger(__name__)
tracer = get_tracer(__name__)


class AudioOut(Protocol):
    async def play(self, pcm: bytes, sample_rate: int) -> None: ...
    async def flush(self) -> None: ...


class ConversationController:
    def __init__(
        self,
        *,
        partials: Subscription[PartialTranscript],
        utterances: Subscription[UtteranceEvent],
        audio: Subscription[AudioChunk],
        buffer: RollingAudioBuffer,
        wake: WakeWordDetector,
        state: ConversationStateMachine,
        assembler: ContextAssembler,
        responder: Responder,
        audio_out: AudioOut,
        clock: Clock,
        output_rate: int = 24_000,
        pre_wake_s: float = 0.4,
        on_stop: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.partials, self.utterances, self.audio, self.buffer = partials, utterances, audio, buffer
        self.wake, self.state, self.assembler, self.responder = wake, state, assembler, responder
        self.out, self.clock, self.output_rate, self.pre_wake_s = audio_out, clock, output_rate, pre_wake_s
        self.on_stop = on_stop
        self.session: ResponderSession | None = None
        self._woken_segments: set[str] = set()
        self._speaking = False
        self._pump: asyncio.Task | None = None
        self.wakes = 0
        self.live_connects = 0

    # ---- workers (run in parallel by the session supervisor) -------------------------------------------
    async def run_audio(self) -> None:
        async for chunk in self.audio:
            self.buffer.append(chunk)
            if self.session is not None:
                await self.session.send_audio(chunk.pcm)

    async def run_partials(self) -> None:
        async for p in self.partials:
            if self._speaking and p.text:
                await self.out.flush()  # any human voice while MIVA talks -> MIVA stops
                self._speaking = False
            if self.state.state == ConvState.LISTENING and p.segment_id not in self._woken_segments:
                if (m := self.wake.match(p.text)) is not None:
                    self._woken_segments.add(p.segment_id)
                    await self._on_wake(WakeTrigger(p.ts, "unknown (pending attribution)", m.query))

    async def run_utterances(self) -> None:
        async for ev in self.utterances:
            u = ev.utterance
            if is_stop(u.text) and self.state.state != ConvState.LISTENING:
                await self.stop("spoken stop")
                continue
            if self.state.state == ConvState.LISTENING and (m := self.wake.match(u.text)) is not None:
                await self._on_wake(WakeTrigger(u.ts, u.speaker.display_name, m.query))
            elif self.state.state == ConvState.ENGAGED:
                self.state.activity()
                if self._speaking:
                    await self.out.flush()  # a human spoke over MIVA: stop talking

    async def run_timer(self, every_s: float = 0.25) -> None:
        while True:
            await self.clock.sleep(every_s)
            before = self.state.state
            self.state.tick()
            if before != ConvState.LISTENING and self.state.state == ConvState.LISTENING:
                await self._close_live("engaged window expired")

    # ---- transitions ---------------------------------------------------------------------------------------
    async def _on_wake(self, trigger: WakeTrigger) -> None:
        self.wakes += 1
        self.state.wake()
        with (
            tracer.start_as_current_span("miva.wake", attributes={"query": trigger.query[:120]}),
            bind_context(wake_at=trigger.ts.isoformat()),
        ):
            ctx_task = asyncio.create_task(self.assembler.assemble(trigger))
            live_task = asyncio.create_task(self.responder.connect())
            try:
                ctx, session = await asyncio.gather(ctx_task, live_task)
            except Exception:
                log.exception("wake failed: could not start Live")
                for t in (ctx_task, live_task):
                    t.cancel()
                self.state.stop()
                return
            self.live_connects += 1
            self.session = session
            await session.send_context(ctx)
            await session.send_audio(self.buffer.since(trigger.ts - timedelta(seconds=self.pre_wake_s)))
            self._pump = asyncio.create_task(self._pump_responses(session), name="live-responses")
            log.info(
                "live engaged",
                extra={
                    "context_ms": round(ctx.assembled_ms, 1),
                    "keyframes": len(ctx.keyframes),
                    "transcript_lines": len(ctx.transcript),
                    "skipped": ctx.skipped,
                },
            )

    async def _pump_responses(self, session: ResponderSession) -> None:
        async for ev in session.events():
            if ev.kind == "audio":
                self._speaking = True
                await self.out.play(ev.pcm, self.output_rate)
            elif ev.kind == "interrupted":
                self._speaking = False
                await self.out.flush()
            elif ev.kind == "turn_complete":
                self._speaking = False
                self.state.activity()

    async def stop(self, reason: str) -> None:
        await self.out.flush()
        self.state.stop()
        await self._close_live(reason)
        if self.on_stop:
            await self.on_stop()

    async def _close_live(self, reason: str) -> None:
        session, self.session = self.session, None
        if self._pump:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._pump
            self._pump = None
        if session:
            await session.close()
            log.info("live closed", extra={"reason": reason})
        self._speaking = False

    async def aclose(self) -> None:
        await self._close_live("shutdown")
