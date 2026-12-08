"""Where the phone events listener puts what it heard, and where the backend reads it from.

Redis (shared by the listener container and every backend instance):

    miva:phone:seen:<event id>   the lanes the event arrived on ("direct" | "kafka" | "direct,kafka"); SET NX is the
                                 de-duplication, so two listener replicas never record one event twice. TTL: Kafka's
                                 retention, so a replayed topic is still recognised.
    miva:phone:events            the newest events (PhoneEventItem JSON, newest first, capped)
    miva:phone:events:new        pub/sub: each PhoneEventFrame, for WS /phone/events/stream
    miva:phone:stats             the listener's latest PhoneListenerStats
    miva:phone:direct:last_id    the live stream's Last-Event-ID, so a restarted listener resumes there

`MemoryPhoneEventStore` is the same contract in one process (tests, offline dev).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from typing import Protocol

from miva_contracts.console import PhoneEventFrame, PhoneEventItem, PhoneLane, PhoneListenerStats
from miva_observability import get_logger

log = get_logger(__name__)


class PhoneEventStore(Protocol):
    async def first_seen(self, event_id: str, lane: PhoneLane, ttl_s: int) -> bool: ...
    async def add_lane(self, event_id: str, lane: PhoneLane) -> bool: ...  # True: a lane it had not come on
    async def append(self, item: PhoneEventItem) -> None: ...
    async def recent(self, limit: int) -> list[PhoneEventItem]: ...  # newest first, lanes filled in
    async def put_stats(self, stats: PhoneListenerStats) -> None: ...
    async def stats(self) -> PhoneListenerStats | None: ...
    async def publish(self, frame: PhoneEventFrame) -> None: ...
    def follow(self) -> AsyncIterator[PhoneEventFrame]: ...
    async def get_last_direct_id(self) -> str | None: ...
    async def set_last_direct_id(self, event_id: str) -> None: ...


def _lanes(raw: str | None) -> list[PhoneLane]:
    return [x for x in (raw or "").split(",") if x in ("direct", "kafka")]  # type: ignore[misc]


class MemoryPhoneEventStore:
    def __init__(self, keep: int = 500, seen_max: int = 100_000) -> None:
        self._items: deque[PhoneEventItem] = deque(maxlen=keep)
        self._seen: OrderedDict[str, list[PhoneLane]] = OrderedDict()
        self._seen_max = seen_max
        self._stats: PhoneListenerStats | None = None
        self._last_id: str | None = None
        self._subs: set[asyncio.Queue[PhoneEventFrame]] = set()

    async def first_seen(self, event_id: str, lane: PhoneLane, ttl_s: int) -> bool:
        if event_id in self._seen:
            return False
        self._seen[event_id] = [lane]
        while len(self._seen) > self._seen_max:
            self._seen.popitem(last=False)
        return True

    async def add_lane(self, event_id: str, lane: PhoneLane) -> bool:
        lanes = self._seen.setdefault(event_id, [])
        if lane in lanes:
            return False
        lanes.append(lane)
        return True

    async def append(self, item: PhoneEventItem) -> None:
        self._items.append(item)

    async def recent(self, limit: int) -> list[PhoneEventItem]:
        items = list(reversed(self._items))[:limit]
        return [i.model_copy(update={"lanes": list(self._seen.get(i.event.id, i.lanes))}) for i in items]

    async def put_stats(self, stats: PhoneListenerStats) -> None:
        self._stats = stats

    async def stats(self) -> PhoneListenerStats | None:
        return self._stats

    async def publish(self, frame: PhoneEventFrame) -> None:
        for q in list(self._subs):
            q.put_nowait(frame)

    async def follow(self) -> AsyncIterator[PhoneEventFrame]:
        q: asyncio.Queue[PhoneEventFrame] = asyncio.Queue()
        self._subs.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)

    async def get_last_direct_id(self) -> str | None:
        return self._last_id

    async def set_last_direct_id(self, event_id: str) -> None:
        self._last_id = event_id


class RedisPhoneEventStore:
    def __init__(self, client, *, prefix: str = "miva", keep: int = 500) -> None:
        self.r, self.keep = client, keep
        self.p = f"{prefix}:phone"
        self.events, self.channel = f"{self.p}:events", f"{self.p}:events:new"

    def _seen(self, event_id: str) -> str:
        return f"{self.p}:seen:{event_id}"

    async def first_seen(self, event_id: str, lane: PhoneLane, ttl_s: int) -> bool:
        return bool(await self.r.set(self._seen(event_id), lane, nx=True, ex=ttl_s))

    async def add_lane(self, event_id: str, lane: PhoneLane) -> bool:
        key = self._seen(event_id)
        lanes = _lanes(await self.r.get(key))
        if lane in lanes:
            return False
        await self.r.set(key, ",".join([*lanes, lane]), keepttl=True)
        return True

    async def append(self, item: PhoneEventItem) -> None:
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.lpush(self.events, item.model_dump_json())
            pipe.ltrim(self.events, 0, self.keep - 1)
            await pipe.execute()

    async def recent(self, limit: int) -> list[PhoneEventItem]:
        raw = await self.r.lrange(self.events, 0, limit - 1)
        items = [PhoneEventItem.model_validate_json(x) for x in raw]
        if not items:
            return []
        lanes = await self.r.mget([self._seen(i.event.id) for i in items])
        return [i.model_copy(update={"lanes": _lanes(ln) or i.lanes}) for i, ln in zip(items, lanes, strict=True)]

    async def put_stats(self, stats: PhoneListenerStats) -> None:
        await self.r.set(f"{self.p}:stats", stats.model_dump_json())

    async def stats(self) -> PhoneListenerStats | None:
        raw = await self.r.get(f"{self.p}:stats")
        return PhoneListenerStats.model_validate_json(raw) if raw else None

    async def publish(self, frame: PhoneEventFrame) -> None:
        await self.r.publish(self.channel, frame.model_dump_json())

    async def follow(self) -> AsyncIterator[PhoneEventFrame]:
        pubsub = self.r.pubsub()
        await pubsub.subscribe(self.channel)
        try:
            async for msg in pubsub.listen():
                if msg.get("type") == "message":
                    yield PhoneEventFrame.model_validate_json(msg["data"])
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.aclose()

    async def get_last_direct_id(self) -> str | None:
        return await self.r.get(f"{self.p}:direct:last_id")

    async def set_last_direct_id(self, event_id: str) -> None:
        await self.r.set(f"{self.p}:direct:last_id", event_id)
