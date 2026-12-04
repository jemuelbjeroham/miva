"""What each signed-in person did on the console (GET /me/history): triage decisions (one by one or "Dismiss all"),
reverts and approvals. Keyed by the session's user id, never by anything the page sends. Newest `keep` per person.

`MemoryHistory` (tests, one process) and `RedisHistory` (deployed): entries in a hash per person, ids in a sorted
set by time, like the triage notices.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from miva_contracts.console import UserActivity
from miva_observability import get_logger

log = get_logger(__name__)


def new_id() -> str:
    return f"ACT-{uuid4().hex[:10]}"


class HistoryStore(Protocol):
    async def put(self, user_id: str, a: UserActivity) -> None: ...
    async def recent(self, user_id: str, limit: int = 50) -> list[UserActivity]: ...


class MemoryHistory:
    def __init__(self, keep: int = 200) -> None:
        self.keep = keep
        self.items: dict[str, dict[str, UserActivity]] = {}

    async def put(self, user_id: str, a: UserActivity) -> None:
        mine = self.items.setdefault(user_id, {})
        mine[a.id] = a.model_copy(deep=True)
        for old in sorted(mine.values(), key=lambda x: x.ts)[: max(0, len(mine) - self.keep)]:
            mine.pop(old.id, None)

    async def recent(self, user_id: str, limit: int = 50) -> list[UserActivity]:
        mine = list(self.items.get(user_id, {}).values())  # first-recorded order breaks ties of equal times
        order = sorted(range(len(mine)), key=lambda i: (mine[i].ts, i), reverse=True)
        return [mine[i].model_copy(deep=True) for i in order[:limit]]


class RedisHistory:
    def __init__(self, r, prefix: str = "miva", keep: int = 200) -> None:
        self.r, self.prefix, self.keep = r, prefix, keep

    def _k(self, user_id: str) -> str:
        return f"{self.prefix}:history:{user_id}"

    async def put(self, user_id: str, a: UserActivity) -> None:
        k = self._k(user_id)
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.hset(k, a.id, a.model_dump_json())
            pipe.zadd(f"{k}:ids", {a.id: a.ts.timestamp()})
            await pipe.execute()
        old = await self.r.zrange(f"{k}:ids", 0, -(self.keep + 1))
        if old:
            async with self.r.pipeline(transaction=True) as pipe:
                pipe.hdel(k, *old)
                pipe.zrem(f"{k}:ids", *old)
                await pipe.execute()

    async def recent(self, user_id: str, limit: int = 50) -> list[UserActivity]:
        k = self._k(user_id)
        ids = await self.r.zrevrange(f"{k}:ids", 0, limit - 1)
        raws = await self.r.hmget(k, ids) if ids else []
        return [UserActivity.model_validate_json(x) for x in raws if x]


class UserHistory:
    def __init__(self, store: HistoryStore, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.store, self.clock = store, clock

    async def record(self, user_id: str, **kw) -> UserActivity:
        a = UserActivity(id=new_id(), ts=self.clock(), **kw)
        await self.store.put(user_id, a)
        log.info("user activity", extra={"kind": a.kind, "action": a.action, "via": a.via, "notice_id": a.notice_id,
                                          "incident_id": a.incident_id})  # fmt: skip
        return a

    async def recent(self, user_id: str, limit: int = 50) -> list[UserActivity]:
        return await self.store.recent(user_id, limit)

    async def mark_reverted(self, user_id: str, notice_id: str) -> None:
        """The person's latest still-standing decision on this notice is no longer in force."""
        for a in await self.store.recent(user_id, 200):
            if a.notice_id == notice_id and a.kind == "triage_decision" and a.reverted_at is None:
                a.reverted_at, a.revertible = self.clock(), False
                await self.store.put(user_id, a)
                return
