"""Incident state store: the shared, live picture of each incident that every agent reads and writes.

Rules enforced here (deterministic, not prompts):
- Each section has one writer (`SECTION_OWNERS`): a component writing another's section is refused.
- Every write bumps `version` and publishes a `StateChange`, so followers (WS /events, MIVA on the bridge)
  can refetch only when something changed.

`RedisStateStore` (state/redis_store.py) is the deployed store; `MemoryStateStore` is the same contract in one
process (tests, offline dev). Both are wrapped by `graphstore.durable.DurableStateStore`, which writes the incident
history to Neo4j first (the durable record) and can `restore` an incident from it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Protocol

from miva_contracts import IncidentStatus, Signal, TimelineEntry
from miva_contracts.incident import (
    SECTION_MODELS,
    SECTION_OWNERS,
    AgentRun,
    DetectionSection,
    IncidentState,
    StateChange,
)
from miva_observability import get_logger
from pydantic import BaseModel

log = get_logger(__name__)


class SectionOwnershipError(PermissionError):
    pass


class UnknownIncident(KeyError):
    pass


def check_writer(section: str, value: BaseModel, writer: str) -> None:
    owner = SECTION_OWNERS.get(section)
    if owner is None:
        raise ValueError(f"unknown section '{section}'")
    if owner != writer:
        log.error("refused write to another component's section", extra={"section": section, "writer": writer})
        raise SectionOwnershipError(f"'{writer}' may not write section '{section}' (owner: {owner})")
    if not isinstance(value, SECTION_MODELS[section]):
        raise TypeError(f"section '{section}' takes {SECTION_MODELS[section].__name__}")


def now() -> datetime:
    return datetime.now(UTC)


class StateStore(Protocol):
    async def open_incident(self, signal: Signal, detection: DetectionSection) -> IncidentState: ...
    async def find_open(self, rule_id: str, channel: str | None) -> str | None: ...
    async def find_open_on_channel(self, channel: str) -> str | None: ...
    async def put_section(self, incident_id: str, section: str, value: BaseModel, *, writer: str) -> int: ...
    async def set_agent(self, incident_id: str, agent: str, run: AgentRun) -> int: ...
    async def set_status(self, incident_id: str, status: IncidentStatus) -> int: ...
    async def add_timeline(self, incident_id: str, actor: str, event: str) -> int: ...
    async def get(self, incident_id: str) -> IncidentState | None: ...
    async def list_recent(self, limit: int = 50) -> list[IncidentState]: ...
    def changes(self) -> AsyncIterator[StateChange]: ...
    async def close(self) -> None: ...


class MemoryStateStore:
    def __init__(self, timeline_max: int = 500, correlate_s: float = 600.0) -> None:
        self.timeline_max, self.correlate_s = timeline_max, correlate_s
        self._states: dict[str, IncidentState] = {}
        self._open: dict[tuple[str, str | None], str] = {}
        self._subs: set[asyncio.Queue[StateChange]] = set()
        self._lock = asyncio.Lock()

    async def open_incident(self, signal: Signal, detection: DetectionSection) -> IncidentState:
        async with self._lock:
            from miva_contracts import Incident  # id format shared with the rest of MIVA

            inc_id = Incident(summary=signal.summary).id
            t = now()
            st = IncidentState(
                incident_id=inc_id,
                version=1,
                opened_at=t,
                updated_at=t,
                status=IncidentStatus.DETECTED,
                channel=signal.channel,
                summary=signal.summary,
                detection=detection,
                timeline=[TimelineEntry(actor="detector", event=f"signal {signal.detector}")],
            )
            self._states[inc_id] = st
            self._open[(detection.rule_id, signal.channel)] = inc_id
        self._publish(inc_id, 1, "opened")
        log.info("incident opened (memory store)", extra={"incident_id": inc_id, "rule": detection.rule_id})
        return st.model_copy(deep=True)

    async def find_open(self, rule_id: str, channel: str | None) -> str | None:
        inc = self._open.get((rule_id, channel))
        st = self._states.get(inc) if inc else None
        return inc if st and st.status != IncidentStatus.CLOSED else None

    async def find_open_on_channel(self, channel: str) -> str | None:
        """Newest open incident on `channel` opened within `correlate_s` (related signals join it)."""
        recent = [
            s
            for s in self._states.values()
            if s.channel == channel
            and s.status != IncidentStatus.CLOSED
            and (now() - s.opened_at).total_seconds() < self.correlate_s
        ]
        return max(recent, key=lambda s: s.opened_at).incident_id if recent else None

    async def _update(self, incident_id: str, section: str, fn) -> int:
        async with self._lock:
            st = self._states.get(incident_id)
            if st is None:
                raise UnknownIncident(incident_id)
            fn(st)
            st.version += 1
            st.updated_at = now()
            v = st.version
        self._publish(incident_id, v, section)
        log.debug("state written", extra={"incident_id": incident_id, "section": section, "version": v})
        return v

    async def put_section(self, incident_id: str, section: str, value: BaseModel, *, writer: str) -> int:
        check_writer(section, value, writer)
        return await self._update(incident_id, section, lambda st: setattr(st, section, value.model_copy(deep=True)))

    async def set_agent(self, incident_id: str, agent: str, run: AgentRun) -> int:
        return await self._update(incident_id, "agents", lambda st: st.agents.__setitem__(agent, run))

    async def set_status(self, incident_id: str, status: IncidentStatus) -> int:
        return await self._update(incident_id, "status", lambda st: setattr(st, "status", status))

    async def add_timeline(self, incident_id: str, actor: str, event: str) -> int:
        def add(st: IncidentState) -> None:
            st.timeline.append(TimelineEntry(actor=actor, event=event[:500]))
            del st.timeline[: -self.timeline_max]

        return await self._update(incident_id, "timeline", add)

    async def get(self, incident_id: str) -> IncidentState | None:
        st = self._states.get(incident_id)
        return st.model_copy(deep=True) if st else None

    async def restore(self, st: IncidentState) -> None:
        """Put an incident back from its durable record (the graph)."""
        async with self._lock:
            self._states[st.incident_id] = st.model_copy(deep=True)
            if st.detection and st.status != IncidentStatus.CLOSED:
                self._open[(st.detection.rule_id, st.channel)] = st.incident_id

    async def list_recent(self, limit: int = 50) -> list[IncidentState]:
        items = sorted(self._states.values(), key=lambda s: s.opened_at, reverse=True)[:limit]
        return [s.model_copy(deep=True) for s in items]

    def _publish(self, incident_id: str, version: int, section: str) -> None:
        change = StateChange(incident_id=incident_id, version=version, section=section)
        for q in list(self._subs):
            q.put_nowait(change)

    async def changes(self) -> AsyncIterator[StateChange]:
        q: asyncio.Queue[StateChange] = asyncio.Queue()
        self._subs.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subs.discard(q)

    async def close(self) -> None:
        return None
