"""The multiviewer as the backend sees it: every source's state (alarms, meters, stream), the wall layouts, a short
metric history per source, and fan-out to the operator consoles.

    simulator GET /multiviewer (layouts + sources) ─┐
    simulator WS /multiviewer/stream (every tick) ──┴▶ FeedState.update ─▶ history (lip-sync, loudness)
                                                                       └▶ subscribers (WS /operator/sources/stream)
`SimulatorMultiviewer` reconnects on its own; while it cannot reach the multiviewer the link reads "offline" and
the consoles keep the last picture. Alarm text from probes is UNTRUSTED (it is shown, never acted on).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

import httpx
import websockets
from miva_contracts.console import MetricSeries, MultiviewerLink, SourceState, SourceStreamFrame, WallLayout
from miva_contracts.estate import MultiviewerSnapshot
from miva_observability import get_logger

log = get_logger(__name__)

HISTORY_POINTS = 900  # 15 min at one point a second
LIVE_S, STALE_S = 5.0, 30.0


class MultiviewerFeed(Protocol):
    def sources(self) -> list[SourceState]: ...
    def source(self, source_id: str) -> SourceState | None: ...
    def layouts(self) -> list[WallLayout]: ...
    def link(self) -> MultiviewerLink: ...
    def history(self, source_id: str) -> list[MetricSeries]: ...
    def subscribe(self) -> asyncio.Queue[list[SourceState]]: ...
    def unsubscribe(self, q: asyncio.Queue) -> None: ...
    async def run(self) -> None: ...
    async def aclose(self) -> None: ...


class FeedState:
    """Holds the latest frame; the transports (simulator WS, tests) call `update`."""

    def __init__(self, multiviewer_id: str = "MV-1", mono: Callable[[], float] = time.monotonic) -> None:
        self.multiviewer_id, self.mono = multiviewer_id, mono
        self._sources: dict[str, SourceState] = {}
        self._layouts: list[WallLayout] = []
        self._hist: dict[str, deque[tuple[datetime, float | None, float | None]]] = {}
        self._subs: set[asyncio.Queue] = set()
        self._last_frame: float | None = None
        self._synced_at = datetime.fromtimestamp(0, UTC)

    # ------------------------------------------------------------------ in
    def set_layouts(self, layouts: list[WallLayout], multiviewer_id: str | None = None) -> None:
        self._layouts = layouts
        if multiviewer_id:
            self.multiviewer_id = multiviewer_id

    def update(self, sources: list[SourceState]) -> None:
        for s in sources:
            self._sources[s.id] = s
            h = self._hist.setdefault(s.id, deque(maxlen=HISTORY_POINTS))
            if not h or (s.updated_at - h[-1][0]).total_seconds() >= 1:
                h.append((s.updated_at, s.metrics.lipsync_ms, s.metrics.loudness_lufs))
        self._last_frame = self.mono()
        self._synced_at = max((s.updated_at for s in sources), default=self._synced_at)
        for q in list(self._subs):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()  # a slow console gets the newest frame, not a backlog
            q.put_nowait(sources)

    # ------------------------------------------------------------------ out
    def sources(self) -> list[SourceState]:
        return list(self._sources.values())

    def source(self, source_id: str) -> SourceState | None:
        return self._sources.get(source_id)

    def layouts(self) -> list[WallLayout]:
        return list(self._layouts)

    def link(self) -> MultiviewerLink:
        age = None if self._last_frame is None else self.mono() - self._last_frame
        status = "offline" if age is None or age > STALE_S else ("live" if age <= LIVE_S else "stale")
        return MultiviewerLink(
            id=self.multiviewer_id, name=f"Multiviewer {self.multiviewer_id}", status=status, synced_at=self._synced_at
        )

    def history(self, source_id: str) -> list[MetricSeries]:
        pts = self._hist.get(source_id) or deque()
        lip = [(ts, v) for ts, v, _ in pts if v is not None]
        lufs = [(ts, v) for ts, _, v in pts if v is not None]
        out = []
        if lip:
            out.append(MetricSeries(source_id=source_id, metric="lipsync_ms", unit="ms", points=lip))
        if lufs:
            out.append(MetricSeries(source_id=source_id, metric="loudness_lufs", unit="LUFS", points=lufs))
        return out

    def subscribe(self) -> asyncio.Queue[list[SourceState]]:
        q: asyncio.Queue[list[SourceState]] = asyncio.Queue(maxsize=2)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    async def run(self) -> None:  # a static feed has nothing to follow
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        return None


class SimulatorMultiviewer(FeedState):
    """Follows the simulated multiviewer: a snapshot over HTTP, then its WS stream; reconnects with backoff."""

    def __init__(self, base_url: str, *, max_backoff_s: float = 10.0) -> None:
        super().__init__()
        self.base = base_url.rstrip("/")
        self.ws_url = self.base.replace("http", "ws", 1) + "/multiviewer/stream"
        self.http = httpx.AsyncClient(timeout=5)
        self.max_backoff_s = max_backoff_s
        self.failures = 0

    async def run(self) -> None:
        backoff = 1.0
        while True:
            try:
                snap = MultiviewerSnapshot.model_validate((await self.http.get(f"{self.base}/multiviewer")).json())
                self.set_layouts(snap.layouts, snap.multiviewer_id)
                self.update(snap.sources)
                async with websockets.connect(self.ws_url, max_size=4 * 1024 * 1024, open_timeout=5) as ws:
                    log.info(
                        "multiviewer connected", extra={"sources": len(snap.sources), "after_failures": self.failures}
                    )
                    self.failures, backoff = 0, 1.0
                    async for msg in ws:
                        self.update(SourceStreamFrame.model_validate_json(msg).sources)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - the multiviewer is away: retry, the consoles show "offline"
                self.failures += 1
                if self.failures in (1, 10) or self.failures % 100 == 0:
                    log.warning("multiviewer unreachable", extra={"failures": self.failures, "error": repr(e)[:200]})
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.max_backoff_s)

    async def aclose(self) -> None:
        await self.http.aclose()
