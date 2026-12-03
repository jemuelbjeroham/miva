"""Incident history: the durable record of every incident (Neo4j; replaces Firestore).

Persistence by cost of loss (Redis vs graph):
- write-through, graph FIRST, then Redis: status changes and every section (detection, situation, severity decision,
  plans, executor steps = actions, approvals, ticket, bridge, review, closure). The executor saves a step as
  "running" with its arguments before it calls the tool, so its Action exists in the graph before it runs
  (write-ahead; `idempotency_key` makes a retry update the same Action, never a second one).
- Redis only: the timeline stream, agent runs, open-incident keys, approval tokens, caches (cheap to lose).
- milestones (`snapshot`: agents finished, closed): the whole state, timeline included.
- recovery: `open_states()` rebuilds every open incident, so Redis can be refilled from the graph on restart.

`IncidentHistory` is the port; `Neo4jIncidentHistory` (neo4j_history.py) the real one; `MemoryIncidentHistory` here
for tests and single-process dev. Section JSON is stored as given (text inside stays UNTRUSTED).
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from miva_contracts import IncidentStatus
from miva_contracts.incident import IncidentState
from miva_observability import get_logger
from pydantic import BaseModel

log = get_logger(__name__)


class IncidentHistory(Protocol):
    name: str

    async def opened(self, st: IncidentState) -> None: ...
    async def section(self, incident_id: str, section: str, value: BaseModel, at: datetime) -> None: ...
    async def status(self, incident_id: str, status: IncidentStatus, at: datetime) -> None: ...
    async def snapshot(self, st: IncidentState) -> None: ...
    async def open_states(self) -> list[IncidentState]: ...
    async def get(self, incident_id: str) -> IncidentState | None: ...
    async def aclose(self) -> None: ...


class MemoryIncidentHistory:
    """Same contract in one process. Keeps the last full picture per incident, rebuilt from the writes it saw."""

    name = "memory"

    def __init__(self) -> None:
        self.states: dict[str, IncidentState] = {}
        self.writes: list[tuple[str, str]] = []  # (incident_id, what) in order, for tests

    async def opened(self, st: IncidentState) -> None:
        self.states[st.incident_id] = st.model_copy(deep=True)
        self.writes.append((st.incident_id, "opened"))

    async def section(self, incident_id: str, section: str, value: BaseModel, at: datetime) -> None:
        st = self.states.get(incident_id)
        if st is not None:
            setattr(st, section, value.model_copy(deep=True))
            st.updated_at = at
        self.writes.append((incident_id, section))

    async def status(self, incident_id: str, status: IncidentStatus, at: datetime) -> None:
        st = self.states.get(incident_id)
        if st is not None:
            st.status, st.updated_at = status, at
        self.writes.append((incident_id, f"status:{status.value}"))

    async def snapshot(self, st: IncidentState) -> None:
        self.states[st.incident_id] = st.model_copy(deep=True)
        self.writes.append((st.incident_id, "snapshot"))

    async def open_states(self) -> list[IncidentState]:
        return [s.model_copy(deep=True) for s in self.states.values() if s.status != IncidentStatus.CLOSED]

    async def get(self, incident_id: str) -> IncidentState | None:
        st = self.states.get(incident_id)
        return st.model_copy(deep=True) if st else None

    async def aclose(self) -> None:
        return None
