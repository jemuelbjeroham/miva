"""miva-wss's own Redis sections (the "cache"): call briefs and what MIVA remembers of past calls, per number.

- brief   `<prefix>:phone:brief:<key>`   the CallBrief of a call MIVA is placing (TTL phone_audio.brief_ttl_s),
                                         taken (GETDEL) when that number's call connects.
- memory  `<prefix>:phone:memory:<key>`  the last phone_audio.memory_keep call summaries with that number, newest
                                         first (TTL phone_audio.memory_ttl_days, renewed by each call).
- auto_answer `<prefix>:phone:auto_answer` the owner's auto-answer switch (AutoAnswerState, no expiry).
- mine    `<prefix>:phone:mine:<subject>` a call that is MIVA's: one MIVA answered (claimed just before it answers)
                                         or one MIVA joined (kept so a reconnect mid-call is joined again). TTL.
`<key>` is a hash of the normalised number: no phone number appears in a Redis key. `<subject>` is the call's
events subject (call/c-<12 hex>), not a number.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Protocol

from miva_config import Settings
from miva_contracts.call_audio import AutoAnswerState, CallBrief
from miva_contracts.console import PhoneReport
from miva_contracts.phone import normalise_number
from pydantic import BaseModel


class CallMemory(BaseModel):
    at: datetime
    direction: str
    name: str | None = None
    summary: str


def number_key(number: str) -> str:
    return hashlib.sha256(normalise_number(number).encode()).hexdigest()[:32]


class CallStore(Protocol):
    async def put_brief(self, brief: CallBrief) -> None: ...
    async def take_brief(self, number: str) -> CallBrief | None: ...
    async def has_brief(self, number: str) -> bool: ...
    async def claim_call(self, subject: str, ttl_s: float) -> None: ...
    async def is_claimed(self, subject: str) -> bool: ...
    async def recall(self, number: str) -> list[CallMemory]: ...
    async def remember(self, number: str, memory: CallMemory) -> None: ...
    async def save_report(self, report: SavedReport) -> None: ...
    async def get_auto_answer(self) -> AutoAnswerState | None: ...
    async def set_auto_answer(self, state: AutoAnswerState) -> None: ...


class SavedReport(BaseModel):
    """A submitted call form, kept (no expiry) beyond the console's call list."""

    session_id: str
    at: datetime
    direction: str
    party: str  # a contact name or the masked number
    report: PhoneReport


class MemoryCallStore:
    def __init__(self, keep: int = 3) -> None:
        self.keep = keep
        self.briefs: dict[str, CallBrief] = {}
        self.memories: dict[str, list[CallMemory]] = {}
        self.reports: list[SavedReport] = []
        self.auto_answer: AutoAnswerState | None = None
        self.claimed: set[str] = set()

    async def put_brief(self, brief: CallBrief) -> None:
        self.briefs[number_key(brief.number)] = brief

    async def take_brief(self, number: str) -> CallBrief | None:
        return self.briefs.pop(number_key(number), None)

    async def has_brief(self, number: str) -> bool:
        return number_key(number) in self.briefs

    async def claim_call(self, subject: str, ttl_s: float) -> None:
        self.claimed.add(subject)

    async def is_claimed(self, subject: str) -> bool:
        return subject in self.claimed

    async def recall(self, number: str) -> list[CallMemory]:
        return list(self.memories.get(number_key(number), []))

    async def remember(self, number: str, memory: CallMemory) -> None:
        k = number_key(number)
        self.memories[k] = [memory, *self.memories.get(k, [])][: self.keep]

    async def save_report(self, report: SavedReport) -> None:
        self.reports.insert(0, report)

    async def get_auto_answer(self) -> AutoAnswerState | None:
        return self.auto_answer

    async def set_auto_answer(self, state: AutoAnswerState) -> None:
        self.auto_answer = state


class RedisCallStore:
    def __init__(self, cfg: Settings, client=None) -> None:
        import redis.asyncio as redis

        pa = cfg.phone_audio
        self.r = client or redis.from_url(cfg.state.redis_url, decode_responses=True, socket_timeout=5)
        self.prefix = f"{cfg.state.key_prefix}:phone"
        self.brief_ttl, self.keep, self.ttl = int(pa.brief_ttl_s), pa.memory_keep, pa.memory_ttl_days * 86400

    async def put_brief(self, brief: CallBrief) -> None:
        await self.r.set(f"{self.prefix}:brief:{number_key(brief.number)}", brief.model_dump_json(), ex=self.brief_ttl)

    async def take_brief(self, number: str) -> CallBrief | None:
        raw = await self.r.getdel(f"{self.prefix}:brief:{number_key(number)}")
        return CallBrief.model_validate_json(raw) if raw else None

    async def has_brief(self, number: str) -> bool:
        return bool(await self.r.exists(f"{self.prefix}:brief:{number_key(number)}"))

    async def claim_call(self, subject: str, ttl_s: float) -> None:
        await self.r.set(f"{self.prefix}:mine:{subject}", "1", ex=max(1, int(ttl_s)))

    async def is_claimed(self, subject: str) -> bool:
        return bool(await self.r.exists(f"{self.prefix}:mine:{subject}"))

    async def recall(self, number: str) -> list[CallMemory]:
        raw = await self.r.lrange(f"{self.prefix}:memory:{number_key(number)}", 0, self.keep - 1)
        return [CallMemory.model_validate(json.loads(x)) for x in raw]

    async def remember(self, number: str, memory: CallMemory) -> None:
        k = f"{self.prefix}:memory:{number_key(number)}"
        pipe = self.r.pipeline()
        pipe.lpush(k, memory.model_dump_json())
        pipe.ltrim(k, 0, self.keep - 1)
        pipe.expire(k, self.ttl)
        await pipe.execute()

    async def save_report(self, report: SavedReport) -> None:
        """Newest first, no expiry (Redis persists to disk); one entry per submit (re-confirmed: saved again)."""
        await self.r.lpush(f"{self.prefix}:reports", report.model_dump_json())

    async def get_auto_answer(self) -> AutoAnswerState | None:
        raw = await self.r.get(f"{self.prefix}:auto_answer")
        return AutoAnswerState.model_validate_json(raw) if raw else None

    async def set_auto_answer(self, state: AutoAnswerState) -> None:
        await self.r.set(f"{self.prefix}:auto_answer", state.model_dump_json())

    async def aclose(self) -> None:
        await self.r.aclose()


def when(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%d %b %Y")
