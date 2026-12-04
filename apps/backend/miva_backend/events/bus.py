"""In-process fan-out to WS /events subscribers (SRE / operator consoles, voice agent).

Frames are `console.ConsoleEvent` (refetch hints) or `console.AlertEvent` (a critical alert). State changes
reach every backend instance through Redis pub/sub (`StateStore.changes`) and are relayed here.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

from miva_contracts.console import AlertEvent, ConsoleEvent
from miva_observability import get_logger

log = get_logger(__name__)

Frame = ConsoleEvent | AlertEvent


class EventBus:
    def __init__(self, max_queue: int = 200) -> None:
        self._subs: set[asyncio.Queue[Frame]] = set()
        self.max_queue = max_queue
        self.published: int = 0
        self.dropped: int = 0
        self.listeners: list[Callable[[Frame], None]] = []  # in-process hooks (the context engine's invalidate)

    def publish(self, frame: Frame) -> None:
        self.published += 1
        for listen in self.listeners:
            listen(frame)
        if frame.type == "alert":
            log.info("alert frame published", extra={"incident_id": frame.incident_id, "subscribers": len(self._subs)})
        for q in list(self._subs):
            if q.full():  # a stuck client must not grow memory: drop its oldest frame
                q.get_nowait()
                self.dropped += 1
                if self.dropped in (1, 10) or self.dropped % 100 == 0:
                    log.warning("slow /events subscriber: frames dropped", extra={"dropped": self.dropped})
            q.put_nowait(frame)

    async def subscribe(self) -> AsyncIterator[Frame]:
        q: asyncio.Queue[Frame] = asyncio.Queue(self.max_queue)
        self._subs.add(q)
        log.info("events subscriber joined", extra={"subscribers": len(self._subs)})
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)
            log.info("events subscriber left", extra={"subscribers": len(self._subs)})

    @property
    def subscribers(self) -> int:
        return len(self._subs)
