"""GET /sre/overview: the SRE console's snapshot from MIVA's live state (no sample data)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from miva_backend.console.overview import SreOverview, channel_health, pending_approvals
from miva_contracts import ActionRequest, IncidentStatus, RiskTier, Severity
from miva_contracts.console import ActivityItem, PendingApproval, SourceAlarm, SourceMetrics, SourceState
from miva_contracts.incident import AlertSection, BridgeSection, ClosureSection, IncidentState, SeverityVerdict

NOW = datetime(2026, 12, 4, 12, 30, tzinfo=UTC)


def inc(i: str, status: IncidentStatus, opened_min_ago: float, **kw) -> IncidentState:
    opened = NOW - timedelta(minutes=opened_min_ago)
    return IncidentState(
        incident_id=i, version=1, opened_at=opened, updated_at=kw.pop("updated_at", opened), status=status,
        channel=kw.pop("channel", "CH-01"), summary=f"{i} summary", **kw,
    )  # fmt: skip


def sev(label: Severity) -> SeverityVerdict:
    return SeverityVerdict(label=label, source="rule_floor", row="test")


class Store:
    def __init__(self, states):
        self.states = states

    async def list_recent(self, limit):
        return self.states[:limit]


class Log:
    def __init__(self, items):
        self.items = items

    async def recent(self, limit, incident_id=None):
        return self.items[:limit]


def approval(token: str, expires_in_s: float) -> PendingApproval:
    return PendingApproval(
        token=token, request=ActionRequest(incident_id="INC-a", tool="switch_to_backup", requested_by="executor_agent"),
        readback="switch CH-01 to backup", approver_roles=["sre"], expires_at=NOW + timedelta(seconds=expires_in_s),
        risk_tier=RiskTier.MEDIUM,
    )  # fmt: skip


def item(i: str, outcome: str, **kw) -> ActivityItem:
    return ActivityItem(id=i, ts=NOW, agent="Executor", summary=i, outcome=outcome, **kw)  # type: ignore[arg-type]


def source(sid: str, channel: str, status: str, on_air: bool = True, alarms=()) -> SourceState:
    return SourceState(
        id=sid, channel=channel, name=sid, side="A", role="playout", group="g", on_air=on_air, status=status,  # type: ignore[arg-type]
        alarms=list(alarms), metrics=SourceMetrics(), updated_at=NOW,
    )  # fmt: skip


def test_waiting_approvals_are_the_ones_the_executor_still_waits_on():
    items = [
        item("A1", "pending_approval", approval=approval("tok-live", 60)),
        item("A2", "pending_approval", approval=approval("tok-settled", 60)),
        item("A3", "ok", resolves="A2"),
        item("A4", "pending_approval", approval=approval("tok-expired", -1)),
        item("A5", "pending_approval", approval=approval("tok-gone", 60)),  # the executor stopped waiting
    ]
    got = pending_approvals(items, NOW, waiting=lambda t: t != "tok-gone")
    assert [a.token for a in got] == ["tok-live"]


def test_channel_health_worst_source_wins():
    black = SourceAlarm(kind="black", severity="critical", since=NOW)
    rows = channel_health(
        [
            source("ch1-a", "CH-01", "ok"),
            source("ch2-a", "CH-02", "critical", alarms=[black]),
            source("ch3-a", "CH-03", "ok"),
            source("ch3-b", "CH-03", "warning", on_air=False),
            source("studio", None, "critical"),  # type: ignore[arg-type]  # not a channel: not listed
        ]
    )
    assert [(c.id, c.state) for c in rows] == [("CH-01", "on_air"), ("CH-02", "down"), ("CH-03", "degraded")]
    assert rows[1].reason == "black"


async def test_snapshot_is_built_from_live_state_only():
    states = [
        inc("INC-open1", IncidentStatus.EXECUTING, 30, severity=sev(Severity.SEV1),
            bridge=BridgeSection(status="ready", meet_url="https://meet.example/abc", title="CH-01 black",
                                 miva_joined=True),
            alert=AlertSection(level="critical", sound=True, sent_at=NOW - timedelta(minutes=29),
                               acknowledged_by="Asha", acknowledged_at=NOW - timedelta(minutes=28))),
        inc("INC-open2", IncidentStatus.TRIAGED, 600, channel="CH-02"),
        inc("INC-fixed", IncidentStatus.MITIGATED, 90, updated_at=NOW - timedelta(minutes=30)),
        inc("INC-old", IncidentStatus.CLOSED, 3000,
            closure=ClosureSection(closed_by="Lena", closed_at=NOW - timedelta(days=2))),
    ]  # fmt: skip
    items = [item("A1", "pending_approval", approval=approval("tok-live", 60))]

    async def armed():
        return True

    ov = SreOverview(Store(states), Log(items), lambda t: True, lambda: [], actions_enabled=armed, clock=lambda: NOW)
    snap = await ov.snapshot("24h")

    assert [r.id for r in snap.incidents] == [
        "INC-open1",
        "INC-open2",
        "INC-fixed",
    ]  # open first; INC-old is out of range
    assert snap.incidents[0].owner == "Asha" and snap.incidents[2].resolved_by_miva
    assert snap.kpis.open_incidents == 2 and snap.kpis.sev1_active == 1 and snap.kpis.open_incidents_delta == 1
    assert snap.kpis.live_bridges == 1 and snap.bridges[0].miva_state == "listening"
    assert snap.kpis.pending_approvals == 1 and snap.approvals[0].token == "tok-live"
    assert snap.kpis.mtta_seconds == 60 and snap.kpis.mttr_seconds == 60 * 60
    assert snap.kill_switch_armed is True
    assert len(snap.opened_per_hour) == 24 and sum(b.opened for b in snap.opened_per_hour) == 3


async def test_empty_estate_and_unknown_kill_switch():
    async def down():
        raise ConnectionError("mcp down")

    ov = SreOverview(Store([]), Log([]), lambda t: True, lambda: [], actions_enabled=down, clock=lambda: NOW)
    snap = await ov.snapshot("7d")
    assert snap.incidents == [] and snap.bridges == [] and snap.approvals == []
    assert snap.kill_switch_armed is False  # unknown is never shown as armed
    assert len(snap.opened_per_hour) == 7


# ------------------------------------------------------------------ live bridges and who is in them
def bridged(i: str, status: IncidentStatus) -> IncidentState:
    return inc(i, status, 10, bridge=BridgeSection(status="ready", meet_url=f"https://meet.example/{i}", title=i,
                                                     miva_joined=True))  # fmt: skip


def roster(i: str, names=(), *, ended=False, age_s=5.0, state="listening"):
    from miva_contracts.incident import BridgeRoster

    return BridgeRoster(incident_id=i, session_id="MEET-1", participants=list(names), ended=ended, miva_state=state,
                        ts=NOW - timedelta(seconds=age_s))  # fmt: skip


async def test_a_bridge_shows_who_is_in_the_call_and_outlives_the_mitigation_while_the_call_is_on():
    """Found live: the watcher mitigated the incident 3 s after its bridge opened and the bridge vanished from the
    dashboard while people were still in the call; and nobody was ever listed in it."""
    from miva_backend.console.rosters import MemoryRosters

    rosters = MemoryRosters()
    states = [bridged("INC-a", IncidentStatus.MITIGATED), bridged("INC-b", IncidentStatus.EXECUTING),
              bridged("INC-c", IncidentStatus.MITIGATED), bridged("INC-d", IncidentStatus.TRIAGED),
              bridged("INC-e", IncidentStatus.MITIGATED)]  # fmt: skip
    await rosters.put(roster("INC-a", ["Asha", "Mei"], state="speaking"))  # call still on
    await rosters.put(roster("INC-c", ["Asha"], age_s=600))  # no word from the call for 10 min: over
    await rosters.put(roster("INC-d", [], ended=True))  # MIVA left: the call is over
    ov = SreOverview(Store(states), Log([]), lambda t: True, lambda: [], clock=lambda: NOW, rosters=rosters)
    snap = await ov.snapshot("24h")
    by = {b.incident_id: b for b in snap.bridges}
    assert set(by) == {"INC-a", "INC-b"}  # INC-e: mitigated and nothing says the call is on
    assert [p.display_name for p in by["INC-a"].participants] == ["MIVA", "Asha", "Mei"]
    assert by["INC-a"].participants[0].is_miva and by["INC-a"].miva_state == "speaking"
    assert by["INC-b"].participants == [] and by["INC-b"].miva_state == "listening"  # open, no roster yet
    assert snap.kpis.live_bridges == 2


def test_the_roster_route_stores_it_and_tells_the_consoles(make_backend):
    from fastapi.testclient import TestClient
    from miva_backend.main import create_app

    with TestClient(create_app(lambda: make_backend(), observability=False)) as c:
        be = c.app.state.backend
        seen = []
        be.bus.listeners.append(seen.append)
        body = {"incident_id": "INC-1", "session_id": "MEET-1", "participants": ["Asha"], "miva_state": "listening"}
        assert c.post("/meetings/roster", json=body).status_code == 204
        assert c.portal.call(be.rosters.all)["INC-1"].participants == ["Asha"]
        assert [e.type for e in seen] == ["bridge", "activity"]  # MIVA joined: one feed line
        [joined] = c.portal.call(be.activity.log.recent, 10, "INC-1")
        assert (joined.agent, joined.summary) == ("voice_agent", "meeting started: MIVA joined the bridge, listening")
        assert c.post("/meetings/roster", json=body).status_code == 204  # a heartbeat: no new line
        assert len(c.portal.call(be.activity.log.recent, 10, "INC-1")) == 1
        assert c.post("/meetings/roster", json={**body, "participants": ["x" * 500]}).status_code == 422
