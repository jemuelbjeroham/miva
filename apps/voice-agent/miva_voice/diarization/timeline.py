"""Interval timeline: who (or which audio track) was active when. Fed by periodic snapshots of the active set.

Used twice: Meet's active-speaker highlight (participant ids) and per-track audio activity (track ids)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(slots=True)
class Interval:
    key: str
    start: datetime
    end: datetime | None = None  # None = still active

    def overlap_s(self, t0: datetime, t1: datetime, now: datetime) -> float:
        end = self.end or now
        return max(0.0, (min(end, t1) - max(self.start, t0)).total_seconds())


class IntervalTimeline:
    def __init__(self, retention_s: float = 3600.0) -> None:
        self.retention = timedelta(seconds=retention_s)
        self._closed: list[Interval] = []
        self._open: dict[str, Interval] = {}
        self._last_ts: datetime | None = None

    def observe(self, ts: datetime, active: frozenset[str] | set[str]) -> None:
        for key in list(self._open):
            if key not in active:
                iv = self._open.pop(key)
                iv.end = ts
                self._closed.append(iv)
        for key in active:
            if key not in self._open:
                self._open[key] = Interval(key, ts)
        self._last_ts = ts
        self._prune(ts)

    def activity(self, t0: datetime, t1: datetime) -> dict[str, float]:
        """Seconds of activity per key within [t0, t1]."""
        now = self._last_ts or t1
        out: dict[str, float] = {}
        for iv in (*self._closed, *self._open.values()):
            s = iv.overlap_s(t0, t1, max(now, t1) if iv.end is None else now)
            if s > 0:
                out[iv.key] = out.get(iv.key, 0.0) + s
        return out

    def concurrent_s(self, t0: datetime, t1: datetime) -> float:
        """Seconds within [t0, t1] during which two or more keys were active at once."""
        now = self._last_ts or t1
        points: list[tuple[datetime, int]] = []
        for iv in (*self._closed, *self._open.values()):
            s, e = max(iv.start, t0), min(iv.end or max(now, t1), t1)
            if e > s:
                points += [(s, 1), (e, -1)]
        points.sort(key=lambda p: (p[0], p[1]))
        depth, total, prev = 0, 0.0, None
        for ts, d in points:
            if depth >= 2 and prev is not None:
                total += (ts - prev).total_seconds()
            depth += d
            prev = ts
        return total

    def intervals(self) -> list[Interval]:
        return sorted((*self._closed, *self._open.values()), key=lambda i: i.start)

    def _prune(self, now: datetime) -> None:
        cutoff = now - self.retention
        if self._closed and self._closed[0].end and self._closed[0].end < cutoff:
            self._closed = [iv for iv in self._closed if iv.end and iv.end >= cutoff]
