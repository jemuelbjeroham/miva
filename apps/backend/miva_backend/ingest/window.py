"""Per-channel sliding window of log events and health samples: what the rule engine looks at.

Bounded in time (`window_s`) and size (`max_per_channel`). Also remembers the last event per (system, channel)
past the window, so heartbeat (absence) rules can tell "stopped reporting" from "never reported".
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from miva_contracts import HealthSample, LogEvent
from miva_observability import get_logger

log = get_logger(__name__)

GLOBAL = "_global"  # events with no channel


def utcnow() -> datetime:
    return datetime.now(UTC)


def health_to_event(sample: HealthSample) -> LogEvent:
    """Fold a health reading into the same shape as logs, so one rule engine covers both."""
    level = {"ok": "INFO", "degraded": "WARN"}.get(sample.status, "ERROR")
    return LogEvent(
        ts=sample.ts,
        system=sample.system,
        channel=sample.channel,
        side=sample.side,
        level=level,
        message=f"health {sample.status}",
        attrs={**sample.metrics, "health": sample.status},
    )


class EventWindow:
    def __init__(self, window_s: float, max_per_channel: int, clock: Callable[[], datetime] = utcnow) -> None:
        self.window = timedelta(seconds=window_s)
        self.max_per_channel = max_per_channel
        self.clock = clock
        self._events: dict[str, deque[LogEvent]] = {}
        self._last: dict[tuple[str, str, str | None], LogEvent] = {}
        self.overflow = 0  # events pushed out by the size cap before they aged out (window too small)

    def add(self, event: LogEvent) -> None:
        key = event.channel or GLOBAL
        q = self._events.setdefault(key, deque(maxlen=self.max_per_channel))
        if len(q) == self.max_per_channel and q[0].ts >= self.clock() - self.window:
            self.overflow += 1
            if self.overflow in (1, 100) or self.overflow % 10_000 == 0:
                log.warning(
                    "detector window full: oldest events dropped early",
                    extra={"channel": key, "max_per_channel": self.max_per_channel, "overflow": self.overflow},
                )
        q.append(event)
        self._last[(event.system, key, event.side.value if event.side else None)] = event
        self._prune(q)

    def _prune(self, q: deque[LogEvent]) -> None:
        cutoff = self.clock() - self.window
        while q and q[0].ts < cutoff:
            q.popleft()

    def events(self, channel: str | None, since_s: float | None = None) -> list[LogEvent]:
        q = self._events.get(channel or GLOBAL)
        if not q:
            return []
        self._prune(q)
        if since_s is None:
            return list(q)
        cutoff = self.clock() - timedelta(seconds=since_s)
        return [e for e in q if e.ts >= cutoff]

    def recent(self, channel: str | None, n: int) -> list[LogEvent]:
        return self.events(channel)[-n:]

    def channels(self) -> list[str | None]:
        return [None if c == GLOBAL else c for c in self._events]

    def last_events(self, system: str, channel: str | None) -> list[LogEvent]:
        """Last event from `system` on `channel`, one per side (A and B report separately)."""
        key = channel or GLOBAL
        return [e for (s, c, _side), e in self._last.items() if s == system and c == key]

    def all_events(self) -> list[LogEvent]:
        """Everything in the window, oldest first (rule dry-runs replay this)."""
        out = [e for c in list(self._events) for e in self.events(None if c == GLOBAL else c)]
        return sorted(out, key=lambda e: e.ts)
