"""The Kafka relay: the outbox's records produced to Kafka, in order, from where it left off.

    publisher ──append──▶ outbox (JSONL, owner-only) ──on_append──▶ relay ──produce──▶ Kafka (compose, on the Mac)

The outbox is the buffer: while Kafka is down (the Mac asleep, compose stopped) events keep landing there and the
phone carries on; the relay retries with backoff and then catches up. Its position per topic (the last outbox
offset Kafka acknowledged) is kept in `relay.json` next to the outbox, so a restart resumes rather than resends.

Delivery is at least once: a batch that failed half way is produced again, so Kafka may hold a record twice. The
listener drops the second copy by the CloudEvent id.

New records reach the relay in memory (`offer`); after a restart, or when more than `pending_max` piled up, it
reads the outbox files instead (`KafkaOutbox.scan`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from miva_contracts.events import KafkaRecord
from miva_observability import get_logger

from .publisher import KafkaOutbox

log = get_logger(__name__)


class RecordProducer(Protocol):
    async def start(self) -> None: ...
    async def send(self, records: list[KafkaRecord]) -> None: ...  # returns once Kafka acknowledged every one
    async def stop(self) -> None: ...


@dataclass
class RelayStatus:
    connected: bool = False
    sent: int = 0  # records Kafka acknowledged since start
    positions: dict[str, int] = field(default_factory=dict)  # topic -> last acknowledged outbox offset
    pending: int = 0
    last_error: str | None = None
    last_sent_at: float | None = None  # wall clock


class KafkaRelay:
    def __init__(
        self,
        outbox: KafkaOutbox,
        producer: Callable[[], RecordProducer],
        topics: list[str],
        state_path: Path,
        *,
        batch: int = 200,
        pending_max: int = 10_000,
        backoff_max_s: float = 30.0,
        idle_s: float = 5.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.outbox, self.new_producer, self.topics, self.state_path = outbox, producer, topics, state_path
        self.batch, self.pending_max, self.backoff_max_s, self.idle_s = batch, pending_max, backoff_max_s, idle_s
        self.sleep = sleep
        self.status = RelayStatus(positions=self._load())
        self._pending: dict[str, deque[KafkaRecord]] = {t: deque() for t in topics}
        self._rescan: dict[str, bool] = dict.fromkeys(topics, True)  # catch up from the files first
        self._wake = asyncio.Event()
        self._producer: RecordProducer | None = None

    # ---- position ------------------------------------------------------------------------------------------------
    def _load(self) -> dict[str, int]:
        positions = dict.fromkeys(self.topics, -1)
        try:
            saved = json.loads(self.state_path.read_text())
            positions |= {t: int(saved[t]) for t in self.topics if t in saved}
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, KeyError):
            log.warning("relay position unreadable: starting from the outbox's first record")
        for t in self.topics:  # the outbox was reset (deleted): its offsets start again from 0
            if positions[t] > (newest := self.outbox.last_offset(t)):
                log.warning("relay position is past the outbox: starting again", extra={"topic": t, "outbox": newest})
                positions[t] = -1
        return positions

    def _save(self) -> None:
        self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(self.status.positions))
        tmp.replace(self.state_path)

    # ---- intake --------------------------------------------------------------------------------------------------
    def offer(self, rec: KafkaRecord) -> None:
        """A record was just written to the outbox (KafkaOutbox.on_append)."""
        q = self._pending.get(rec.topic)
        if q is None:
            return
        if len(q) >= self.pending_max:  # Kafka has been away a while: read the files when it is back
            q.clear()
            self._rescan[rec.topic] = True
        elif not self._rescan[rec.topic]:
            q.append(rec)
        self.status.pending = sum(len(x) for x in self._pending.values())
        self._wake.set()

    async def _catch_up(self, topic: str) -> None:
        self._rescan[topic] = False  # records appended while the files are read are queued by `offer`
        q = self._pending[topic]
        q.clear()
        pos = self.status.positions[topic]
        found = await asyncio.to_thread(self.outbox.scan, topic, pos, self.pending_max)
        if len(found) >= self.pending_max:  # more than fits: send these, then read again
            self._rescan[topic] = True
            q.clear()
            q.extend(found)
        else:
            last = found[-1].offset if found else pos
            arrived = [r for r in q if r.offset > last]
            q.clear()
            q.extend([*found, *arrived])
        if found:
            log.info("relay catching up from the outbox", extra={"topic": topic, "records": len(found), "after": pos})

    # ---- loop ----------------------------------------------------------------------------------------------------
    async def _round(self, producer: RecordProducer) -> bool:
        """Produce one batch per topic. True if anything was sent."""
        worked = False
        for topic in self.topics:
            if self._rescan[topic] and not self._pending[topic]:
                await self._catch_up(topic)
            q, pos = self._pending[topic], self.status.positions[topic]
            while q and q[0].offset <= pos:  # already acknowledged (sent again after a failure, or read twice)
                q.popleft()
            batch = [q[i] for i in range(min(self.batch, len(q)))]
            if not batch:
                continue
            await producer.send(batch)
            for _ in batch:
                q.popleft()
            self.status.positions[topic] = batch[-1].offset
            self.status.sent += len(batch)
            self.status.last_sent_at = time.time()
            await asyncio.to_thread(self._save)
            log.info("relayed to Kafka", extra={"topic": topic, "records": len(batch), "offset": batch[-1].offset})
            worked = True
        self.status.pending = sum(len(x) for x in self._pending.values())
        return worked

    async def run(self) -> None:
        backoff = 1.0
        try:
            while True:
                try:
                    if self._producer is None:
                        self._producer = self.new_producer()
                        await self._producer.start()
                        self.status.connected, self.status.last_error, backoff = True, None, 1.0
                        log.info("relay connected to Kafka")
                    if not await self._round(self._producer):
                        self._wake.clear()
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(self._wake.wait(), self.idle_s)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - Kafka away or refusing: keep the outbox, retry later
                    self.status.connected, self.status.last_error = False, f"{type(e).__name__}: {e}"[:200]
                    err = self.status.last_error
                    log.warning("relay cannot reach Kafka; retrying", extra={"retry_s": backoff, "error": err})
                    await self._drop_producer()
                    await self.sleep(backoff)
                    backoff = min(backoff * 2, self.backoff_max_s)
        finally:
            await self._drop_producer()

    async def _drop_producer(self) -> None:
        p, self._producer = self._producer, None
        if p is not None:
            with contextlib.suppress(Exception):
                await p.stop()
