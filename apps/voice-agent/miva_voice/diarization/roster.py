"""Latest Meet roster, kept current from RosterSnapshot events."""

from __future__ import annotations

from ..core.events import Participant, RosterSnapshot


class RosterState:
    def __init__(self) -> None:
        self._by_id: dict[str, Participant] = {}

    def update(self, snap: RosterSnapshot) -> None:
        self._by_id = {p.participant_id: p for p in snap.participants}

    def get(self, participant_id: str) -> Participant | None:
        return self._by_id.get(participant_id)

    @property
    def participants(self) -> list[Participant]:
        return list(self._by_id.values())

    @property
    def presenter(self) -> Participant | None:
        return next((p for p in self._by_id.values() if p.presenting), None)
