"""Who did it: the desk notes what MIVA asked the phone to do (dial, answer, hang up, disconnect), so when the
change shows up on D-Bus the tracker can say `initiated_by: miva` / `answered_by: miva` / `hung_up_by_miva`.
Notes expire: a change nobody asked for in time is the handset's or the other side's.

CallRegistry gives each call a MIVA id that is unique across calls (the phone reuses call1, call2, ...)."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable


def number_key(number: str | None) -> str:
    digits = "".join(ch for ch in (number or "") if ch.isdigit())
    return digits[-10:]


class Intents:
    def __init__(self, ttl_s: float = 30.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s, self.clock = ttl_s, clock
        self._notes: list[tuple[str, str, float]] = []

    def mark(self, kind: str, key: str = "*") -> None:
        self._notes.append((kind, key, self.clock()))

    def take(self, kind: str, key: str = "*") -> bool:
        """Consume a matching note (same kind; the same key, or a note for any key)."""
        now = self.clock()
        self._notes = [n for n in self._notes if now - n[2] <= self.ttl_s]
        for i, (k, nk, _) in enumerate(self._notes):
            if k == kind and (nk == key or nk == "*" or key == "*"):
                del self._notes[i]
                return True
        return False


class CallRegistry:
    def __init__(self, new_id: Callable[[], str] | None = None) -> None:
        self._new = new_id or (lambda: "c-" + uuid.uuid4().hex[:12])
        self._ids: dict[str, str] = {}

    def assign(self, line: str) -> str:
        if line not in self._ids:
            self._ids[line] = self._new()
        return self._ids[line]

    def get(self, line: str) -> str | None:
        return self._ids.get(line)

    def release(self, line: str) -> None:
        self._ids.pop(line, None)
