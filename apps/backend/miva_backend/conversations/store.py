"""Where console chat conversations live. `ConversationStore` is the port; memory and Redis implement it.

Redis layout (prefix `miva`, next to the incident state):
    miva:conv:{id}            string  ConversationRecord JSON (header + compacted summary)
    miva:conv:{id}:turns      list    one ConversationTurn JSON per turn, append-only (RPUSH)
    miva:convs:{console}      zset    conversation ids by last update (newest first when listed)
Turns are appended atomically and never rewritten; a compaction only moves `compacted_through` and the summary on
the header. Header writes are read-modify-write, serialized per conversation by `Conversations` (service.py).
"""

from __future__ import annotations

from typing import Protocol

import redis.asyncio as aioredis
from miva_contracts.conversations import ConsoleKind, ConversationInfo, ConversationTurn
from miva_observability import get_logger
from pydantic import BaseModel

log = get_logger(__name__)


class ConversationRecord(BaseModel):
    """The stored header: what consoles list, plus the summary only the chat model and compaction agent read."""

    info: ConversationInfo
    summary: str | None = None


class ConversationStore(Protocol):
    async def put(self, record: ConversationRecord) -> None: ...
    async def get(self, conversation_id: str) -> ConversationRecord | None: ...
    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> int: ...  # -> turn count
    async def turns(self, conversation_id: str, start: int = 0, end: int | None = None) -> list[ConversationTurn]: ...
    async def list(self, console: ConsoleKind, limit: int) -> list[ConversationRecord]: ...
    async def list_open(self) -> list[ConversationRecord]: ...
    async def delete(self, conversation_id: str) -> bool: ...
    async def close(self) -> None: ...


class MemoryConversationStore:
    """Single process (tests, local runs without Redis)."""

    def __init__(self) -> None:
        self._records: dict[str, ConversationRecord] = {}
        self._turns: dict[str, list[ConversationTurn]] = {}

    async def put(self, record: ConversationRecord) -> None:
        self._records[record.info.conversation_id] = record.model_copy(deep=True)
        self._turns.setdefault(record.info.conversation_id, [])

    async def get(self, conversation_id: str) -> ConversationRecord | None:
        r = self._records.get(conversation_id)
        return r.model_copy(deep=True) if r else None

    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> int:
        stored = self._turns.setdefault(conversation_id, [])
        stored.extend(t.model_copy() for t in turns)
        return len(stored)

    async def turns(self, conversation_id: str, start: int = 0, end: int | None = None) -> list[ConversationTurn]:
        return [t.model_copy() for t in self._turns.get(conversation_id, [])[start:end]]

    async def list(self, console: ConsoleKind, limit: int) -> list[ConversationRecord]:
        rs = [r for r in self._records.values() if r.info.console == console]
        rs.sort(key=lambda r: r.info.updated_at, reverse=True)
        return [r.model_copy(deep=True) for r in rs[:limit]]

    async def list_open(self) -> list[ConversationRecord]:
        return [r.model_copy(deep=True) for r in self._records.values() if r.info.status == "open"]

    async def delete(self, conversation_id: str) -> bool:
        self._turns.pop(conversation_id, None)
        return self._records.pop(conversation_id, None) is not None

    async def close(self) -> None:
        pass


class RedisConversationStore:
    def __init__(self, client: aioredis.Redis, *, prefix: str = "miva", own_client: bool = False) -> None:
        self.r, self.p, self._own = client, prefix, own_client

    @classmethod
    def from_url(cls, url: str, *, prefix: str = "miva") -> RedisConversationStore:
        return cls(aioredis.from_url(url, decode_responses=True), prefix=prefix, own_client=True)

    def _k(self, conversation_id: str) -> str:
        return f"{self.p}:conv:{conversation_id}"

    def _index(self, console: str) -> str:
        return f"{self.p}:convs:{console}"

    async def put(self, record: ConversationRecord) -> None:
        info = record.info
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.set(self._k(info.conversation_id), record.model_dump_json())
            pipe.zadd(self._index(info.console), {info.conversation_id: info.updated_at.timestamp()})
            await pipe.execute()

    async def get(self, conversation_id: str) -> ConversationRecord | None:
        raw = await self.r.get(self._k(conversation_id))
        return ConversationRecord.model_validate_json(raw) if raw else None

    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> int:
        return int(await self.r.rpush(f"{self._k(conversation_id)}:turns", *[t.model_dump_json() for t in turns]))

    async def turns(self, conversation_id: str, start: int = 0, end: int | None = None) -> list[ConversationTurn]:
        stop = -1 if end is None else end - 1
        if end is not None and end <= start:
            return []
        raw = await self.r.lrange(f"{self._k(conversation_id)}:turns", start, stop)
        return [ConversationTurn.model_validate_json(x) for x in raw]

    async def _many(self, ids: list[str]) -> list[ConversationRecord]:
        if not ids:
            return []
        raws = await self.r.mget([self._k(i) for i in ids])
        return [ConversationRecord.model_validate_json(x) for x in raws if x]

    async def list(self, console: ConsoleKind, limit: int) -> list[ConversationRecord]:
        ids = await self.r.zrevrange(self._index(console), 0, max(limit - 1, 0))
        return await self._many(list(ids))

    async def list_open(self) -> list[ConversationRecord]:
        out: list[ConversationRecord] = []
        for console in ("operator", "sre"):
            ids = await self.r.zrange(self._index(console), 0, -1)
            out += [r for r in await self._many(list(ids)) if r.info.status == "open"]
        return out

    async def delete(self, conversation_id: str) -> bool:
        rec = await self.get(conversation_id)
        if rec is None:
            return False
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.delete(self._k(conversation_id), f"{self._k(conversation_id)}:turns")
            pipe.zrem(self._index(rec.info.console), conversation_id)
            await pipe.execute()
        return True

    async def close(self) -> None:
        if self._own:
            await self.r.aclose()
