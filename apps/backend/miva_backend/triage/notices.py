"""Triage notices for the SRE console (GET /sre/triage): what the duplicate check and the watcher decided, with the
buttons the SRE may press. Each change publishes a ConsoleEvent("triage") so the console refetches.

`MemoryNotices` (tests, one process) and `RedisNotices` (deployed; next to the incident state): the notice JSON in a
hash, newest ids in a sorted set, and the alarm (Signal) an ignored / ambiguous notice is about, so a button press
can still open its incident after a restart.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from miva_contracts import Signal
from miva_contracts.console import ConsoleEvent, TriageNotice
from miva_observability import get_logger

log = get_logger(__name__)


def new_id() -> str:
    return f"TRI-{uuid4().hex[:8]}"


class NoticeStore(Protocol):
    async def put(self, n: TriageNotice, signal: Signal | None = None) -> None: ...
    async def get(self, notice_id: str) -> TriageNotice | None: ...
    async def signal(self, notice_id: str) -> Signal | None: ...
    async def recent(self, limit: int = 50) -> list[TriageNotice]: ...


class MemoryNotices:
    def __init__(self, keep: int = 200) -> None:
        self.keep = keep
        self.items: dict[str, TriageNotice] = {}
        self.signals: dict[str, Signal] = {}

    async def put(self, n: TriageNotice, signal: Signal | None = None) -> None:
        self.items[n.id] = n.model_copy(deep=True)
        if signal is not None:
            self.signals[n.id] = signal
        for old in sorted(self.items.values(), key=lambda x: x.created_at)[: max(0, len(self.items) - self.keep)]:
            self.items.pop(old.id, None)
            self.signals.pop(old.id, None)

    async def get(self, notice_id: str) -> TriageNotice | None:
        n = self.items.get(notice_id)
        return n.model_copy(deep=True) if n else None

    async def signal(self, notice_id: str) -> Signal | None:
        return self.signals.get(notice_id)

    async def recent(self, limit: int = 50) -> list[TriageNotice]:
        return [n.model_copy(deep=True) for n in sorted(self.items.values(), key=lambda x: x.created_at,
                                                         reverse=True)[:limit]]  # fmt: skip


class RedisNotices:
    def __init__(self, r, prefix: str = "miva", keep: int = 200) -> None:
        self.r, self.k, self.keep = r, f"{prefix}:triage", keep

    async def put(self, n: TriageNotice, signal: Signal | None = None) -> None:
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.hset(self.k, n.id, n.model_dump_json())
            pipe.zadd(f"{self.k}:ids", {n.id: n.created_at.timestamp()})
            if signal is not None:
                pipe.hset(f"{self.k}:signals", n.id, signal.model_dump_json())
            await pipe.execute()
        old = await self.r.zrange(f"{self.k}:ids", 0, -(self.keep + 1))
        if old:
            async with self.r.pipeline(transaction=True) as pipe:
                pipe.hdel(self.k, *old)
                pipe.hdel(f"{self.k}:signals", *old)
                pipe.zrem(f"{self.k}:ids", *old)
                await pipe.execute()

    async def get(self, notice_id: str) -> TriageNotice | None:
        raw = await self.r.hget(self.k, notice_id)
        return TriageNotice.model_validate_json(raw) if raw else None

    async def signal(self, notice_id: str) -> Signal | None:
        raw = await self.r.hget(f"{self.k}:signals", notice_id)
        return Signal.model_validate(json.loads(raw)) if raw else None

    async def recent(self, limit: int = 50) -> list[TriageNotice]:
        ids = await self.r.zrevrange(f"{self.k}:ids", 0, limit - 1)
        raws = await self.r.hmget(self.k, ids) if ids else []
        return [TriageNotice.model_validate_json(x) for x in raws if x]


class Notices:
    """The store plus the console ping. Every notice is logged (kind, ids, confidence; never the alarm text)."""

    def __init__(self, store: NoticeStore, publish: Callable[[ConsoleEvent], None] | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:  # fmt: skip
        self.store, self.publish, self.clock = store, publish, clock

    async def save(self, n: TriageNotice, signal: Signal | None = None) -> TriageNotice:
        await self.store.put(n, signal)
        log.info(
            "triage notice",
            extra={"notice_id": n.id, "kind": n.kind, "status": n.status, "incident_id": n.incident_id,
                   "match": n.match.incident_id if n.match else None, "confidence": n.confidence, "count": n.count,
                   "decision": n.decision},
        )  # fmt: skip
        if self.publish is not None:
            self.publish(ConsoleEvent(type="triage", incident_id=n.incident_id, ts=self.clock()))
        return n
