"""The operator console's wall (GET /operator/overview, /operator/sources[/{id}], WS /operator/sources/stream).

Joins the multiviewer feed with MIVA's own state:
- each alarm on a channel with an open incident carries that incident id (the tile shows MIVA is on it);
- the overview lists live bridges; the source page shows the channel's recent log lines (detector window) and the
  lip-sync / loudness history.
Read-only. Probe alarms and log lines are UNTRUSTED: shown to people, never used to choose an action.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from miva_contracts import IncidentStatus, TimelineEntry
from miva_contracts.console import (
    Bridge,
    LayoutRef,
    OperatorSnapshot,
    Seat,
    SourceDetail,
    SourceState,
    WallLayout,
)
from miva_contracts.incident import IncidentState

from ..ingest.window import EventWindow
from ..state.store import StateStore
from .feed import MultiviewerFeed

OPEN_CACHE_S = 2.0
TIMELINE_LINES = 40

# No sign-in yet: the console is one seat. When auth lands, the seat comes from the session.
DEFAULT_SEAT = Seat(seat_id="console:operator", room="MCR 1", desk="Desk 1", display_name="Operator", role="operator")


class OperatorWall:
    def __init__(
        self, feed: MultiviewerFeed, store: StateStore, window: EventWindow, *, seat: Seat = DEFAULT_SEAT
    ) -> None:
        self.feed, self.store, self.window, self.seat = feed, store, window, seat
        self._open: dict[str, IncidentState] = {}
        self._open_at = 0.0

    async def _open_by_channel(self) -> dict[str, IncidentState]:
        """Newest open incident per channel (cached a moment: the stream asks every second)."""
        if time.monotonic() - self._open_at > OPEN_CACHE_S:
            found: dict[str, IncidentState] = {}
            for s in sorted(await self.store.list_recent(200), key=lambda s: s.opened_at):
                if s.channel and s.status != IncidentStatus.CLOSED:
                    found[s.channel] = s
            self._open, self._open_at = found, time.monotonic()
        return self._open

    async def annotate(self, sources: list[SourceState]) -> list[SourceState]:
        open_ = await self._open_by_channel()
        out = []
        for s in sources:
            inc = open_.get(s.channel or "")
            if inc and s.alarms:
                s = s.model_copy(
                    update={"alarms": [a.model_copy(update={"incident_id": inc.incident_id}) for a in s.alarms]}
                )
            out.append(s)
        return out

    async def sources(self) -> list[SourceState]:
        return await self.annotate(self.feed.sources())

    async def snapshot(self, layout_id: str | None) -> OperatorSnapshot:
        layouts = self.feed.layouts()
        layout = next((lo for lo in layouts if lo.id == layout_id), layouts[0] if layouts else None)
        if layout is None:  # the multiviewer has not answered yet: an empty wall, not an error
            link = self.feed.link()
            layout = WallLayout(
                id="none", name="Waiting for the multiviewer", multiviewer_id=link.id, columns=1, rows=1, cells=[]
            )
        bridges = []
        for s in (await self._open_by_channel()).values():
            b = s.bridge
            if b and b.status == "ready" and b.meet_url:
                bridges.append(
                    Bridge(
                        incident_id=s.incident_id,
                        severity=s.severity.label if s.severity else "SEV3",  # type: ignore[arg-type]
                        title=b.title or s.summary[:120],
                        meet_url=b.meet_url,
                        started_at=s.opened_at,
                        participants=[],
                        miva_state="listening" if b.miva_joined else "away",
                    )
                )
        return OperatorSnapshot(
            generated_at=datetime.now(UTC),
            seat=self.seat,
            multiviewer=self.feed.link(),
            layout=layout,
            layouts=[LayoutRef(id=lo.id, name=lo.name) for lo in layouts],
            kill_switch_armed=False,
            approvals=[],  # operator approvals arrive as cards on the voice / chat socket
            bridges=bridges,
        )

    async def detail(self, source_id: str) -> SourceDetail | None:
        s = self.feed.source(source_id)
        if s is None:
            return None
        pair = None
        if s.channel and s.side:
            pair = next(
                (x.id for x in self.feed.sources() if x.channel == s.channel and x.side and x.side != s.side), None
            )
        inc = (await self._open_by_channel()).get(s.channel or "")
        key = s.channel or s.id
        lines = [
            e
            for e in self.window.events(key, since_s=600)
            if e.side is None or s.side is None or e.side.value == s.side
        ][-TIMELINE_LINES:]
        timeline = [
            TimelineEntry(
                ts=e.ts, actor=f"{e.system}{' ' + e.side.value if e.side else ''}", event=f"{e.level} {e.message}"
            )
            for e in lines
        ]
        history = self.feed.history(s.id) + (
            [m for m in self.feed.history(pair) if m.metric == "lipsync_ms"] if pair else []
        )
        return SourceDetail(
            source_id=s.id,
            pair_id=pair,
            incident_id=inc.incident_id if inc else None,
            history=history,
            timeline=timeline,
        )
