"""The watcher: takes a snapshot of the phone whenever D-Bus says something changed (and every `poll_s` as a
safety net), lets the tracker diff it, and publishes what happened.

Wake-ups come from D-Bus signals (application.py subscribes: PipeWire Telephony on the session bus, BlueZ device
changes on the system bus) through `wake()`. Several signals in a burst become one snapshot.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from miva_observability import get_logger

from ..interfaces import Bluetooth, Telephony
from .publisher import EventPublisher
from .tracker import CallTracker, Snapshot

log = get_logger(__name__)


class EventWatcher:
    def __init__(
        self,
        telephony: Telephony,
        bluetooth: Bluetooth,
        tracker: CallTracker,
        publisher: EventPublisher,
        *,
        poll_s: float = 2.0,
        debounce_s: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.tel, self.bt, self.tracker, self.pub = telephony, bluetooth, tracker, publisher
        self.poll_s, self.debounce_s, self.clock = poll_s, debounce_s, clock
        self._wake = asyncio.Event()
        self.snapshots = 0
        self.errors = 0

    def wake(self) -> None:
        self._wake.set()

    async def snapshot(self) -> Snapshot:
        gw = await self.tel.gateway()
        phone = await self.bt.phone()
        state, codec = await self.tel.transport()
        calls = tuple(await self.tel.calls()) if gw is not None else ()
        return Snapshot(
            phone_up=gw is not None,
            phone_name=phone.name if phone else None,
            phone_address=phone.address if phone else None,
            transport=state,
            codec=codec,
            calls=calls,
        )

    async def step(self) -> int:
        """One snapshot -> diff -> publish. Returns how many events it published."""
        snap = await self.snapshot()
        self.snapshots += 1
        events = self.tracker.update(snap, self.clock())
        for name, call_id, data in events:
            await self.pub.emit(name, data, call_id=call_id)
        return len(events)

    async def run(self) -> None:
        log.info("event watcher started", extra={"poll_s": self.poll_s})
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - D-Bus hiccups must not stop the watcher
                self.errors += 1
                log.warning("event watcher step failed", exc_info=True)
            try:
                await asyncio.wait_for(self._wake.wait(), self.poll_s)
                await asyncio.sleep(self.debounce_s)  # let a burst of signals settle
            except TimeoutError:
                pass
            self._wake.clear()
