"""Gaps in `seq`: each subject's events are numbered 1, 2, 3 ... by the edge. Both lanes together should deliver
every number; one that neither lane brought within the grace time is a lost event.

The live stream carries direct events only, so it skips the Kafka-only ones (call.missed, call.dtmf_sent, ...):
those numbers are missing for a moment, until the Kafka lane fills them. Only what is still missing after
`grace_s` counts as lost.

The edge numbers from 1 again after a restart: seq 1 with a newer time than the subject's last event starts the
subject over. An older event (Kafka replaying its history) never does.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime

MAX_GAP = 100  # a jump bigger than this is not counted number by number (a restart we could not tell apart)


@dataclass
class _Subject:
    high: int
    last_time: datetime
    missing: dict[int, float] = field(default_factory=dict)  # seq -> when it was first missed (monotonic)


class SeqTracker:
    def __init__(self, grace_s: float = 30.0, max_subjects: int = 2000) -> None:
        self.grace_s, self.max_subjects = grace_s, max_subjects
        self._subjects: OrderedDict[str, _Subject] = OrderedDict()

    def observe(self, subject: str, seq: int, time: datetime, now: float) -> None:
        s = self._subjects.get(subject)
        if s is None:  # first look at this subject: whatever came before is history, not a gap
            self._subjects[subject] = _Subject(seq, time)
            self._trim()
            return
        self._subjects.move_to_end(subject)
        if seq > s.high:
            if seq - s.high <= MAX_GAP:
                s.missing.update(dict.fromkeys(range(s.high + 1, seq), now))
            s.high, s.last_time = seq, max(s.last_time, time)
        elif seq in s.missing:
            del s.missing[seq]
        elif seq == 1 and time > s.last_time:  # the edge restarted and numbers from 1 again
            self._subjects[subject] = _Subject(1, time)

    def sweep(self, now: float) -> int:
        """Missing seqs past the grace time: forgotten and returned as lost."""
        lost = 0
        for s in self._subjects.values():
            old = [q for q, t in s.missing.items() if now - t >= self.grace_s]
            for q in old:
                del s.missing[q]
            lost += len(old)
        return lost

    @property
    def open(self) -> int:
        return sum(len(s.missing) for s in self._subjects.values())

    def _trim(self) -> None:
        while len(self._subjects) > self.max_subjects:
            self._subjects.popitem(last=False)
