"""Transcript ledger: append-only, speaker-tagged utterances for one meeting session.

Everything in here is UNTRUSTED text. Consumers: wake detection, context assembly, keyframe tagging,
the UI (later via backend) and the scribe. A sink persists every final utterance (JSONL locally)."""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Protocol

from miva_contracts import Utterance

from ..core.bus import EventBus
from ..core.events import UtteranceEvent
from ..core.topics import UTTERANCE


class LedgerSink(Protocol):
    def write(self, u: Utterance) -> None: ...


class JsonlSink:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, u: Utterance) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(u.model_dump_json() + "\n")


class TranscriptLedger:
    def __init__(self, bus: EventBus, *, max_items: int = 5000, sinks: list[LedgerSink] | None = None) -> None:
        self.bus = bus
        self._items: deque[Utterance] = deque(maxlen=max_items)
        self.sinks = sinks or []

    def append(self, u: Utterance) -> None:
        self._items.append(u)
        for s in self.sinks:
            s.write(u)
        self.bus.publish(UTTERANCE, UtteranceEvent(u))

    def since(self, ts: datetime) -> list[Utterance]:
        return [u for u in self._items if (u.end_ts or u.ts) >= ts]

    def all(self) -> list[Utterance]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)
