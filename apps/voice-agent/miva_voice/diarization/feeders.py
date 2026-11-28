"""Bus -> diarization state workers (each runs as its own parallel task)."""

from __future__ import annotations

from ..audio.pcm import to_float
from ..audio.vad import Vad
from ..core.bus import Subscription
from ..core.events import ActiveSpeakers, AudioChunk, RosterSnapshot
from .roster import RosterState
from .timeline import IntervalTimeline


async def feed_active_speakers(sub: Subscription[ActiveSpeakers], timeline: IntervalTimeline) -> None:
    async for snap in sub:
        timeline.observe(snap.ts, snap.participant_ids)


async def feed_roster(sub: Subscription[RosterSnapshot], roster: RosterState) -> None:
    async for snap in sub:
        roster.update(snap)


class TrackActivityMonitor:
    """Per remote audio track: is it carrying speech right now? Feeds the track timeline used for overlap."""

    def __init__(self, sub: Subscription[AudioChunk], timeline: IntervalTimeline, vad: Vad) -> None:
        self.sub, self.timeline, self.vad = sub, timeline, vad
        self._active: set[str] = set()

    async def run(self) -> None:
        async for c in self.sub:
            speech = self.vad.is_speech(to_float(c.pcm))
            changed = (c.source_id in self._active) != speech
            if changed:
                (self._active.add if speech else self._active.discard)(c.source_id)
                self.timeline.observe(c.ts, frozenset(self._active))
