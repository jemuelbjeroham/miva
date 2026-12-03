"""Incident archive: the milestone snapshot of an incident (after its agents finish, and when it is closed).

The archive is the incident history in Neo4j (`graphstore/`): `HistoryArchive` hands each milestone to the
`DurableStateStore`, which writes it graph-first (and queues it if the graph is down). Every section is already
written through as it happens; the snapshot adds what is Redis-only in between (timeline, agent runs).
`MemoryArchive` / `NullArchive`: tests and runs without a graph.

"Have we seen this before?" is answered by retrieval (`rag/`): closed, reviewed incidents ingested as knowledge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from miva_contracts.incident import IncidentState
from miva_observability import get_logger

if TYPE_CHECKING:
    from ..graphstore.durable import DurableStateStore

log = get_logger(__name__)


class IncidentArchive(Protocol):
    async def save(self, state: IncidentState) -> None: ...


class NullArchive:
    async def save(self, state: IncidentState) -> None:
        return None


class MemoryArchive:
    def __init__(self) -> None:
        self.saved: dict[str, IncidentState] = {}

    async def save(self, state: IncidentState) -> None:
        self.saved[state.incident_id] = state.model_copy(deep=True)
        log.info("incident archived (memory)", extra={"incident_id": state.incident_id, "version": state.version})


class HistoryArchive:
    """Milestones go to the incident history (Neo4j) through the durable store."""

    def __init__(self, store: DurableStateStore) -> None:
        self.store = store

    async def save(self, state: IncidentState) -> None:
        await self.store.archive(state)
        log.info("incident archived (graph)", extra={"incident_id": state.incident_id, "version": state.version})
