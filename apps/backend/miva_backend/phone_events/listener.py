"""The phone events listener: both lanes into one feed, each event once.

    edge live stream (SSE, direct events) ──▶ DirectLane ─┐
                                                          ├─▶ PhoneListener.handle ──▶ store (Redis) ──▶ backend
    Kafka miva.call-events (every event) ───▶ KafkaLane ──┘     first copy: recorded       GET /phone/events
                                                                second copy: lane noted    WS  /phone/events/stream

The first copy of an event (by its CloudEvent id) is recorded, whichever lane brought it; the second only adds its
lane. `seq` per subject is watched for gaps (gaps.py). The status of both lanes and the counts are written every
`heartbeat_s` and with each event.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from datetime import UTC, datetime

from miva_contracts.console import LaneStatus, PhoneEventFrame, PhoneEventItem, PhoneLane, PhoneListenerStats
from miva_contracts.events import CloudEvent, event_name
from miva_observability import get_logger

from .gaps import SeqTracker
from .lanes import Lane
from .store import PhoneEventStore

log = get_logger(__name__)


class PhoneListener:
    def __init__(
        self,
        store: PhoneEventStore,
        lanes: list[Lane],
        *,
        dedup_ttl_s: int = 7 * 24 * 3600,
        gap_grace_s: float = 30.0,
        heartbeat_s: float = 5.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store, self.lanes, self.dedup_ttl_s, self.heartbeat_s = store, lanes, dedup_ttl_s, heartbeat_s
        self.clock, self.monotonic = clock, monotonic
        self.gaps = SeqTracker(gap_grace_s)
        now = clock()
        self.status: dict[PhoneLane, LaneStatus] = {"direct": "off", "kafka": "off"}
        self.stats = PhoneListenerStats(started_at=now, updated_at=now, direct="off", kafka="off")
        self._lock = asyncio.Lock()  # one event at a time: the counts and the gap tracker are not shared state
        self._tasks: list[asyncio.Task] = []

    # ---- one event ------------------------------------------------------------------------------------------------
    async def handle(self, ev: CloudEvent, lane: PhoneLane) -> bool:
        """True if this was the first copy (recorded); False if the other lane had brought it already."""
        async with self._lock:
            if not await self.store.first_seen(ev.id, lane, self.dedup_ttl_s):
                self.stats.duplicates += 1
                if await self.store.add_lane(ev.id, lane):
                    await self.store.publish(PhoneEventFrame(type="lane", event_id=ev.id, via=lane,
                                                             stats=self._snapshot()))  # fmt: skip
                return False
            now = self.clock()
            self.gaps.observe(ev.subject, ev.seq, ev.time, self.monotonic())
            if lane == "direct":
                self.stats.direct_events += 1
            else:
                self.stats.kafka_events += 1
            self.stats.last_event_at = now
            latency = int((now - ev.time).total_seconds() * 1000)
            item = PhoneEventItem(event=ev, lanes=[lane], received_at=now, latency_ms=latency)
            await self.store.append(item)
            await self.store.publish(PhoneEventFrame(type="event", item=item, stats=self._snapshot()))
            log.info("phone event", extra={"type": event_name(ev.type), "subject": ev.subject, "seq": ev.seq,
                                           "lane": lane, "latency_ms": latency})  # fmt: skip
            return True

    def lane_status(self, lane: PhoneLane, status: LaneStatus) -> None:
        if self.status[lane] != status:
            log.info("lane status", extra={"lane": lane, "status": status})
        self.status[lane] = status

    def _snapshot(self) -> PhoneListenerStats:
        if lost := self.gaps.sweep(self.monotonic()):
            self.stats.gaps_lost += lost
            log.warning("phone events lost: neither lane delivered them", extra={"lost": lost})
        return self.stats.model_copy(update={"updated_at": self.clock(), "direct": self.status["direct"],
                                             "kafka": self.status["kafka"], "gaps_open": self.gaps.open})  # fmt: skip

    async def current(self) -> PhoneListenerStats:
        async with self._lock:
            return self._snapshot()

    async def beat(self) -> PhoneListenerStats:
        """Write the status (and tell the consoles)."""
        snap = await self.current()
        await self.store.put_stats(snap)
        await self.store.publish(PhoneEventFrame(type="stats", stats=snap))
        return snap

    # ---- running --------------------------------------------------------------------------------------------------
    async def _lane(self, lane: Lane) -> None:
        name: PhoneLane = lane.name  # type: ignore[assignment]

        async def on_event(ev: CloudEvent) -> None:
            await self.handle(ev, name)

        await lane.run(on_event, lambda s: self.lane_status(name, s))

    async def _heartbeat(self) -> None:
        while True:
            try:
                await self.beat()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - Redis away for a moment: the next beat tries again
                log.warning("listener status not written", exc_info=True)
            await asyncio.sleep(self.heartbeat_s)

    async def start(self) -> None:
        for lane in self.lanes:
            self.lane_status(lane.name, "connecting")  # type: ignore[arg-type]
            self._tasks.append(asyncio.create_task(self._lane(lane), name=f"lane-{lane.name}"))
        self._tasks.append(asyncio.create_task(self._heartbeat(), name="listener-heartbeat"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()

    @property
    def healthy(self) -> bool:
        """At least one lane is live (or nothing is configured to be)."""
        on = [s for s in self.status.values() if s != "off"]
        return not on or "live" in on
