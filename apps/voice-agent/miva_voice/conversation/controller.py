"""Conversation controller: the only component allowed to open Gemini Live.

LISTENING: watch FINAL transcripts for the wake word (at the start of any sentence in them; long speech is split
           into segments of at most ~6-15 s by the VAD, so a final comes soon). Zero Live calls.
           Partials are never trusted to wake:
           the streaming transcriber (biased by its "MIVA" vocabulary) hallucinates "MIVA" at the start of
           interims and drops it from the final (seen live 2026-11-28). The final costs ~1 s but never lies.
On wake  : in PARALLEL -> (a) assemble context, (b) connect Live. Then send context (+ latest keyframes),
           then the buffered audio from just before the wake word, then live meeting audio.
Incident  : on an incident's bridge, each change to its live brief while ENGAGED (a step done, approval waiting,
            mitigated) goes to Live as a short context line (code-built, never forces a reply; held while MIVA
            speaks), so she never answers from what was true at wake.
Screen    : each keyframe saved WHILE engaged (a share started or changed after the wake word) is sent to Live
            too, redacted like the wake-time ones, so MIVA sees the screen as it is now, not as it was at wake.
ENGAGED  : stream audio; play responses; any human speech while MIVA talks -> flush playback.
Playback : Live sends speech faster than it plays. Its audio goes to a playback queue (its own task), so Live's
           events (tool calls, interrupted, turn complete) are read the moment they arrive: reading them at playback
           speed made every answer queue behind the last, minutes late by the end of a call, and an interruption
           only arrived after the old answer had been played in full (heard as MIVA repeating herself, 2026-12-29).
           A cut-off (interrupted, or a person speaking over her) drops what is queued and the rest of that turn.
           What MIVA says (Live's output transcription) is handed to `on_reply` once per turn, so the meeting
           transcript holds both sides. MIVA's own lines never wake, stop or interrupt it.
Tools    : Live may call tools (served by the MCP server via `Toolbox`). Calls run in the background so audio
           keeps flowing; the engaged window is held open while a tool runs; results go back to Live.
Timeout  : close Live, back to LISTENING. "stop"/"wait" -> flush + close immediately.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Protocol

from miva_contracts import KeyframeRef
from miva_observability import bind_context, get_tracer

from ..audio.ring_buffer import RollingAudioBuffer
from ..core.bus import Subscription
from ..core.clock import Clock
from ..core.events import AudioChunk, KeyframeSaved, PartialTranscript, UtteranceEvent
from .context import ContextAssembler, WakeTrigger
from .responder import Responder, ResponderSession
from .state import ConversationStateMachine, ConvState
from .tools import NoTools, Toolbox, ToolCall
from .wake import WakeWordDetector, is_stop, person_asked_for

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
        on_reply: Callable[[str, datetime, datetime, bool], None] | None = None,
        toolbox: Toolbox | None = None,
        keyframes: Subscription[KeyframeSaved] | None = None,
        load_keyframe: Callable[[KeyframeRef], Awaitable[bytes]] | None = None,
        incident_updates: AsyncIterator[str] | None = None,
    ) -> None:
        self.partials, self.utterances, self.audio, self.buffer = partials, utterances, audio, buffer
        self.wake, self.state, self.assembler, self.responder = wake, state, assembler, responder
        self.out, self.clock, self.output_rate, self.pre_wake_s = audio_out, clock, output_rate, pre_wake_s
        self.post_wake_s = 0.3  # audio kept after the wake utterance ends (the transcriber's end is approximate)
        self.on_stop, self.on_reply = on_stop, on_reply
        self.toolbox: Toolbox = toolbox or NoTools()
        self.keyframes, self.load_keyframe = keyframes, load_keyframe
        self.incident_updates = incident_updates
        self.frames_sent = 0
        self.updates_sent = 0
        self._tool_tasks: set[asyncio.Task] = set()
        self.tool_calls: list[tuple[ToolCall, dict]] = []  # this session's calls and results (status/debug)
        self._reply: list[str] = []  # output transcription of the current MIVA turn
        self._reply_start: datetime | None = None
        self.session: ResponderSession | None = None
        self._speaking = False  # a turn is being spoken or still queued for playback
        self._turn_open = False  # Live is still sending the current turn
        self._muted = False  # the current turn was cut off: drop the rest of its audio
        self._playq: asyncio.Queue[bytes] = asyncio.Queue()
        self._player: asyncio.Task | None = None
        self._pump: asyncio.Task | None = None
        self._said: list[str] = []  # what people said since the wake (final transcripts + Live's input transcript)
        self._live_heard: list[str] = []  # Live's input transcription of the current turn
        self._old_segments: set[str] = set()  # speech already under way when MIVA started her reply
        self.wakes = 0
        self.live_connects = 0
        self._woke_at: datetime | None = None  # when the wake word was detected (latency log)
        self._wake_speech_ts: datetime | None = None  # when the wake utterance ended (or started)
        self._first_reply_logged = True

    # ---- workers (run in parallel by the session supervisor) -------------------------------------------
    async def run_audio(self) -> None:
        async for chunk in self.audio:
            self.buffer.append(chunk)
            if self.session is not None:
                await self.session.send_audio(chunk.pcm)

    async def run_keyframes(self) -> None:
        """New screen-share keyframes go to the open Live session; while LISTENING they wait in the store for the
        next wake (the context assembler attaches the latest ones)."""
        if self.keyframes is None or self.load_keyframe is None:
            return
        async for ev in self.keyframes:
            session = self.session
            if session is None:
                continue
            try:
                jpg = await self.load_keyframe(ev.ref)
                await session.send_image(jpg)
            except Exception:  # noqa: BLE001 - one lost frame must not end the conversation
                log.warning("keyframe not sent to Live", exc_info=True)
                continue
            self.frames_sent += 1
            log.info("keyframe sent to Live", extra={"keyframe_id": ev.ref.id, "sent": self.frames_sent})

    async def run_incident_updates(self, hold_s: float = 15.0) -> None:
        """Changes to the incident while MIVA is engaged go to the open Live session as context (no reply forced).
        While LISTENING they are dropped: the next wake reads the whole brief, fresh."""
        if self.incident_updates is None:
            return
        async for text in self.incident_updates:
            waited = 0.0
            while self._speaking and waited < hold_s:  # a context turn while she talks could cut her off
                await self.clock.sleep(0.2)
                waited += 0.2
            session = self.session
            if session is None:
                continue
            try:
                await session.send_text(f"Update on this incident just now (MIVA's systems, data): {text}")
            except Exception:  # noqa: BLE001 - a lost update must not end the conversation
                log.warning("incident update not sent to Live", exc_info=True)
                continue
            self.updates_sent += 1
            log.info("incident update sent to Live", extra={"update": text[:200], "sent": self.updates_sent})

    async def run_partials(self) -> None:
        async for p in self.partials:
            if self._reply_start is None:
                self._old_segments.add(p.segment_id)
                if len(self._old_segments) > 256:
                    self._old_segments.clear()
            elif self._speaking and p.text and p.segment_id not in self._old_segments:
                # a person started speaking while MIVA talks -> MIVA stops. Late interims of speech that began
                # before her reply (the transcriber lags seconds) must not cut her off.
                await self._cut_off()

    async def run_utterances(self) -> None:
        async for ev in self.utterances:
            u = ev.utterance
            if u.source == "miva":  # MIVA's own reply: never a wake word, stop or barge-in
                continue
            if is_stop(u.text) and self.state.state != ConvState.LISTENING:
                await self.stop("spoken stop")
                continue
            if self.state.state == ConvState.LISTENING and (m := self.wake.match(u.text)) is not None:
                ts = u.ts
                if m.offset > 0 and u.end_ts is not None:  # "MIVA" opened a later sentence: start Live's audio there
                    ts = u.ts + (u.end_ts - u.ts) * m.offset
                await self._on_wake(WakeTrigger(ts, u.speaker.display_name, m.query, u.end_ts))
            elif self.state.state == ConvState.ENGAGED:
                self.state.activity()
                self._said.append(u.text)
                if self._speaking and self._reply_start is not None and u.ts >= self._reply_start:
                    await self._cut_off()  # a human spoke over MIVA: stop talking

    async def run_timer(self, every_s: float = 0.25) -> None:
        while True:
            await self.clock.sleep(every_s)
            before = self.state.state
            if not self._playq.empty():
                self.state.activity()  # never close Live while her answer is still being played
            self.state.tick()
            if before != ConvState.LISTENING and self.state.state == ConvState.LISTENING:
                await self._close_live("engaged window expired")

    # ---- transitions ---------------------------------------------------------------------------------------
    async def _on_wake(self, trigger: WakeTrigger) -> None:
        self.wakes += 1
        self.state.wake()
        self._woke_at, self._first_reply_logged = self.clock.now(), False
        self._wake_speech_ts = trigger.end_ts or trigger.ts
        self._said, self._live_heard = [trigger.query], []
        with (
            tracer.start_as_current_span("miva.wake", attributes={"query": trigger.query[:120]}),
            bind_context(wake_at=trigger.ts.isoformat()),
        ):
            ctx_task = asyncio.create_task(self.assembler.assemble(trigger))
            live_task = asyncio.create_task(self._connect_live())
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
            self._player = asyncio.create_task(self._play_loop(), name="live-playback")
            await session.send_context(ctx)
            # Only the wake utterance itself: the final transcript can land seconds after it ended, and speech
            # after it in the same blob made Live answer, cut itself off and answer again. Later speech is in the
            # transcript context, and live audio flows from now on.
            until = trigger.end_ts + timedelta(seconds=self.post_wake_s) if trigger.end_ts else None
            await session.send_audio(self.buffer.since(trigger.ts - timedelta(seconds=self.pre_wake_s), until))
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

    async def _connect_live(self) -> ResponderSession:
        return await self.responder.connect(await self.toolbox.specs())

    async def _pump_responses(self, session: ResponderSession) -> None:
        async for ev in session.events():
            if ev.kind == "tool_call":
                task = asyncio.create_task(self._run_tools(session, ev.calls), name="live-tools")
                self._tool_tasks.add(task)
                task.add_done_callback(self._tool_tasks.discard)
                continue
            if ev.kind == "input_transcript":
                self._live_heard.append(ev.text)
                continue
            if ev.kind in ("audio", "transcript") and self._reply_start is None:
                self._reply_start = self.clock.now()
                if self._live_heard:
                    self._said.append("".join(self._live_heard))
                    self._live_heard = []
            if ev.kind == "audio" and not self._first_reply_logged and self._woke_at is not None:
                self._first_reply_logged = True
                now = self.clock.now()
                log.info(
                    "first reply audio",
                    extra={
                        "since_wake_ms": round((now - self._woke_at).total_seconds() * 1000),
                        "since_speech_ms": round((now - self._wake_speech_ts).total_seconds() * 1000)
                        if self._wake_speech_ts
                        else None,
                    },
                )
            if ev.kind == "audio":
                self._turn_open = True
                if not self._muted:
                    self._speaking = True
                    self._playq.put_nowait(ev.pcm)
            elif ev.kind == "transcript":
                self._reply.append(ev.text)
            elif ev.kind == "interrupted":
                await self._cut_off()
                self._turn_open = self._muted = False
                self._record_reply(interrupted=True)
            elif ev.kind == "turn_complete":
                self._turn_open = self._muted = False
                self.state.activity()
                self._record_reply(interrupted=False)
                self._maybe_done_speaking()

    async def _play_loop(self) -> None:
        """Plays queued speech at its own pace (the audio sink blocks at real time)."""
        while True:
            pcm = await self._playq.get()
            try:
                await self.out.play(pcm, self.output_rate)
            except Exception:  # noqa: BLE001 - a cut-off may kill the player mid-write; the next turn restarts it
                log.debug("playback write failed", exc_info=True)
            self._maybe_done_speaking()

    def _maybe_done_speaking(self) -> None:
        if self._speaking and self._playq.empty() and not self._turn_open:
            self._speaking = False
            self.state.activity()  # the engaged window counts from when she stopped talking, not when Live sent it

    async def _cut_off(self) -> None:
        """Stop talking now: drop the queued speech and the rest of this turn (a new turn plays again)."""
        while not self._playq.empty():
            self._playq.get_nowait()
        self._muted = self._turn_open
        self._speaking = False
        await self.out.flush()

    async def _call_tool(self, call: ToolCall) -> dict:
        said = [*self._said, "".join(self._live_heard)]
        if not person_asked_for(call.name, said):
            log.warning("tool refused: nobody asked for it", extra={"tool": call.name})
            return {
                "ok": False,
                "status": "refused",
                "error": f"{call.name} was not run: nobody in the meeting asked for it in their own words. "
                "Do not say it happened; ask what they want instead.",
            }
        return await self.toolbox.call(call)

    async def _run_tools(self, session: ResponderSession, calls: tuple[ToolCall, ...]) -> None:
        self.state.activity()  # a tool may take seconds: don't let the engaged window close under it
        results = list(zip(calls, await asyncio.gather(*(self._call_tool(c) for c in calls)), strict=True))
        for call, res in results:
            log.info("tool call", extra={"tool": call.name, "ok": res.get("ok"), "status": res.get("status")})
        self.tool_calls.extend(results)
        self.state.activity()
        if self.session is session:  # Live may have closed while the tool ran (e.g. meet_end)
            try:
                await session.send_tool_results(results)
            except Exception:
                log.warning("could not return tool results to Live", exc_info=True)

    def _record_reply(self, *, interrupted: bool) -> None:
        """Output transcription arrives as incremental pieces; one transcript line per MIVA turn."""
        text = " ".join("".join(self._reply).split())
        start, self._reply, self._reply_start = self._reply_start, [], None
        if text and start is not None and self.on_reply is not None:
            self.on_reply(text, start, self.clock.now(), interrupted)

    async def stop(self, reason: str) -> None:
        await self._cut_off()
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
        if self._player:
            self._player.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._player
            self._player = None
        while not self._playq.empty():
            self._playq.get_nowait()
        self._turn_open = self._muted = False
        self._record_reply(interrupted=True)  # closed mid-turn: keep what MIVA said so far
        if session:
            await session.close()
            log.info("live closed", extra={"reason": reason})
        self._speaking = False

    async def aclose(self) -> None:
        await self._close_live("shutdown")
        for t in list(self._tool_tasks):
            t.cancel()
        await self.toolbox.aclose()
