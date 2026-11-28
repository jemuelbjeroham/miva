"""In-process event types for the voice pipeline (hot path: plain slotted dataclasses, not Pydantic).
Anything that leaves the process is converted to a `miva_contracts` model."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from miva_contracts import KeyframeRef, Utterance

MIX = "mix"  # source id of the mixed meeting audio


@dataclass(slots=True, frozen=True)
class AudioChunk:
    source_id: str  # "mix" or a per-track id
    pcm: bytes  # int16 little-endian mono
    sample_rate: int
    ts: datetime  # capture time of the first sample

    @property
    def duration_s(self) -> float:
        return len(self.pcm) / 2 / self.sample_rate


@dataclass(slots=True, frozen=True)
class Participant:
    participant_id: str
    name: str
    email: str | None = None
    is_self: bool = False
    presenting: bool = False


@dataclass(slots=True, frozen=True)
class RosterSnapshot:
    ts: datetime
    participants: tuple[Participant, ...]


@dataclass(slots=True, frozen=True)
class ActiveSpeakers:
    """Who the Meet UI shows as speaking at `ts` (bot excluded)."""

    ts: datetime
    participant_ids: frozenset[str]


@dataclass(slots=True, frozen=True)
class ShareState:
    ts: datetime
    active: bool
    presenter: str | None = None


@dataclass(slots=True, frozen=True)
class PartialTranscript:
    """Interim text for the current speech segment. Used for early wake-word detection only."""

    segment_id: str
    text: str
    ts: datetime


@dataclass(slots=True, frozen=True)
class UtteranceEvent:
    utterance: Utterance


@dataclass(slots=True, frozen=True)
class KeyframeSaved:
    ref: KeyframeRef


@dataclass(slots=True)
class SpeechSegment:
    segment_id: str
    source_id: str
    start: datetime
    end: datetime | None = None
    pcm: bytearray = field(default_factory=bytearray)
