"""Phone calls on the SRE console: what miva-wss reported (`PhoneCallFrame`s: each call's view and its live
transcript), kept in Redis and fanned out to the console sockets. One writer: miva-wss (via POST /phone/calls/frames).

Redis (prefix `<key_prefix>:phone`):
  calls            hash  session_id -> PhoneCallView (JSON)
  calls:order      list  session ids, newest first (the last `keep`)
  calls:lines:<id> hash  turn -> PhoneTranscriptLine (JSON), expires with the call (`ttl_s`)
  calls:new        pub/sub channel of PhoneCallFrame
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator
from typing import Protocol

from miva_contracts.console import PhoneCallFeed, PhoneCallFrame, PhoneCallView, PhoneTranscriptLine


class PhoneCallStore(Protocol):
    async def put(self, frames: list[PhoneCallFrame]) -> None: ...
    async def feed(self, limit: int = 10) -> PhoneCallFeed: ...
    async def get(self, session_id: str) -> PhoneCallView | None: ...
    def follow(self) -> AsyncIterator[PhoneCallFrame]: ...


class MemoryPhoneCallStore:
    def __init__(self, keep: int = 50) -> None:
        self.keep = keep
        self.calls: OrderedDict[str, PhoneCallView] = OrderedDict()
        self.lines: dict[str, dict[int, PhoneTranscriptLine]] = {}
        self._subs: set[asyncio.Queue[PhoneCallFrame]] = set()

    async def put(self, frames: list[PhoneCallFrame]) -> None:
        for f in frames:
            if f.call is not None:
                if f.call.session_id not in self.calls:
                    self.calls[f.call.session_id] = f.call
                    self.calls.move_to_end(f.call.session_id, last=False)
                self.calls[f.call.session_id] = f.call
                while len(self.calls) > self.keep:
                    old, _ = self.calls.popitem()
                    self.lines.pop(old, None)
            if f.line is not None:
                self.lines.setdefault(f.line.session_id, {})[f.line.turn] = f.line
            for q in list(self._subs):
                q.put_nowait(f)

    async def feed(self, limit: int = 10) -> PhoneCallFeed:
        calls = list(self.calls.values())[:limit]
        lines = [x for c in calls for x in sorted(self.lines.get(c.session_id, {}).values(), key=lambda x: x.turn)]
        return PhoneCallFeed(calls=calls, lines=lines)

    async def get(self, session_id: str) -> PhoneCallView | None:
        return self.calls.get(session_id)

    async def follow(self) -> AsyncIterator[PhoneCallFrame]:
        q: asyncio.Queue[PhoneCallFrame] = asyncio.Queue()
        self._subs.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)


class RedisPhoneCallStore:
    def __init__(self, client, *, prefix: str = "miva", keep: int = 50, ttl_s: int = 7 * 86400) -> None:
        self.r, self.keep, self.ttl = client, keep, ttl_s
        p = f"{prefix}:phone"
        self.calls, self.order, self.lines, self.channel = (
            f"{p}:calls",
            f"{p}:calls:order",
            f"{p}:calls:lines",
            f"{p}:calls:new",
        )

    async def put(self, frames: list[PhoneCallFrame]) -> None:
        pipe = self.r.pipeline()
        for f in frames:
            if f.call is not None:
                sid = f.call.session_id
                pipe.hset(self.calls, sid, f.call.model_dump_json())
                pipe.lrem(self.order, 0, sid)
                pipe.lpush(self.order, sid)
            if f.line is not None:
                k = f"{self.lines}:{f.line.session_id}"
                pipe.hset(k, str(f.line.turn), f.line.model_dump_json())
                pipe.expire(k, self.ttl)
            pipe.publish(self.channel, f.model_dump_json())
        await pipe.execute()
        await self._trim()

    async def _trim(self) -> None:
        old = await self.r.lrange(self.order, self.keep, -1)
        if old:
            pipe = self.r.pipeline()
            pipe.ltrim(self.order, 0, self.keep - 1)
            pipe.hdel(self.calls, *old)
            for sid in old:
                pipe.delete(f"{self.lines}:{sid}")
            await pipe.execute()

    async def feed(self, limit: int = 10) -> PhoneCallFeed:
        ids = await self.r.lrange(self.order, 0, limit - 1)
        raw = await self.r.hmget(self.calls, ids) if ids else []
        calls = [PhoneCallView.model_validate_json(x) for x in raw if x]
        lines: list[PhoneTranscriptLine] = []
        for c in calls:
            got = await self.r.hgetall(f"{self.lines}:{c.session_id}")
            lines += sorted((PhoneTranscriptLine.model_validate_json(v) for v in got.values()), key=lambda x: x.turn)
        return PhoneCallFeed(calls=calls, lines=lines)

    async def get(self, session_id: str) -> PhoneCallView | None:
        raw = await self.r.hget(self.calls, session_id)
        return PhoneCallView.model_validate_json(raw) if raw else None

    async def follow(self) -> AsyncIterator[PhoneCallFrame]:
        pubsub = self.r.pubsub()
        await pubsub.subscribe(self.channel)
        try:
            async for msg in pubsub.listen():
                if msg.get("type") == "message":
                    yield PhoneCallFrame.model_validate_json(msg["data"])
        finally:
            await pubsub.unsubscribe(self.channel)
            await pubsub.aclose()
