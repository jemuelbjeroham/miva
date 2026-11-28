"""Live speaker attribution for a speech segment [t0, t1].

Inputs: the Meet active-speaker timeline (who the UI highlighted) and, when available, the per-track audio
activity timeline (how many remote audio streams were active). Output: one Speaker or Speaker.unknown().

Rules (deterministic, conservative):
- nobody highlighted for >= min_coverage of the segment            -> unknown
- two people highlighted, second one >= overlap_ratio of the segment -> unknown, overlap
- two+ audio tracks active together for >= overlap_min_s           -> unknown, overlap
- otherwise the single highlighted participant, via IdentityResolver
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from miva_contracts import Speaker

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
            return Attribution(Speaker.unknown(), False, ranked[0][1] / dur if ranked else 0.0, "no active speaker")
        if len(ranked) > 1 and ranked[1][1] / dur >= self.overlap_ratio:
            return Attribution(Speaker.unknown(), True, ranked[0][1] / dur, "several people highlighted")
        if self.tracks is not None and self.tracks.concurrent_s(t0, t1) >= self.overlap_min_s:
            return Attribution(Speaker.unknown(), True, ranked[0][1] / dur, "concurrent audio tracks")
        pid, secs = ranked[0]
        p = self.roster.get(pid)
        if p is None:
            return Attribution(Speaker.unknown(), False, secs / dur, "highlighted participant not on roster")
        return Attribution(self.resolver.from_participant(p), False, secs / dur, "single active speaker")

    def _is_self(self, pid: str) -> bool:
        p = self.roster.get(pid)
        return bool(p and p.is_self)
