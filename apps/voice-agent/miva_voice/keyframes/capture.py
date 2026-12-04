"""Keyframe capture worker: poll the presentation tile, track share start/stop, detect + store keyframes.
pHash runs in the thread pool so it never blocks the audio pipeline."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import Executor

from ..core.bus import EventBus
from ..core.clock import Clock
from ..core.events import KeyframeSaved, ShareState
from ..core.pagegone import page_gone
from ..core.topics import KEYFRAME, SHARE
from .detector import ChangeDetector, signature
from .sources import FrameSource
from .store import KeyframeStore

log = logging.getLogger(__name__)


class KeyframeCapture:
    def __init__(
        self,
        source: FrameSource,
        detector: ChangeDetector,
        store: KeyframeStore,
        bus: EventBus,
        clock: Clock,
        executor: Executor,
        *,
        poll_interval_s: float = 0.5,
        incident_id: str | None = None,
    ) -> None:
        self.source, self.detector, self.store, self.bus = source, detector, store, bus
        self.clock, self.executor, self.poll, self.incident_id = clock, executor, poll_interval_s, incident_id
        self.sharing = False

    async def step(self) -> None:
        frame = await self.source.grab()
        if frame is None:
            if self.sharing:
                self.sharing = False
                self.detector.reset()
                self.bus.publish(SHARE, ShareState(self.clock.now(), False))
            return
        if not self.sharing:
            self.sharing = True
            self.bus.publish(SHARE, ShareState(frame.ts, True, frame.presenter))
        sig = await asyncio.get_running_loop().run_in_executor(self.executor, signature, frame.image)
        d = self.detector.observe(frame, self.clock.monotonic(), sig)
        if d.save:
            ref = await asyncio.get_running_loop().run_in_executor(
                self.executor, self.store.save, frame, str(d.signature.hash), self.incident_id
            )
            self.bus.publish(KEYFRAME, KeyframeSaved(ref))
            log.info("keyframe saved", extra={"keyframe_id": ref.id, "reason": d.reason})

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if page_gone(e):
                    log.warning("keyframe capture stopped: the meeting page is closed")
                    return
                log.exception("keyframe capture step failed")
            await self.clock.sleep(self.poll)
