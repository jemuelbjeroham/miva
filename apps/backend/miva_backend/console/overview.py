"""The SRE console's snapshot (GET /sre/overview?range=1h|24h|7d), built from MIVA's live state only:

- incidents: the state store's recent incidents (open ones, plus those resolved inside the range);
- bridges: incidents whose Meet call is live (open ones with a ready bridge; mitigated ones while the call is
  still on), with who is in it (console/rosters.py);
- approvals: executor actions still waiting on a person (pending in the activity feed, not settled, not expired,
  and the executor still waiting on them), so Approve / Reject goes to POST /sre/executor/approvals/{token};
- channels: each channel's health from the multiviewer (worst source wins);
- KPIs: counts, median time to acknowledge (alert sent -> acknowledged) and to resolve (opened -> mitigated or
  closed) inside the range, and the change against the range before it;
- kill switch: what the MCP server says (actions enabled = armed); unknown counts as not armed.

Read-only. Summaries are UNTRUSTED text, shown to people and never used to choose an action.
"""

from __future__ import annotations

import statistics
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from miva_contracts import IncidentStatus, Severity
from miva_contracts.console import (
    ActivityItem,
    ChannelHealth,
    HourBucket,
    IncidentRow,
    Kpis,
    PendingApproval,
    SourceState,
    SreSnapshot,
    TimeRange,
)
from miva_contracts.incident import IncidentState
from miva_observability import get_logger

from .rosters import RosterStore, live_bridge

log = get_logger(__name__)

RANGE = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7)}
NEW_WINDOW = timedelta(hours=6)  # "+n in 6 h" on the open-incidents tile
RESOLVED = {IncidentStatus.MITIGATED, IncidentStatus.REVIEW, IncidentStatus.CLOSED}
SCAN = 200  # incidents read from the store per snapshot
ACTIVITY_SCAN = 200


def _severity(s: IncidentState) -> Severity:
    if s.severity:
        return s.severity.label
    floor = s.detection.signal.min_severity if s.detection else None
    return floor or Severity.SEV3


def _resolved_at(s: IncidentState) -> datetime | None:
    if s.closure:
        return s.closure.closed_at
    if s.status in RESOLVED:
        return s.updated_at
    return None


def _row(s: IncidentState) -> IncidentRow:
    resolved = _resolved_at(s)
    owner = "MIVA"
    if s.closure:
        owner = s.closure.closed_by
    elif s.alert and s.alert.acknowledged_by:
        owner = s.alert.acknowledged_by
    return IncidentRow(
        id=s.incident_id,
        severity=_severity(s),
        channel=s.channel or "-",
        summary=s.summary,
        status=s.status,
        owner=owner,
        owning_team=s.detection.owning_team if s.detection else None,
        created_at=s.opened_at,
        resolved_at=resolved,
        resolved_by_miva=resolved is not None and s.closure is None,
    )


def pending_approvals(
    items: list[ActivityItem], now: datetime, waiting: Callable[[str], bool]
) -> list[PendingApproval]:
    """Executor actions still waiting: pending in the feed, not settled by a later item, not expired, and the executor
    still waiting on the token (so the browser can only decide what MIVA is actually waiting on)."""
    settled = {i.resolves for i in items if i.resolves}
    out = []
    for i in items:
        a = i.approval
        if i.outcome != "pending_approval" or a is None or i.id in settled:
            continue
        if a.expires_at <= now or not waiting(a.token):
            continue
        out.append(a)
    return sorted(out, key=lambda a: a.expires_at)


def channel_health(sources: list[SourceState]) -> list[ChannelHealth]:
    """One row per channel: down when its on-air source is critical, degraded on any warning, else on air."""
    by: dict[str, list[SourceState]] = {}
    for s in sources:
        if s.channel:
            by.setdefault(s.channel, []).append(s)
    out = []
    for ch in sorted(by):
        srcs = by[ch]
        on_air = [s for s in srcs if s.on_air] or srcs
        state, reason = "on_air", None
        if any(s.status == "critical" for s in on_air):
            state = "down"
        elif any(s.status in ("warning", "critical") for s in srcs):
            state = "degraded"
        alarms = [a for s in srcs for a in s.alarms]
        if alarms and state != "on_air":
            reason = ", ".join(sorted({a.kind.replace("_", " ") for a in alarms}))[:120]
        out.append(ChannelHealth(id=ch, name=ch, state=state, reason=reason))  # type: ignore[arg-type]
    return out


def _median_s(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


def _buckets(states: list[IncidentState], range_: TimeRange, now: datetime) -> list[HourBucket]:
    step = timedelta(days=1) if range_ == "7d" else timedelta(hours=1)
    count = 7 if range_ == "7d" else int(RANGE[range_] / step)
    if range_ == "7d":
        end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        end = now.replace(minute=0, second=0, microsecond=0)
    out = []
    for k in range(count):
        start = end - (count - 1 - k) * step
        n = sum(1 for s in states if start <= s.opened_at < start + step)
        out.append(HourBucket(start=start, opened=n))
    return out


class SreOverview:
    def __init__(
        self,
        store,
        activity_log,
        waiting: Callable[[str], bool],
        sources: Callable[[], list[SourceState]],
        actions_enabled: Callable[[], Awaitable[bool | None]] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        rosters: RosterStore | None = None,  # who is on each bridge (POST /meetings/roster)
        roster_stale_s: float = 120.0,
    ) -> None:
        self.store, self.activity_log, self.waiting, self.sources = store, activity_log, waiting, sources
        self.actions_enabled, self.clock = actions_enabled, clock
        self.rosters, self.roster_stale_s = rosters, roster_stale_s

    async def _armed(self) -> bool:
        if self.actions_enabled is None:
            return False
        try:
            return bool(await self.actions_enabled())
        except Exception:  # noqa: BLE001 - the MCP server is down: say not armed, never guess "armed"
            log.warning("kill switch state unavailable", exc_info=True)
            return False

    async def snapshot(self, range_: TimeRange) -> SreSnapshot:
        now = self.clock()
        span = RANGE[range_]
        since, before = now - span, now - 2 * span
        states = await self.store.list_recent(SCAN)
        open_ = [s for s in states if s.status not in RESOLVED]
        shown = [s for s in states if s.status not in RESOLVED or (_resolved_at(s) or now) >= since]
        shown.sort(key=lambda s: (s.status in RESOLVED, s.opened_at.timestamp() * -1))

        def ttr(window_start: datetime, window_end: datetime) -> list[float]:
            out = []
            for s in states:
                r = _resolved_at(s)
                if r and window_start <= r < window_end:
                    out.append((r - s.opened_at).total_seconds())
            return out

        ack = [
            (s.alert.acknowledged_at - s.alert.sent_at).total_seconds()
            for s in states
            if s.alert and s.alert.acknowledged_at and s.alert.acknowledged_at >= since
        ]
        mttr, mttr_before = _median_s(ttr(since, now)), _median_s(ttr(before, since))
        items = await self.activity_log.recent(ACTIVITY_SCAN)
        approvals = pending_approvals(items, now, self.waiting)
        rosters = await self.rosters.all() if self.rosters is not None else {}
        bridges = [
            b for b in (live_bridge(s, rosters.get(s.incident_id), _severity(s), now, self.roster_stale_s)
                        for s in states) if b
        ]  # fmt: skip
        kpis = Kpis(
            open_incidents=len(open_),
            open_incidents_delta=sum(1 for s in open_ if s.opened_at >= now - NEW_WINDOW),
            sev1_active=sum(1 for s in open_ if _severity(s) == Severity.SEV1),
            live_bridges=len(bridges),
            pending_approvals=len(approvals),
            mtta_seconds=_median_s(ack),
            mttr_seconds=mttr,
            mttr_delta_seconds=(mttr - mttr_before) if mttr and mttr_before else 0.0,
        )
        snap = SreSnapshot(
            generated_at=now,
            range=range_,
            kill_switch_armed=await self._armed(),
            kpis=kpis,
            bridges=bridges,
            incidents=[_row(s) for s in shown],
            activity=items[:60],
            approvals=approvals,
            channels=channel_health(self.sources()),
            opened_per_hour=_buckets(states, range_, now),
        )
        log.debug(
            "sre overview built",
            extra={"range": range_, "incidents": len(snap.incidents), "open": len(open_), "approvals": len(approvals)},
        )
        return snap
