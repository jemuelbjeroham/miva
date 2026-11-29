"""Incident history (the database): Firestore in deployment. Redis holds the live state; the archive keeps every
incident after its agents finish, and again when it is closed (with its approved summary and closure).

"Have we seen this before?" is answered by incident knowledge (`learning/memory.py`), which only holds closed
incidents a person reviewed.
"""

from __future__ import annotations

from typing import Any, Protocol

from miva_contracts.incident import IncidentState
from miva_observability import get_logger

log = get_logger(__name__)


class IncidentArchive(Protocol):
    async def save(self, state: IncidentState) -> None: ...


def _rule(state: IncidentState) -> str | None:
    return state.detection.rule_id if state.detection else None


class NullArchive:
    async def save(self, state: IncidentState) -> None:
        return None


class MemoryArchive:
    def __init__(self) -> None:
        self.saved: dict[str, IncidentState] = {}

    async def save(self, state: IncidentState) -> None:
        self.saved[state.incident_id] = state.model_copy(deep=True)
        log.info("incident archived (memory)", extra={"incident_id": state.incident_id, "version": state.version})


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
                "status": state.status.value,
                "closed_at": state.closure.closed_at if state.closure else None,
                "learned": bool(state.closure and state.closure.learned),
                "state": state.model_dump(mode="json"),
            }
        )
        log.info("incident archived (firestore)", extra={"incident_id": state.incident_id, "version": state.version})
