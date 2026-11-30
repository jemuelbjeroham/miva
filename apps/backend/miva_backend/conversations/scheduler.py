"""Runs the compaction agent over open console chats every `chat.compaction_interval_s` (20 min by default)."""

from __future__ import annotations

import asyncio
import time

from miva_observability import get_logger

from .service import Conversations

log = get_logger(__name__)


class CompactionScheduler:
    def __init__(self, conversations: Conversations, *, interval_s: float, idle_close_s: float) -> None:
        self.conversations, self.interval_s, self.idle_close_s = conversations, interval_s, idle_close_s

    async def tick(self) -> dict[str, int]:
        t0 = time.perf_counter()
        counts = await self.conversations.compact_due(idle_close_s=self.idle_close_s)
        log.info("compaction round", extra={**counts, "ms": round((time.perf_counter() - t0) * 1000)})
        return counts

    async def run(self) -> None:
        log.info("compaction scheduler started", extra={"interval_s": self.interval_s})
        while True:
            await asyncio.sleep(self.interval_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - try again next round
                log.exception("compaction round failed")
