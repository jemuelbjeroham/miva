"""Typed in-process pub/sub. Every consumer gets its own bounded queue, so a slow consumer (e.g. keyframe
tagging) can never stall a fast one (e.g. wake-word detection). Full queues drop the OLDEST item."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Topic[T]:
    name: str


@dataclass
class Subscription[T]:
    topic: Topic[T]
    queue: asyncio.Queue[T]
    dropped: int = 0
    _closed: bool = field(default=False, repr=False)

    def __aiter__(self) -> AsyncIterator[T]:
        return self

    async def __anext__(self) -> T:
        if self._closed and self.queue.empty():
            raise StopAsyncIteration
        item = await self.queue.get()
        if item is _CLOSE:
            raise StopAsyncIteration
        return item

    async def get(self, within_s: float | None = None) -> T:
        return await asyncio.wait_for(self.__anext__(), within_s)

    def get_nowait(self) -> T | None:
        """Next queued item, or None if nothing is waiting (or the bus closed)."""
        try:
            item = self.queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        return None if item is _CLOSE else item


_CLOSE: object = object()


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[str, list[Subscription]] = {}

    def subscribe[T](self, topic: Topic[T], maxsize: int = 256) -> Subscription[T]:
        sub: Subscription[T] = Subscription(topic, asyncio.Queue(maxsize=maxsize))
        self._subs.setdefault(topic.name, []).append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        subs = self._subs.get(sub.topic.name, [])
        if sub in subs:
            subs.remove(sub)

    def publish[T](self, topic: Topic[T], item: T) -> None:
        for sub in self._subs.get(topic.name, ()):
            q = sub.queue
            if q.full():
                q.get_nowait()
                sub.dropped += 1
            q.put_nowait(item)

    def close(self) -> None:
        for subs in self._subs.values():
            for sub in subs:
                sub._closed = True
                if sub.queue.full():
                    sub.queue.get_nowait()
                sub.queue.put_nowait(_CLOSE)  # type: ignore[arg-type]
        self._subs.clear()
