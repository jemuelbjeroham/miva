from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field

from ..conversation.context import LiveContext
from ..conversation.responder import ResponderEvent
from ..conversation.tools import ToolCall, ToolSpec
from ..keyframes.frames import Frame
from ..transcription.base import TranscriptResult


class FakeTranscriber:
    """Each VAD segment gets the next scripted text, shaped like Gemini Live: a cumulative partial halfway
    through, then one final carrying the whole text at end_segment."""

    def __init__(self, texts: Iterable[str] = (), *, default: str = "") -> None:
        self.texts, self.default = deque(texts), default
        self.opens = 0
        self.streams: list[FakeTranscriberStream] = []

    async def open(self) -> FakeTranscriberStream:
        self.opens += 1
        s = FakeTranscriberStream(self)
        self.streams.append(s)
        return s


class FakeTranscriberStream:
    def __init__(self, owner: FakeTranscriber) -> None:
        self.owner = owner
        self.q: asyncio.Queue[TranscriptResult | None] = asyncio.Queue()
        self.bytes_sent = 0
        self.segments = 0
        self.closed = False
        self.dropped = False
        self._text = ""

    async def begin_segment(self) -> None:
        self.segments += 1
        self._text = self.owner.texts.popleft() if self.owner.texts else self.owner.default
        words = self._text.split()
        if words:
            await self.q.put(TranscriptResult(" ".join(words[: max(1, len(words) // 2)]), False))

    async def send(self, pcm: bytes) -> None:
        if self.dropped:
            raise ConnectionError("1008 The operation was aborted.")
        self.bytes_sent += len(pcm)

    async def drop(self) -> None:
        """Simulate the server closing the stream (as Gemini Live did with 1008 on 2026-11-28)."""
        self.dropped = True
        await self.q.put(None)

    async def end_segment(self) -> None:
        await self.q.put(TranscriptResult(self._text, True))

    async def results(self) -> AsyncIterator[TranscriptResult]:
        while (r := await self.q.get()) is not None:
            yield r

    async def close(self) -> None:
        self.closed = True
        await self.q.put(None)


@dataclass
class FakeResponderSession:
    reply: list[bytes]
    finish_turn: bool = True
    said: list[str] = field(default_factory=list)  # output-transcription pieces, like Gemini Live sends
    tool_calls: list[ToolCall] = field(default_factory=list)  # Live asks for these once audio arrives
    tools: list[ToolSpec] = field(default_factory=list)  # what connect() declared
    tool_results: list[tuple[ToolCall, dict]] = field(default_factory=list)
    contexts: list[LiveContext] = field(default_factory=list)
    audio_in: int = 0
    closed: bool = False
    _q: asyncio.Queue = field(default_factory=asyncio.Queue)

    async def send_context(self, ctx: LiveContext) -> None:
        self.contexts.append(ctx)

    async def send_audio(self, pcm: bytes) -> None:
        self.audio_in += len(pcm)
        if self.audio_in and self.tool_calls:  # like Live: call tools first, answer after the results
            calls, self.tool_calls = tuple(self.tool_calls), []
            await self._q.put(ResponderEvent("tool_call", calls=calls))
            return
        if self.audio_in and self.reply:  # answer once audio has arrived
            for chunk in self.reply:
                await self._q.put(ResponderEvent("audio", pcm=chunk))
            for piece in self.said:
                await self._q.put(ResponderEvent("transcript", text=piece))
            if self.finish_turn:
                await self._q.put(ResponderEvent("turn_complete"))
            self.reply = []

    async def send_tool_results(self, results: list[tuple[ToolCall, dict]]) -> None:
        self.tool_results.extend(results)
        await self.send_audio(b"")  # results in -> Live speaks its answer

    async def interrupt(self) -> None:
        await self._q.put(ResponderEvent("interrupted"))

    async def events(self) -> AsyncIterator[ResponderEvent]:
        while (ev := await self._q.get()) is not None:
            yield ev

    async def close(self) -> None:
        self.closed = True
        await self._q.put(None)


class FakeResponder:
    def __init__(
        self,
        reply: list[bytes] | None = None,
        *,
        connect_delay_s: float = 0.0,
        finish_turn: bool = True,
        said: list[str] | None = None,
        tool_calls: list[ToolCall] | None = None,
    ) -> None:
        self.reply, self.finish_turn, self.said = reply or [], finish_turn, said or []
        self.tool_calls = tool_calls or []
        self.delay = connect_delay_s
        self.sessions: list[FakeResponderSession] = []

    async def connect(self, tools=()) -> FakeResponderSession:
        if self.delay:
            await asyncio.sleep(self.delay)
        s = FakeResponderSession(
            list(self.reply), self.finish_turn, list(self.said), list(self.tool_calls), list(tools)
        )
        self.sessions.append(s)
        return s


class FakeToolbox:
    """Scripted tools: name -> result dict (or an exception to raise). Records every call."""

    def __init__(self, results: dict[str, dict] | None = None, specs: list[ToolSpec] | None = None) -> None:
        self.results = results or {}
        self._specs = (
            specs if specs is not None else [ToolSpec(n, f"fake {n}", {"type": "object"}) for n in self.results]
        )
        self.calls: list[ToolCall] = []
        self.closed = False

    async def specs(self) -> list[ToolSpec]:
        return self._specs

    async def call(self, call: ToolCall) -> dict:
        self.calls.append(call)
        return self.results.get(call.name, {"ok": False, "error": "unknown tool"})

    async def aclose(self) -> None:
        self.closed = True


class FakeScreenReader:
    def __init__(self, text: str = "ERROR CH07: side B truncated at 00:18:00") -> None:
        self.text, self.calls = text, []

    async def read(self, jpeg: bytes, *, mode: str, focus: str | None) -> str:
        self.calls.append((len(jpeg), mode, focus))
        return self.text


class FakeAudioOut:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.flushes = 0

    async def play(self, pcm: bytes, sample_rate: int) -> None:
        self.played.append(pcm)

    async def flush(self) -> None:
        self.flushes += 1


class ScriptedFrameSource:
    """Returns the scripted frames in order (None = not sharing); repeats the last item when exhausted."""

    def __init__(self, frames: list[Frame | None]) -> None:
        self.frames = list(frames)
        self.i = 0

    async def grab(self) -> Frame | None:
        f = self.frames[min(self.i, len(self.frames) - 1)] if self.frames else None
        self.i += 1
        return f


class FakeReporter:
    """Records the transcripts the voice agent hands to the backend when it leaves a call."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list = []
        self.fail = fail

    async def meeting_ended(self, transcript) -> bool:
        if self.fail:
            raise ConnectionError("backend down")
        self.sent.append(transcript)
        return True
