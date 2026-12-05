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
    prompt: str = "voice"
    texts: list[tuple[str, bool]] = field(default_factory=list)  # (text, respond)
    audio_ends: int = 0
    images: list[bytes] = field(default_factory=list)  # screen-share frames sent while engaged
    _q: asyncio.Queue = field(default_factory=asyncio.Queue)

    async def send_context(self, ctx: LiveContext) -> None:
        self.contexts.append(ctx)

    async def send_text(self, text: str, *, respond: bool = False) -> None:
        self.texts.append((text, respond))

    async def end_audio(self) -> None:
        self.audio_ends += 1

    async def send_image(self, jpg: bytes) -> None:
        self.images.append(jpg)

    async def push(self, *events: ResponderEvent) -> None:
        """Script Live: the test makes Live 'say' or 'hear' things (console session tests)."""
        for ev in events:
            await self._q.put(ev)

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

    async def connect(self, tools=(), *, prompt: str = "voice") -> FakeResponderSession:
        if self.delay:
            await asyncio.sleep(self.delay)
        s = FakeResponderSession(
            list(self.reply), self.finish_turn, list(self.said), list(self.tool_calls), list(tools), prompt=prompt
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
        r = self.results.get(call.name, {"ok": False, "error": "unknown tool"})
        return r(call.args) if callable(r) else r

    async def call_raw(self, call: ToolCall) -> dict:
        return await self.call(call)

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
        self.rosters: list = []
        self.fail = fail

    async def bridge_roster(self, roster) -> bool:
        if self.fail:
            raise ConnectionError("backend down")
        self.rosters.append(roster)
        return True

    async def meeting_ended(self, transcript) -> bool:
        if self.fail:
            raise ConnectionError("backend down")
        self.sent.append(transcript)
        return True


class FakeConsoleBackend:
    """The context engine for the console session (POST /context/pack): returns `pack`, records the requests."""

    def __init__(self, pack=None) -> None:
        self.pack, self.asked = pack, []

    async def context_pack(self, req):
        self.asked.append(req)
        return self.pack

    async def decide_approval(self, token, approved):
        from miva_contracts import ActionResult

        self.decisions = getattr(self, "decisions", []) + [(token, approved)]
        return getattr(self, "approval_result", None) or ActionResult(ok=approved, tool="restart_pod")

    async def aclose(self) -> None:
        pass


class FakeConsoleTransport:
    """The browser side of WS /voice: feed it frames, read what the session sent back."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent_bytes: list[bytes] = []
        self.sent: list[dict] = []

    async def receive(self):
        return await self.inbox.get()

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def send_text(self, data: str) -> None:
        import json

        self.sent.append(json.loads(data))

    def frames(self, kind: str) -> list[dict]:
        return [f for f in self.sent if f.get("type") == kind]


class ScriptedChatModel:
    """The console chat model, scripted: each reply() plays the next script, a list of steps:
    {"tool": name, "args": {...}} calls the tool through the session's run_tool; {"text": "..."} is the reply.
    Records the system prompt, the history and every tool result it got."""

    def __init__(self, scripts: list[list[dict]] | None = None, *, fail: bool = False) -> None:
        self.scripts = list(scripts or [])
        self.fail = fail
        self.calls: list[dict] = []

    async def reply(self, system, history, tools, run_tool, on_text=None):
        from miva_voice.console.chat_model import ChatReply
        from miva_voice.conversation.tools import ToolCall

        call = {"system": system, "history": list(history), "tools": [t.name for t in tools], "results": []}
        self.calls.append(call)
        if self.fail:
            raise TimeoutError("model down")
        out = ChatReply("")
        for i, step in enumerate(self.scripts.pop(0) if self.scripts else [{"text": "ok"}]):
            if "tool" in step:
                res = await run_tool(ToolCall(f"c{i}", step["tool"], dict(step.get("args", {}))))
                out.tools.append((step["tool"], res))
                call["results"].append(res)
            else:
                out.text = step["text"]
                if on_text is not None:  # streamed word by word, as a model would
                    words = step["text"].split(" ")
                    for n in range(1, len(words) + 1):
                        await on_text(" ".join(words[:n]))
        out.steps = 1
        return out


class FakeConversations:
    """The backend's /conversations, in memory (create, detail, context with a summary, append, close)."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.infos: dict = {}
        self.turns: dict[str, list] = {}
        self.summaries: dict[str, str] = {}
        self.closed: list[str] = []

    def _check(self) -> None:
        if self.down:
            raise ConnectionError("backend down")

    async def create(self, console, seat):
        import uuid
        from datetime import UTC, datetime

        from miva_contracts.conversations import ConversationInfo

        self._check()
        now = datetime.now(UTC)
        info = ConversationInfo(
            conversation_id=f"CONV-{uuid.uuid4().hex[:12]}",
            console=console,
            seat=seat,
            title="New conversation",
            created_at=now,
            updated_at=now,
        )
        self.infos[info.conversation_id], self.turns[info.conversation_id] = info, []
        return info

    def _info(self, cid):
        from miva_voice.console.conversations import ConversationMissing

        self._check()
        if cid not in self.infos:
            raise ConversationMissing(cid)
        return self.infos[cid]

    async def detail(self, cid):
        from miva_contracts.conversations import ConversationDetail

        return ConversationDetail(info=self._info(cid), turns=list(self.turns[cid]))

    async def context(self, cid):
        from miva_contracts.conversations import ConversationContext

        info = self._info(cid)
        return ConversationContext(
            info=info, summary=self.summaries.get(cid), turns=self.turns[cid][info.compacted_through :]
        )

    async def append(self, cid, turns):
        info = self._info(cid)
        self.turns[cid] += list(turns)
        info = info.model_copy(update={"turns": len(self.turns[cid]), "status": "open"})
        self.infos[cid] = info
        return info

    async def close(self, cid):
        info = self._info(cid)
        self.closed.append(cid)
        info = info.model_copy(
            update={"status": "closed", "description": "Chat with MIVA", "compacted_through": info.turns}
        )
        self.infos[cid] = info
        return info

    async def aclose(self) -> None:
        pass
