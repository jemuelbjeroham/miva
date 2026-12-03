"""`DurableStateStore`: the live state store (Redis) with the incident history (Neo4j) written through it.

Durable first, cache second:
- put_section / set_status: the ownership check, then the GRAPH write, then Redis (the cache everyone reads);
- open_incident: Redis creates the id, the graph records the new incident at once;
- set_agent / add_timeline: Redis only (high churn; they reach the graph at the next milestone snapshot);
- reads: Redis.
If the graph is down the incident flow keeps going (MIVA never goes silent): the write is logged as an error and
queued, and a background task replays the queue in order until the graph takes it (`retry_s`).
`recover()` refills an empty Redis from the graph's open incidents at startup (Redis lost: AOF off, flushed, new
instance), so open incidents and their plans / pending actions survive a restart.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable

from miva_contracts import IncidentStatus, Signal
from miva_contracts.incident import AgentRun, DetectionSection, IncidentState, StateChange
from miva_observability import get_logger
from pydantic import BaseModel

from ..state.store import StateStore, check_writer, now
from .history import IncidentHistory

log = get_logger(__name__)
Write = Callable[[], Awaitable[None]]


class DurableStateStore:
    def __init__(self, inner: StateStore, history: IncidentHistory, *, retry_s: float = 5.0) -> None:
        self.inner, self.history, self.retry_s = inner, history, retry_s
        self.pending: list[tuple[str, Write]] = []  # writes the graph has not taken yet, in order
        self._retry: asyncio.Task | None = None

    # ------------------------------------------------------------------ durable writes
    async def _durable(self, what: str, fn: Write) -> None:
        if self.pending:  # keep order: nothing new jumps ahead of a queued write
            self.pending.append((what, fn))
            return
        try:
            await fn()
        except Exception as e:  # noqa: BLE001 - keep the incident flow going; replay later
            log.error("incident history write failed: queued for retry", extra={"what": what, "error": repr(e)[:300]})
            self.pending.append((what, fn))
            self._ensure_retry()

    def _ensure_retry(self) -> None:
        if self._retry is None or self._retry.done():
            self._retry = asyncio.create_task(self._replay(), name="history-replay")

    async def _replay(self) -> None:
        while self.pending:
            await asyncio.sleep(self.retry_s)
            while self.pending:
                what, fn = self.pending[0]
                try:
                    await fn()
                except Exception:  # noqa: BLE001
                    log.warning("incident history still unavailable", extra={"queued": len(self.pending)})
                    break
                self.pending.pop(0)
                log.info("incident history write replayed", extra={"what": what, "queued": len(self.pending)})

    async def flush(self) -> bool:
        """Try the queued writes now (shutdown, tests). True when nothing is left."""
        while self.pending:
            what, fn = self.pending[0]
            try:
                await fn()
            except Exception:  # noqa: BLE001
                return False
            self.pending.pop(0)
        return True

    # ------------------------------------------------------------------ StateStore
    async def open_incident(self, signal: Signal, detection: DetectionSection) -> IncidentState:
        st = await self.inner.open_incident(signal, detection)
        await self._durable(f"{st.incident_id}:opened", lambda: self.history.opened(st))
        return st

    async def put_section(self, incident_id: str, section: str, value: BaseModel, *, writer: str) -> int:
        check_writer(section, value, writer)  # a refused write never reaches the graph either
        at, copy = now(), value.model_copy(deep=True)
        await self._durable(f"{incident_id}:{section}", lambda: self.history.section(incident_id, section, copy, at))
        return await self.inner.put_section(incident_id, section, value, writer=writer)

    async def set_status(self, incident_id: str, status: IncidentStatus) -> int:
        at = now()
        await self._durable(f"{incident_id}:status", lambda: self.history.status(incident_id, status, at))
        return await self.inner.set_status(incident_id, status)

    async def archive(self, st: IncidentState) -> None:
        """Milestone: the whole state (timeline, agent runs) into the graph."""
        copy = st.model_copy(deep=True)
        await self._durable(f"{st.incident_id}:snapshot", lambda: self.history.snapshot(copy))

    async def set_agent(self, incident_id: str, agent: str, run: AgentRun) -> int:
        return await self.inner.set_agent(incident_id, agent, run)

    async def add_timeline(self, incident_id: str, actor: str, event: str) -> int:
        return await self.inner.add_timeline(incident_id, actor, event)

    async def find_open(self, rule_id: str, channel: str | None) -> str | None:
        return await self.inner.find_open(rule_id, channel)

    async def find_open_on_channel(self, channel: str) -> str | None:
        return await self.inner.find_open_on_channel(channel)

    async def get(self, incident_id: str) -> IncidentState | None:
        return await self.inner.get(incident_id)

    async def list_recent(self, limit: int = 50) -> list[IncidentState]:
        return await self.inner.list_recent(limit)

    def changes(self) -> AsyncIterator[StateChange]:
        return self.inner.changes()

    async def restore(self, st: IncidentState) -> None:
        await self.inner.restore(st)  # type: ignore[attr-defined]

    async def close(self) -> None:
        if self._retry is not None:
            self._retry.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._retry
        if self.pending and not await self.flush():
            log.error("incident history writes lost at shutdown", extra={"queued": len(self.pending)})
        await self.inner.close()

    # ------------------------------------------------------------------ recovery
    async def recover(self) -> int:
        """Open incidents the graph has and Redis does not: put them back into Redis. Returns how many."""
        restored = 0
        for st in await self.history.open_states():
            if await self.inner.get(st.incident_id) is None:
                await self.inner.restore(st)  # type: ignore[attr-defined]
                restored += 1
                log.warning("open incident restored from the graph", extra={"incident_id": st.incident_id})
        log.info("incident state recovery", extra={"restored": restored})
        return restored
