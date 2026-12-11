"""The voice on a phone call ("brain"): which model listens and speaks for MIVA's caller agent.

phone_audio.voice picks it (ONE word: "gemini" or "openai"); phone_audio.voice_fallback is tried when the chosen one
cannot start the call (connect fails, quota). Both give the caller agent the same events (`BrainEvent`), so the
opening, silence check, owner Take / Busy, tools, transcript and wrap-up are the same code for both.

- GeminiBrain (gemini_model): Gemini's own VAD is OFF; MIVA's turn-taking drives the turns. The caller's audio also
  goes to miva-turn (Silero VAD + Smart Turn v3): speech_start -> activity_start, turn_end -> activity_end (Gemini
  answers then). Its events reach the agent too (caller_speech_start / caller_speech_end / caller_turn_end), for
  barge-in and the impatience rule. miva-turn unreachable: Gemini's own VAD, phone-tuned (`manual` False).
- OpenAIBrain (openai_model): OpenAI Realtime with its own semantic VAD and turn detection; MIVA's turn-taking
  components are bypassed. Audio is resampled 16 kHz -> openai_rate on the way in; its output is already 24 kHz.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
from miva_config import Settings

from ..conversation.responder import ResponderSession
from ..conversation.tools import ToolCall, ToolSpec
from ..prompts import load_prompt
from .turn_link import TurnLink

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BrainEvent:
    # audio | interrupted | transcript | input_transcript | turn_complete | tool_call
    # caller_speech_start | caller_speech_end (ms = segment) | caller_turn_end      (gemini + miva-turn only)
    kind: str
    pcm: bytes = b""
    text: str = ""
    calls: tuple[ToolCall, ...] = field(default_factory=tuple)
    ms: int = 0


class CallBrain(Protocol):
    name: str
    manual: bool  # MIVA's own turn-taking (miva-turn) drives this call's turns

    async def audio(self, pcm: bytes) -> None: ...  # the caller, 16 kHz mono s16le
    async def say(self, note: str) -> None: ...  # MIVA must speak now (a [MIVA system] note)
    def events(self) -> AsyncIterator[BrainEvent]: ...
    async def tool_results(self, results: list[tuple[ToolCall, dict]]) -> None: ...
    async def close(self) -> None: ...


# --------------------------------------------------------------------------------------------------- gemini


class GeminiBrain:
    name = "gemini"

    def __init__(self, live: ResponderSession, turn: TurnLink | None) -> None:
        self.live, self.turn = live, turn
        self.manual = turn is not None
        self.activity_open = False

    async def audio(self, pcm: bytes) -> None:
        await self.live.send_audio(pcm)
        if self.turn is not None:
            await self.turn.send(pcm)

    async def say(self, note: str) -> None:
        if self.activity_open:  # close the caller's open turn first, so Gemini takes this one now
            await self._activity(False)
        await self.live.send_text(note, respond=True)

    async def _activity(self, start: bool) -> None:
        self.activity_open = start
        await (self.live.activity_start() if start else self.live.activity_end())  # type: ignore[attr-defined]

    async def events(self) -> AsyncIterator[BrainEvent]:
        q: asyncio.Queue[BrainEvent | None] = asyncio.Queue()

        async def model() -> None:
            async for ev in self.live.events():
                q.put_nowait(BrainEvent(ev.kind, pcm=ev.pcm, text=ev.text, calls=ev.calls))

        async def turns() -> None:
            assert self.turn is not None
            async for t in self.turn.events():
                if t.type == "speech_start":
                    if not self.activity_open:
                        await self._activity(True)
                    q.put_nowait(BrainEvent("caller_speech_start", ms=t.at_ms))
                elif t.type == "speech_end":
                    q.put_nowait(BrainEvent("caller_speech_end", ms=t.segment_ms or 0))
                elif t.type == "turn_end":
                    if self.activity_open:
                        await self._activity(False)
                    q.put_nowait(BrainEvent("caller_turn_end", ms=t.at_ms))

        tasks = [asyncio.create_task(model())] + ([asyncio.create_task(turns())] if self.turn is not None else [])
        for t in tasks:
            t.add_done_callback(lambda _t: q.put_nowait(None))
        try:
            while (ev := await q.get()) is not None:
                yield ev
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        await self.live.send_tool_results(results)

    async def close(self) -> None:
        if self.turn is not None:
            await self.turn.close()
        await self.live.close()


# --------------------------------------------------------------------------------------------------- openai


def resample(pcm: bytes, src: int, dst: int) -> bytes:
    if src == dst or not pcm:
        return pcm
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = int(round(len(a) * dst / src))
    return np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a).astype("<i2").tobytes()


def openai_session(cfg: Settings, tools: Sequence[ToolSpec], instructions: str) -> dict:
    pa = cfg.phone_audio
    fmt = {"type": "audio/pcm", "rate": pa.openai_rate}
    return {
        "type": "realtime",
        "model": pa.openai_model,
        "output_modalities": ["audio"],
        "instructions": instructions,
        "audio": {
            "input": {
                "format": fmt,
                "turn_detection": {
                    "type": "semantic_vad",
                    "eagerness": pa.openai_eagerness,
                    "create_response": True,
                    "interrupt_response": True,
                },  # fmt: skip
                "transcription": {"model": pa.openai_transcribe_model},
                "noise_reduction": {"type": pa.openai_noise_reduction},
            },
            "output": {"format": fmt, "voice": pa.openai_voice},
        },
        "tools": [
            {"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters}
            for t in tools
        ],  # fmt: skip
        "tool_choice": "auto",
    }


class OpenAIBrain:
    name = "openai"
    manual = False

    def __init__(self, conn: Any, manager: Any, in_rate: int, rate: int) -> None:
        self.conn, self.manager, self.in_rate, self.rate = conn, manager, in_rate, rate

    async def audio(self, pcm: bytes) -> None:
        data = base64.b64encode(resample(pcm, self.in_rate, self.rate)).decode()
        await self.conn.send({"type": "input_audio_buffer.append", "audio": data})

    async def say(self, note: str) -> None:
        item = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": note}]}
        await self.conn.send({"type": "conversation.item.create", "item": item})
        await self.conn.send({"type": "response.create"})

    async def events(self) -> AsyncIterator[BrainEvent]:
        async for ev in self.conn:
            t, d = getattr(ev, "type", ""), ev
            if t == "response.output_audio.delta":
                yield BrainEvent("audio", pcm=resample(base64.b64decode(d.delta), self.rate, 24_000))
            elif t == "input_audio_buffer.speech_started":
                yield BrainEvent("interrupted")  # its own VAD heard the caller: MIVA stops playing
            elif t == "response.output_audio_transcript.delta":
                yield BrainEvent("transcript", text=d.delta)
            elif t == "conversation.item.input_audio_transcription.delta":
                yield BrainEvent("input_transcript", text=d.delta)
            elif t == "response.done":
                calls = tuple(
                    ToolCall(o.call_id, o.name, json.loads(o.arguments or "{}"))
                    for o in (getattr(d.response, "output", None) or [])
                    if getattr(o, "type", "") == "function_call"
                )
                if calls:
                    yield BrainEvent("tool_call", calls=calls)
                yield BrainEvent("turn_complete")
            elif t == "error":
                log.warning("openai realtime error", extra={"error": str(getattr(d, "error", ""))[:200]})

    async def tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        for call, res in results:
            item = {"type": "function_call_output", "call_id": call.id, "output": json.dumps(res, ensure_ascii=False)}
            await self.conn.send({"type": "conversation.item.create", "item": item})
        await self.conn.send({"type": "response.create"})

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self.manager.__aexit__(None, None, None)


# --------------------------------------------------------------------------------------------------- switching


class SwitchableBrain:
    """The call's voice, which code can swap mid-call (a call cue: another prompt takes over). Everything else in the
    caller agent talks to this one; events() carries on with the new voice when the old one is swapped out."""

    def __init__(self, brain: CallBrain) -> None:
        self.cur = brain
        self._swapped = asyncio.Event()

    @property
    def name(self) -> str:
        return self.cur.name

    @property
    def manual(self) -> bool:
        return self.cur.manual

    async def audio(self, pcm: bytes) -> None:
        await self.cur.audio(pcm)

    async def say(self, note: str) -> None:
        await self.cur.say(note)

    async def tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        await self.cur.tool_results(results)

    async def switch(self, new: CallBrain) -> None:
        old, self.cur = self.cur, new
        self._swapped.set()  # events() moves on now, whether or not the old voice's stream ends on close
        with contextlib.suppress(Exception):
            await old.close()

    async def events(self) -> AsyncIterator[BrainEvent]:
        while True:
            b, self._swapped = self.cur, asyncio.Event()
            it = b.events().__aiter__()
            pending: set[asyncio.Future] = set()
            try:
                while True:
                    nxt = asyncio.ensure_future(it.__anext__())
                    swap = asyncio.ensure_future(self._swapped.wait())
                    pending = {nxt, swap}
                    done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    swap.cancel()
                    if nxt not in done:  # swapped: what the old voice still says is dropped
                        break
                    pending = set()
                    try:
                        ev = nxt.result()
                    except StopAsyncIteration:
                        break
                    except Exception:
                        if b is self.cur:
                            raise
                        break
                    if b is not self.cur:
                        break
                    yield ev
            finally:
                for f in pending:  # never leave a read of the old voice behind (cancelled call, swap)
                    f.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                with contextlib.suppress(Exception):
                    await it.aclose()  # type: ignore[attr-defined]
            if b is self.cur:  # it ended by itself, not by a swap
                return

    async def close(self) -> None:
        await self.cur.close()


# --------------------------------------------------------------------------------------------------- choosing


Connector = Callable[..., Any]  # (tools, instructions, prompt=None) -> awaitable CallBrain


class BrainFactory:
    """The voice for a call: `voice`, else (at the start of the call only) `voice_fallback`."""

    def __init__(self, cfg: Settings, connectors: dict[str, Connector]) -> None:
        self.cfg, self.connectors = cfg, connectors

    def order(self) -> list[str]:
        pa = self.cfg.phone_audio
        return [pa.voice] + ([pa.voice_fallback] if pa.voice_fallback not in ("none", pa.voice) else [])

    async def connect(self, tools: Sequence[ToolSpec], instructions: str, prompt: str | None = None) -> CallBrain:
        """`prompt`: the voice prompt (prompts/<prompt>.md); None = phone_audio.prompt (MIVA's)."""
        errors = []
        for name in self.order():
            try:
                brain = await self.connectors[name](tools, instructions, prompt=prompt)
                if errors:
                    log.warning("call voice fell back", extra={"used": name, "failed": errors})
                return brain
            except Exception as e:  # noqa: BLE001 - try the fallback; all failing is raised below
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:150]}")
                log.warning("call voice could not start", extra={"voice": name, "error": errors[-1]})
        raise RuntimeError("no call voice could start: " + "; ".join(errors))


def gemini_connector(cfg: Settings, responder: Any, open_turn: Callable[[], Any] | None) -> Connector:
    pa = cfg.phone_audio

    async def connect(tools: Sequence[ToolSpec], instructions: str, prompt: str | None = None) -> GeminiBrain:
        turn = None
        if open_turn is not None:
            try:
                turn = await open_turn()
            except Exception as e:  # noqa: BLE001 - without miva-turn: Gemini's own (phone-tuned) VAD
                log.warning("miva-turn unreachable: Gemini's own VAD for this call", extra={"error": type(e).__name__})
        try:
            live = await responder.connect(tools, prompt=prompt or pa.prompt, instructions=instructions, vad=pa,
                                           model=pa.gemini_model, manual_activity=turn is not None)  # fmt: skip
        except Exception:
            if turn is not None:
                await turn.close()
            raise
        return GeminiBrain(live, turn)

    return connect


def openai_connector(cfg: Settings, client_factory: Callable[[], Any] | None = None) -> Connector:
    pa = cfg.phone_audio

    async def connect(tools: Sequence[ToolSpec], instructions: str, prompt: str | None = None) -> OpenAIBrain:
        if client_factory is None:
            from openai import AsyncOpenAI

            if cfg.openai_api_key is None:
                raise RuntimeError("OPENAI_API_KEY is not set")
            client = AsyncOpenAI(api_key=cfg.openai_api_key.get_secret_value())
        else:
            client = client_factory()
        manager = client.realtime.connect(model=pa.openai_model)
        conn = await manager.__aenter__()
        system = load_prompt(prompt or pa.prompt) + (f"\n\n{instructions}" if instructions else "")
        await conn.send({"type": "session.update", "session": openai_session(cfg, tools, system)})
        return OpenAIBrain(conn, manager, pa.in_rate, pa.openai_rate)

    return connect
