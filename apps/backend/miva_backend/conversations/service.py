"""Console chat conversations: create, append turns, give the chat model its context, rename, delete, compact, close.

Who writes what (one writer per field):
- turns, turn count, `updated_at`, reopening a closed chat ........ the chat session (voice agent) via `append`
- title (and `title_by_user`) ....................................... a person, via `rename`
- summary, `compacted_through`, description, title (if not renamed), closing ... the compaction agent, via
  `compact` (every `chat.compaction_interval_s`, see scheduler.py) and `close`
Header writes are short read-modify-write steps under a per-conversation lock. A compaction reads a snapshot,
asks the compaction agent (slow, outside the lock), then writes only its own fields under the lock: turns
appended meanwhile land after the folded range, so nothing is lost. One compaction per conversation at a time.
Every change publishes a `conversation` ConsoleEvent so the consoles' conversations widget refreshes.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from miva_contracts.console import ConsoleEvent
from miva_contracts.conversations import (
    ConsoleKind,
    ConversationContext,
    ConversationDetail,
    ConversationInfo,
    ConversationTurn,
)
from miva_observability import get_logger

from ..agents.compaction_agent import CompactionAgent, CompactionInput
from ..events.bus import EventBus
from .store import ConversationRecord, ConversationStore

log = get_logger(__name__)


DEFAULT_TITLE = "New conversation"  # until the compaction agent (or a person) names it


class UnknownConversation(LookupError):
    pass


@dataclass(frozen=True)
class ChatPolicy:
    keep_recent_turns: int = 8
    compact_min_turns: int = 4
    history_turns: int = 40


def new_id() -> str:
    return f"CONV-{uuid.uuid4().hex[:12]}"


def _now() -> datetime:
    return datetime.now(UTC)


class Conversations:
    def __init__(
        self,
        store: ConversationStore,
        compactor: CompactionAgent,
        *,
        bus: EventBus | None = None,
        policy: ChatPolicy | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self.store, self.compactor, self.bus = store, compactor, bus
        self.policy, self.clock = policy or ChatPolicy(), clock
        self._write: dict[str, asyncio.Lock] = {}
        self._compacting: dict[str, asyncio.Lock] = {}

    def _lock(self, table: dict[str, asyncio.Lock], conversation_id: str) -> asyncio.Lock:
        return table.setdefault(conversation_id, asyncio.Lock())

    def _changed(self, conversation_id: str) -> None:
        if self.bus is not None:
            self.bus.publish(ConsoleEvent(type="conversation", incident_id=conversation_id, ts=self.clock()))

    async def _record(self, conversation_id: str) -> ConversationRecord:
        rec = await self.store.get(conversation_id)
        if rec is None:
            raise UnknownConversation(conversation_id)
        return rec

    # ------------------------------------------------------------------ chat session (voice agent)
    async def create(self, console: ConsoleKind, seat: str, title: str | None = None) -> ConversationInfo:
        now = self.clock()
        info = ConversationInfo(
            conversation_id=new_id(),
            console=console,
            seat=seat,
            title=title or DEFAULT_TITLE,
            title_by_user=bool(title),
            created_at=now,
            updated_at=now,
        )
        await self.store.put(ConversationRecord(info=info))
        log.info("conversation created", extra={"conversation_id": info.conversation_id, "console": console})
        self._changed(info.conversation_id)
        return info

    async def append(self, conversation_id: str, turns: list[ConversationTurn]) -> ConversationInfo:
        async with self._lock(self._write, conversation_id):
            rec = await self._record(conversation_id)
            count = await self.store.append(conversation_id, turns)
            info = rec.info
            reopened = info.status == "closed"
            rec.info = info.model_copy(
                update={
                    "turns": count,
                    "updated_at": self.clock(),
                    "status": "open",
                    "closed_at": None if reopened else info.closed_at,
                }
            )
            await self.store.put(rec)
        roles = sorted({t.role for t in turns})
        log.info(
            "conversation turns added",
            extra={"conversation_id": conversation_id, "added": len(turns), "turns": count, "roles": roles},
        )
        if reopened:
            log.info("conversation reopened", extra={"conversation_id": conversation_id})
            self._changed(conversation_id)
        return rec.info

    async def context(self, conversation_id: str) -> ConversationContext:
        """Summary + the turns after it: what the chat model gets instead of the whole chat."""
        rec = await self._record(conversation_id)
        turns = await self.store.turns(conversation_id, rec.info.compacted_through)
        return ConversationContext(info=rec.info, summary=rec.summary, turns=turns)

    async def detail(self, conversation_id: str) -> ConversationDetail:
        rec = await self._record(conversation_id)
        start = max(rec.info.turns - self.policy.history_turns, 0)
        return ConversationDetail(info=rec.info, turns=await self.store.turns(conversation_id, start))

    # ------------------------------------------------------------------ console (people)
    async def info(self, conversation_id: str) -> ConversationInfo:
        return (await self._record(conversation_id)).info

    async def list(self, console: ConsoleKind, limit: int = 50) -> list[ConversationInfo]:
        return [r.info for r in await self.store.list(console, limit)]

    async def rename(self, conversation_id: str, title: str) -> ConversationInfo:
        async with self._lock(self._write, conversation_id):
            rec = await self._record(conversation_id)
            rec.info = rec.info.model_copy(update={"title": title, "title_by_user": True})
            await self.store.put(rec)
        log.info("conversation renamed", extra={"conversation_id": conversation_id, "chars": len(title)})
        self._changed(conversation_id)
        return rec.info

    async def delete(self, conversation_id: str) -> bool:
        async with self._lock(self._write, conversation_id):
            gone = await self.store.delete(conversation_id)
        self._write.pop(conversation_id, None)
        self._compacting.pop(conversation_id, None)
        log.info("conversation deleted", extra={"conversation_id": conversation_id, "existed": gone})
        if gone:
            self._changed(conversation_id)
        return gone

    async def close(self, conversation_id: str) -> ConversationInfo:
        """The person closed the chat: fold everything into the summary, describe it, mark it closed."""
        info = await self.compact(conversation_id, final=True)
        assert info is not None
        return info

    # ------------------------------------------------------------------ compaction agent
    async def compact(self, conversation_id: str, *, final: bool = False) -> ConversationInfo | None:
        """Rolling (final=False): fold all but the last `keep_recent_turns` turns, if enough are waiting.
        Final: fold everything, write the description (and title unless renamed), close. Returns None if a
        rolling compaction had nothing to do."""
        async with self._lock(self._compacting, conversation_id):
            rec = await self._record(conversation_id)
            info = rec.info
            if final and info.status == "closed" and info.compacted_through >= info.turns and info.description:
                return info  # closed twice: nothing new
            start = info.compacted_through
            end = info.turns if final else info.turns - self.policy.keep_recent_turns
            if not final and end - start < self.policy.compact_min_turns:
                return None
            turns = await self.store.turns(conversation_id, start, end) if end > start else []
            current = None if info.title == DEFAULT_TITLE and not info.title_by_user else info.title
            out = await self.compactor.run(
                CompactionInput(info.console, rec.summary, turns, final=final, title=current)
            )
            async with self._lock(self._write, conversation_id):
                rec = await self._record(conversation_id)  # fresh: a rename or new turns may have landed
                now = self.clock()
                update: dict = {
                    "compacted_through": max(end, rec.info.compacted_through),
                    "compactions": rec.info.compactions + (1 if turns else 0),
                    "compacted_at": now if turns else rec.info.compacted_at,
                }
                if final:
                    update |= {"status": "closed", "closed_at": now, "description": out.description, "updated_at": now}
                if (final or rec.info.title == DEFAULT_TITLE) and not rec.info.title_by_user:
                    update["title"] = out.title
                rec.info = rec.info.model_copy(update=update)
                if turns:
                    rec.summary = out.summary
                await self.store.put(rec)
        log.info(
            "conversation closed" if final else "conversation compacted",
            extra={
                "conversation_id": conversation_id,
                "folded": len(turns),
                "compacted_through": rec.info.compacted_through,
                "turns": rec.info.turns,
                "source": out.source,
            },
        )
        self._changed(conversation_id)
        return rec.info

    async def compact_due(self, *, idle_close_s: float) -> dict[str, int]:
        """One scheduler round: compact open chats with enough old turns; close chats idle for `idle_close_s`."""
        compacted = closed = failed = 0
        now = self.clock()
        for rec in await self.store.list_open():
            cid = rec.info.conversation_id
            try:
                if (now - rec.info.updated_at).total_seconds() > idle_close_s:
                    await self.close(cid)
                    closed += 1
                elif await self.compact(cid) is not None:
                    compacted += 1
            except UnknownConversation:
                continue  # deleted meanwhile
            except Exception:  # noqa: BLE001 - one bad conversation must not stop the round
                failed += 1
                log.exception("compaction failed", extra={"conversation_id": cid})
        return {"compacted": compacted, "closed": closed, "failed": failed}
