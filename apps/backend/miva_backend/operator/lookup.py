"""Open incidents on a channel (newest first). Shared read helper for the operator desk components."""

from __future__ import annotations

from miva_contracts import IncidentStatus
from miva_contracts.incident import IncidentState

from ..state.store import StateStore


async def open_incidents(store: StateStore, channel: str, scan: int = 200) -> list[IncidentState]:
    found = [s for s in await store.list_recent(scan) if s.channel == channel and s.status != IncidentStatus.CLOSED]
    return sorted(found, key=lambda s: s.opened_at, reverse=True)
