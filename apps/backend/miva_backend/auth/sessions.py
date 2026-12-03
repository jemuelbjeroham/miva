"""Console sessions: an opaque random id in an httpOnly cookie, the session itself on the server (Redis, so every
backend instance sees it and a restart keeps people signed in; memory in tests). Each session carries its own CSRF
token, sent back by the console as X-CSRF-Token on every change. SSO sign-ins in progress (state, nonce, PKCE
verifier) are kept the same way for a few minutes."""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Protocol


@dataclass
class Session:
    id: str
    user_id: str
    csrf: str
    created_at: datetime
    expires_at: datetime

    @classmethod
    def new(cls, user_id: str, now: datetime, expires_at: datetime) -> Session:
        return cls(secrets.token_urlsafe(32), user_id, secrets.token_urlsafe(24), now, expires_at)


class SessionStore(Protocol):
    async def put(self, s: Session) -> None: ...
    async def get(self, session_id: str) -> Session | None: ...
    async def delete(self, session_id: str) -> None: ...
    async def delete_user(self, user_id: str) -> int: ...
    async def put_pending(self, key: str, data: dict, ttl_s: int) -> None: ...
    async def pop_pending(self, key: str) -> dict | None: ...


class MemorySessions:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.sessions: dict[str, Session] = {}
        self.pending: dict[str, tuple[float, dict]] = {}

    async def put(self, s: Session) -> None:
        self.sessions[s.id] = s

    async def get(self, session_id: str) -> Session | None:
        s = self.sessions.get(session_id)
        if s is not None and s.expires_at <= self.clock():
            self.sessions.pop(session_id, None)
            return None
        return s

    async def delete(self, session_id: str) -> None:
        self.sessions.pop(session_id, None)

    async def delete_user(self, user_id: str) -> int:
        gone = [k for k, s in self.sessions.items() if s.user_id == user_id]
        for k in gone:
            self.sessions.pop(k, None)
        return len(gone)

    async def put_pending(self, key: str, data: dict, ttl_s: int) -> None:
        self.pending[key] = (self.clock().timestamp() + ttl_s, data)

    async def pop_pending(self, key: str) -> dict | None:
        item = self.pending.pop(key, None)
        return item[1] if item and item[0] >= self.clock().timestamp() else None


class RedisSessions:
    def __init__(self, r, prefix: str = "miva") -> None:
        self.r, self.p = r, prefix

    def _k(self, sid: str) -> str:
        return f"{self.p}:session:{sid}"

    async def put(self, s: Session) -> None:
        ttl = max(1, int((s.expires_at - s.created_at).total_seconds()))
        data = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in asdict(s).items()}
        async with self.r.pipeline(transaction=True) as pipe:
            pipe.set(self._k(s.id), json.dumps(data), ex=ttl)
            pipe.sadd(f"{self.p}:user-sessions:{s.user_id}", s.id)
            await pipe.execute()

    async def get(self, session_id: str) -> Session | None:
        raw = await self.r.get(self._k(session_id))
        if not raw:
            return None
        d = json.loads(raw)
        return Session(d["id"], d["user_id"], d["csrf"], datetime.fromisoformat(d["created_at"]),
                       datetime.fromisoformat(d["expires_at"]))  # fmt: skip

    async def delete(self, session_id: str) -> None:
        await self.r.delete(self._k(session_id))

    async def delete_user(self, user_id: str) -> int:
        key = f"{self.p}:user-sessions:{user_id}"
        ids = await self.r.smembers(key)
        if ids:
            await self.r.delete(*[self._k(i) for i in ids])
        await self.r.delete(key)
        return len(ids)

    async def put_pending(self, key: str, data: dict, ttl_s: int) -> None:
        await self.r.set(f"{self.p}:sso:{key}", json.dumps(data), ex=ttl_s)

    async def pop_pending(self, key: str) -> dict | None:
        raw = await self.r.getdel(f"{self.p}:sso:{key}")
        return json.loads(raw) if raw else None
