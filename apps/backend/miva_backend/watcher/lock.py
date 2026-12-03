"""Leader lock for always-running loops: one backend instance watches at a time; another takes over when the
leader stops renewing (its key expires after `ttl_s`). Redis when the state is in Redis; always the leader in one
process."""

from __future__ import annotations

from typing import Protocol
from uuid import uuid4

from miva_observability import get_logger

log = get_logger(__name__)


class LeaderLock(Protocol):
    async def acquire(self) -> bool: ...  # True while this process is the leader (call every pass: it renews)
    async def release(self) -> None: ...


class LocalLock:
    async def acquire(self) -> bool:
        return True

    async def release(self) -> None:
        return None


class RedisLeaderLock:
    def __init__(self, r, key: str, ttl_s: float) -> None:
        self.r, self.key, self.ttl_ms = r, key, int(ttl_s * 1000)
        self.me = uuid4().hex
        self.leading = False

    async def acquire(self) -> bool:
        try:
            if await self.r.set(self.key, self.me, nx=True, px=self.ttl_ms):
                ok = True
            elif await self.r.get(self.key) == self.me:
                await self.r.pexpire(self.key, self.ttl_ms)
                ok = True
            else:
                ok = False
        except Exception as e:  # noqa: BLE001 - Redis down: nobody leads (better than two leaders)
            log.warning("leader lock unavailable", extra={"key": self.key, "error": type(e).__name__})
            ok = False
        if ok != self.leading:
            log.info("leadership changed", extra={"key": self.key, "leader": ok})
            self.leading = ok
        return ok

    async def release(self) -> None:
        try:
            if await self.r.get(self.key) == self.me:
                await self.r.delete(self.key)
        except Exception:  # noqa: BLE001
            pass
