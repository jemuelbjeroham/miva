"""Turns a source identity (console seat, Meet participant) into a `Speaker` with a trust level.

Identity comes from the source, never from the voice. Trust rules:
- console seat (signed-in)                                   -> HIGH
- Meet participant, email on roster                          -> MEDIUM
- Meet participant, unique name match, domain-restricted call -> MEDIUM
- Meet participant, name match in an open call / no match     -> LOW (role kept for display, cannot approve)
"""

from __future__ import annotations

from miva_contracts import Speaker, SpeakerTrust

from ..core.events import Participant
from .directory import PeopleDirectory


class IdentityResolver:
    def __init__(self, directory: PeopleDirectory, *, meeting_domain_restricted: bool = False) -> None:
        self.directory = directory
        self.domain_restricted = meeting_domain_restricted

    def from_participant(self, p: Participant) -> Speaker:
        person = self.directory.by_email(p.email) if p.email else None
        if person is not None:
            return Speaker(
                speaker_id=f"meet:{p.participant_id}",
                display_name=person.display_name,
                role=person.role,
                email=person.email,
                trust=SpeakerTrust.MEDIUM,
            )
        person = self.directory.by_name(p.name)
        if person is not None:
            trust = SpeakerTrust.MEDIUM if self.domain_restricted else SpeakerTrust.LOW
            return Speaker(
                speaker_id=f"meet:{p.participant_id}",
                display_name=person.display_name,
                role=person.role,
                email=person.email if self.domain_restricted else None,
                trust=trust,
            )
        return Speaker(speaker_id=f"meet:{p.participant_id}", display_name=p.name, trust=SpeakerTrust.LOW)

    def from_console_seat(self, seat_id: str, email: str) -> Speaker:
        person = self.directory.by_email(email)
        if person is None:
            return Speaker(speaker_id=f"seat:{seat_id}", display_name=email, trust=SpeakerTrust.LOW)
        return Speaker(
            speaker_id=f"seat:{seat_id}",
            display_name=person.display_name,
            role=person.role,
            email=person.email,
            trust=SpeakerTrust.HIGH,
        )
