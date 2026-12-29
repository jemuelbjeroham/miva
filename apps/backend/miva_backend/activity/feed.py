"""MIVA activity: what each agent is doing, per incident, streamed live to the SRE console (WS /activity/stream).

Writers (code, never a model): the incident controller (agents started / finished, severity), the executor (each
plan step: running, waiting for approval, done, failed) and the handoff desk. Every item is an `ActivityItem`
built from ids and facts; `detail` may quote tool output (UNTRUSTED, rendered as text).

`RedisActivityLog` keeps the newest `keep` items in a list and publishes each new one, so every backend instance
streams the same feed, plus each incident's own list (`per_incident` newest, for the console's "earlier steps":
an incident's whole story even when other incidents filled the shared list); `MemoryActivityLog` is the same
contract in one process (tests, offline dev).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from miva_contracts.console import ActivityItem, ConsoleEvent, PendingApproval
from miva_observability import get_logger

log = get_logger(__name__)


class ActivityLog(Protocol):
    async def append(self, item: ActivityItem) -> None: ...
    async def recent(self, limit: int, incident_id: str | None = None) -> list[ActivityItem]: ...  # newest first
    def follow(self) -> AsyncIterator[ActivityItem]: ...
    async def close(self) -> None: ...


class MemoryActivityLog:
    def __init__(self, keep: int = 500, per_incident: int = 300) -> None:
        self._items: deque[ActivityItem] = deque(maxlen=keep)
        self._by: dict[str, deque[ActivityItem]] = {}
        self.per_incident = per_incident
        self._subs: set[asyncio.Queue[ActivityItem]] = set()

    async def append(self, item: ActivityItem) -> None:
        self._items.append(item)
        if item.incident_id:
            self._by.setdefault(item.incident_id, deque(maxlen=self.per_incident)).append(item)
        for q in list(self._subs):
            q.put_nowait(item)

    async def recent(self, limit: int, incident_id: str | None = None) -> list[ActivityItem]:
        if incident_id is not None:
            return list(reversed(self._by.get(incident_id, ())))[:limit]
        return list(reversed(self._items))[:limit]

    async def follow(self) -> AsyncIterator[ActivityItem]:
        q: asyncio.Queue[ActivityItem] = asyncio.Queue()
        self._subs.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)

    async def close(self) -> None:
        return None


class RedisActivityLog:
    """miva:activity (list, newest first, capped) + miva:activity:inc:<id> (each incident's own, capped, expiring) +
    miva:activity:new (pub/sub)."""

    def __init__(
        self, client, *, prefix: str = "miva", keep: int = 500, per_incident: int = 300, ttl_s: int = 7 * 86400
    ) -> None:
        self.r, self.key, self.keep = client, f"{prefix}:activity", keep
        self.per_incident, self.ttl_s = per_incident, ttl_s
        self.channel = f"{prefix}:activity:new"

    def _inc_key(self, incident_id: str) -> str:
        return f"{self.key}:inc:{incident_id}"

    async def append(self, item: ActivityItem) -> None:
        data = item.model_dump_json()
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.lpush(self.key, data)
            pipe.ltrim(self.key, 0, self.keep - 1)
            if item.incident_id:
                k = self._inc_key(item.incident_id)
                pipe.lpush(k, data)
                pipe.ltrim(k, 0, self.per_incident - 1)
                pipe.expire(k, self.ttl_s)
            await pipe.execute()
        await self.r.publish(self.channel, data)

    async def recent(self, limit: int, incident_id: str | None = None) -> list[ActivityItem]:
        key = self._inc_key(incident_id) if incident_id else self.key
        raw = await self.r.lrange(key, 0, limit - 1)
        return [ActivityItem.model_validate_json(x) for x in raw]

    async def follow(self) -> AsyncIterator[ActivityItem]:
        pubsub = self.r.pubsub()
        await pubsub.subscribe(self.channel)
        try:
            async for msg in pubsub.listen():
                if msg.get("type") == "message":
                    yield ActivityItem.model_validate_json(msg["data"])
        finally:
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe()
                await pubsub.aclose()

    async def close(self) -> None:  # the client belongs to the state store
        return None


class Activity:
    """Records activity items (and pokes WS /events so a console without the stream refetches)."""

    def __init__(self, log_: ActivityLog, publish: Callable[[ConsoleEvent], None] | None = None) -> None:
        self.log, self._publish = log_, publish

    async def note(
        self,
        incident_id: str | None,
        agent: str,
        summary: str,
        *,
        outcome: str = "info",
        tool: str | None = None,
        detail: str | None = None,
        step: int | None = None,
        approval: PendingApproval | None = None,
        resolves: str | None = None,
    ) -> ActivityItem:
        item = ActivityItem(
            id=f"ACT-{uuid4().hex[:12]}",
            ts=datetime.now(UTC),
            incident_id=incident_id,
            agent=agent,
            summary=summary[:300],
            tool=tool,
            outcome=outcome,  # type: ignore[arg-type]
            detail=detail[:400] if detail else None,
            step=step,
            approval=approval,
            resolves=resolves,
        )
        try:
            await self.log.append(item)
        except Exception:  # noqa: BLE001 - the feed is a view; the work it describes carries on
            log.warning("activity not recorded", extra={"incident_id": incident_id, "agent": agent}, exc_info=True)
            return item
        if self._publish is not None:
            self._publish(ConsoleEvent(type="activity", incident_id=incident_id, ts=item.ts))
        log.debug("activity", extra={"incident_id": incident_id, "agent": agent, "outcome": outcome})
        return item


class NullActivity(Activity):
    """No feed configured (agents used standalone): notes are dropped."""

    def __init__(self) -> None:
        super().__init__(MemoryActivityLog(1))

    async def note(self, incident_id, agent, summary, **kw) -> ActivityItem:  # type: ignore[override]
        return ActivityItem(
            id="ACT-none",
            ts=datetime.now(UTC),
            incident_id=incident_id,
            agent=agent,
            summary=summary[:300],
            outcome=kw.get("outcome", "info"),
        )
