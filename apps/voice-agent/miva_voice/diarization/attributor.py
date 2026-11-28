"""Live speaker attribution for a speech segment [t0, t1].

Inputs: the Meet active-speaker timeline (who the UI highlighted) and, when available, the per-track audio
activity timeline (how many remote audio streams were active). Output: one Speaker or Speaker.unknown().

Rules (deterministic, conservative):
- nobody highlighted for >= min_coverage of the segment            -> the sole remote participant if the
  roster has exactly one besides MIVA (trust capped at LOW: inferred, not observed), else unknown
- two people highlighted, second one >= overlap_ratio of the segment -> unknown, overlap
- two+ audio tracks active together for >= overlap_min_s           -> unknown, overlap
- otherwise the single highlighted participant, via IdentityResolver
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from miva_contracts import Speaker, SpeakerTrust

from ..core.events import Participant
from .identity import IdentityResolver
from .roster import RosterState
from .timeline import IntervalTimeline


@dataclass(frozen=True, slots=True)
class Attribution:
    speaker: Speaker
    overlap: bool
    coverage: float  # share of the segment the chosen speaker was highlighted (0..1)
    reason: str


class SpeakerAttributor:
    def __init__(
        self,
        speakers: IntervalTimeline,
        roster: RosterState,
        resolver: IdentityResolver,
        *,
        tracks: IntervalTimeline | None = None,
        min_coverage: float = 0.3,
        overlap_ratio: float = 0.25,
        overlap_min_s: float = 0.4,
    ) -> None:
        self.speakers, self.roster, self.resolver, self.tracks = speakers, roster, resolver, tracks
        self.min_coverage, self.overlap_ratio, self.overlap_min_s = min_coverage, overlap_ratio, overlap_min_s

    def attribute(self, t0: datetime, t1: datetime) -> Attribution:
        dur = max((t1 - t0).total_seconds(), 1e-3)
        ranked = sorted(self.speakers.activity(t0, t1).items(), key=lambda kv: kv[1], reverse=True)
        ranked = [(pid, s) for pid, s in ranked if not self._is_self(pid)]
        if not ranked or ranked[0][1] / dur < self.min_coverage:
            coverage = ranked[0][1] / dur if ranked else 0.0
            if (sole := self._sole_remote()) is not None and not self._tracks_overlap(t0, t1):
                # Only one other person is in the call, so remote speech can only be theirs (MIVA's own voice is
                # never in the tapped playout). Inferred, not observed: never more than LOW trust.
                speaker = self.resolver.from_participant(sole).model_copy(update={"trust": SpeakerTrust.LOW})
                return Attribution(speaker, False, coverage, "sole remote participant")
            return Attribution(Speaker.unknown(), False, coverage, "no active speaker")
        if len(ranked) > 1 and ranked[1][1] / dur >= self.overlap_ratio:
            return Attribution(Speaker.unknown(), True, ranked[0][1] / dur, "several people highlighted")
        if self._tracks_overlap(t0, t1):
            return Attribution(Speaker.unknown(), True, ranked[0][1] / dur, "concurrent audio tracks")
        pid, secs = ranked[0]
        p = self.roster.get(pid)
        if p is None:
            return Attribution(Speaker.unknown(), False, secs / dur, "highlighted participant not on roster")
        return Attribution(self.resolver.from_participant(p), False, secs / dur, "single active speaker")

    def _tracks_overlap(self, t0: datetime, t1: datetime) -> bool:
        return self.tracks is not None and self.tracks.concurrent_s(t0, t1) >= self.overlap_min_s

    def _sole_remote(self) -> Participant | None:
        others = [p for p in self.roster.participants if not p.is_self]
        return others[0] if len(others) == 1 else None

    def _is_self(self, pid: str) -> bool:
        p = self.roster.get(pid)
        return bool(p and p.is_self)
