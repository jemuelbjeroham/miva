"""Incident history (persistence): Firestore in deployment. Redis holds the live state; the archive keeps every
incident after its agents finish, and answers "have we seen this before?" for the troubleshooting agent.
"""

from __future__ import annotations

from typing import Any, Protocol

from miva_contracts.incident import IncidentState
from miva_observability import get_logger

log = get_logger(__name__)


class IncidentArchive(Protocol):
    async def save(self, state: IncidentState) -> None: ...
    async def similar(self, rule_id: str, channel: str | None, *, exclude: str, limit: int) -> list[IncidentState]: ...


def _rule(state: IncidentState) -> str | None:
    return state.detection.rule_id if state.detection else None


class NullArchive:
    async def save(self, state: IncidentState) -> None:
        return None

    async def similar(self, rule_id: str, channel: str | None, *, exclude: str, limit: int) -> list[IncidentState]:
        return []


class MemoryArchive:
    def __init__(self) -> None:
        self.saved: dict[str, IncidentState] = {}

    async def save(self, state: IncidentState) -> None:
        self.saved[state.incident_id] = state.model_copy(deep=True)
        log.info("incident archived (memory)", extra={"incident_id": state.incident_id, "version": state.version})

    async def similar(self, rule_id: str, channel: str | None, *, exclude: str, limit: int) -> list[IncidentState]:
        hits = [s for s in self.saved.values() if s.incident_id != exclude and _rule(s) == rule_id]
        hits.sort(key=lambda s: (s.channel == channel, s.opened_at), reverse=True)  # same channel first
        return hits[:limit]


class FirestoreArchive:
    """Collection `incidents`, one document per incident: the state JSON plus indexed `rule_id` / `channel`."""

    def __init__(self, collection: str = "incidents", client: Any | None = None, project: str | None = None) -> None:
        if client is None:
            from google.cloud import firestore

            client = firestore.AsyncClient(project=project)
        self.col = client.collection(collection)

    async def save(self, state: IncidentState) -> None:
        await self.col.document(state.incident_id).set(
            {
                "rule_id": _rule(state),
                "channel": state.channel,
                "opened_at": state.opened_at,
                "severity": state.severity.label.value if state.severity else None,
                "state": state.model_dump(mode="json"),
            }
        )
        log.info("incident archived (firestore)", extra={"incident_id": state.incident_id, "version": state.version})

    async def similar(self, rule_id: str, channel: str | None, *, exclude: str, limit: int) -> list[IncidentState]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        q = self.col.where(filter=FieldFilter("rule_id", "==", rule_id)).limit(limit * 4)
        docs = [d.to_dict() async for d in q.stream()]
        states = [IncidentState.model_validate(d["state"]) for d in docs if d and d.get("state")]
        states = [s for s in states if s.incident_id != exclude]
        states.sort(key=lambda s: (s.channel == channel, s.opened_at), reverse=True)
        log.debug("past incidents looked up", extra={"rule_id": rule_id, "found": len(states)})
        return states[:limit]
