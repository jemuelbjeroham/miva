"""The publisher: wrap each event in a CloudEvents envelope and hand it to its sinks.

- DirectStream: the live stream (GET /events, SSE) for `direct` events, plus a ring of every recent event
  (GET /events/recent, and replay after a reconnect by Last-Event-ID). A client that falls too far behind is cut
  off rather than slowing the phone; it reconnects and replays.
- KafkaOutbox: every event as a Kafka record (structured mode: value = the CloudEvent as JSON, header
  content-type: application/cloudevents+json, key = call_id or the subject) appended to one JSONL file per topic,
  each with its offset. The relay (relay.py) produces them to Kafka unchanged and resumes from an offset.

The data of each event is validated against its catalogue model before it is published.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

from miva_contracts.events import CATALOGUE, DATA_MODELS, CloudEvent, KafkaRecord, event_name, event_type
from miva_observability import get_logger

log = get_logger(__name__)


class DirectStream:
    def __init__(self, replay: int = 1000, queue_size: int = 256) -> None:
        self.recent: deque[CloudEvent] = deque(maxlen=replay)
        self.queue_size = queue_size
        self._subs: set[asyncio.Queue[CloudEvent | None]] = set()
        self.dropped_subscribers = 0

    def publish(self, ev: CloudEvent, direct: bool) -> None:
        self.recent.append(ev)
        if not direct:
            return
        for q in list(self._subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # too slow: cut it off (it can reconnect and replay)
                self._subs.discard(q)
                self.dropped_subscribers += 1
                while not q.empty():  # make room for the end-of-stream marker
                    q.get_nowait()
                q.put_nowait(None)
                log.warning("live stream subscriber dropped: too far behind")

    def replay_after(self, last_id: str | None) -> list[CloudEvent]:
        """Direct events after `last_id` (all kept ones if it is unknown or None)."""
        direct = [e for e in self.recent if CATALOGUE[event_name(e.type)].direct]
        ids = [e.id for e in direct]
        if last_id and last_id in ids:
            return direct[ids.index(last_id) + 1 :]
        return [] if last_id is None else direct

    def open(self, last_id: str | None = None) -> tuple[list[CloudEvent], asyncio.Queue[CloudEvent | None]]:
        """A live subscription: the events to replay first, and the queue new ones arrive on (None = cut off)."""
        q: asyncio.Queue[CloudEvent | None] = asyncio.Queue(self.queue_size)
        self._subs.add(q)
        return self.replay_after(last_id), q

    def close(self, q: asyncio.Queue[CloudEvent | None]) -> None:
        self._subs.discard(q)

    async def subscribe(self, last_id: str | None = None) -> AsyncIterator[CloudEvent]:
        replay, q = self.open(last_id)
        try:
            for ev in replay:
                yield ev
            while (ev := await q.get()) is not None:
                yield ev
        finally:
            self.close(q)

    @property
    def subscribers(self) -> int:
        return len(self._subs)


class KafkaOutbox:
    def __init__(self, directory: Path, max_bytes: int = 20 * 1024 * 1024, keep: int = 5) -> None:
        self.dir, self.max_bytes, self.keep = directory, max_bytes, keep
        self._offsets: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[KafkaRecord], None]] = []

    def path(self, topic: str) -> Path:
        return self.dir / f"{topic}.jsonl"

    def files(self, topic: str) -> list[Path]:
        """The topic's files, oldest first (rotated .jsonl.N ... .jsonl.1, then the current one)."""
        p = self.path(topic)
        rotated = [p.with_suffix(f".jsonl.{i}") for i in range(self.keep + 1, 0, -1)]
        return [f for f in [*rotated, p] if f.exists()]

    def on_append(self, listener: Callable[[KafkaRecord], None]) -> None:
        """`listener(record)` after each record is written (the relay's wake-up)."""
        self._listeners.append(listener)

    @staticmethod
    def _last_offset(p: Path) -> int | None:
        if not p.exists() or not p.stat().st_size:
            return None
        with p.open("rb") as f:
            f.seek(max(0, p.stat().st_size - 65536))
            tail = f.read().splitlines()
        for line in reversed(tail):
            try:
                return int(json.loads(line)["offset"])
            except (ValueError, KeyError):
                continue
        return None

    def last_offset(self, topic: str) -> int:
        """The newest record's offset (-1: none yet); the current file, else the newest rotated one."""
        if topic in self._offsets:
            return self._offsets[topic]
        for f in reversed(self.files(topic)):
            if (last := self._last_offset(f)) is not None:
                return last
        return -1

    def _next_offset(self, topic: str) -> int:
        self._offsets[topic] = self.last_offset(topic) + 1
        return self._offsets[topic]

    def _append(self, topic: str, key: str, ev: CloudEvent) -> KafkaRecord:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        p = self.path(topic)
        if p.exists() and p.stat().st_size >= self.max_bytes:
            for i in range(self.keep - 1, 0, -1):
                older = p.with_suffix(f".jsonl.{i}")
                if older.exists():
                    older.replace(p.with_suffix(f".jsonl.{i + 1}"))
            p.replace(p.with_suffix(".jsonl.1"))
            p.with_suffix(f".jsonl.{self.keep + 1}").unlink(missing_ok=True)
        rec = KafkaRecord(topic=topic, key=key, value=ev, offset=self._next_offset(topic),
                          timestamp_ms=int(ev.time.timestamp() * 1000))  # fmt: skip
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)  # events carry phone numbers: owner-only
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(rec.model_dump_json() + "\n")
        return rec

    async def append(self, topic: str, key: str, ev: CloudEvent) -> KafkaRecord:
        async with self._lock:
            rec = await asyncio.to_thread(self._append, topic, key, ev)
        for listener in self._listeners:
            listener(rec)
        return rec

    def scan(self, topic: str, after: int, limit: int) -> list[KafkaRecord]:
        """Up to `limit` records with an offset above `after`, oldest first, across the rotated files (blocking:
        call it in a thread). A line that does not parse is skipped and logged."""
        out: list[KafkaRecord] = []
        for f in self.files(topic):
            if (last := self._last_offset(f)) is not None and last <= after:
                continue  # the whole file was sent already
            with f.open(encoding="utf-8") as fh:
                for line in fh:
                    try:
                        rec = KafkaRecord.model_validate_json(line)
                    except ValueError:
                        log.warning("outbox line skipped: not a Kafka record", extra={"file": f.name})
                        continue
                    if rec.offset > after:
                        out.append(rec)
                        if len(out) >= limit:
                            return out
        return out

    def read(self, topic: str, offset: int = 0, limit: int = 100) -> list[KafkaRecord]:
        """Records from `offset` on in the current file (what a relay or a test would read)."""
        p = self.path(topic)
        if not p.exists():
            return []
        out = []
        with p.open(encoding="utf-8") as f:
            for line in f:
                rec = KafkaRecord.model_validate_json(line)
                if rec.offset >= offset:
                    out.append(rec)
                    if len(out) >= limit:
                        break
        return out


class EventPublisher:
    def __init__(
        self,
        direct: DirectStream,
        outbox: KafkaOutbox | None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    ) -> None:
        self.direct, self.outbox, self.clock, self.new_id = direct, outbox, clock, new_id
        self._seq: dict[str, int] = {}
        self.published = 0
        self.started = time.monotonic()

    async def emit(
        self, name: str, data: dict, *, call_id: str | None = None, subject: str | None = None
    ) -> CloudEvent:
        spec = CATALOGUE.get(name)
        if spec is None:
            raise ValueError(f"{name} is not in the event catalogue")
        model = DATA_MODELS.get(name)
        payload = model.model_validate(data).model_dump(mode="json") if model else data
        subj = f"call/{call_id}" if call_id else (subject or name.split(".", 1)[0])
        self._seq[subj] = self._seq.get(subj, 0) + 1
        ev = CloudEvent(id=self.new_id(), source=spec.source, type=event_type(name), subject=subj,
                        time=self.clock(), seq=self._seq[subj], data=payload)  # fmt: skip
        self.direct.publish(ev, spec.direct)
        if self.outbox is not None:
            try:
                await self.outbox.append(spec.topic, call_id or subj, ev)
            except OSError:
                log.exception("event not written to the outbox", extra={"type": ev.type})
        self.published += 1
        log.info("event", extra={"type": ev.type, "subject": subj, "seq": ev.seq})
        return ev
