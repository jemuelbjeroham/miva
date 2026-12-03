"""The incident watcher: every open incident, every pass, until it is closed (no model)."""

from datetime import timedelta

import pytest
from miva_backend.testing import FakeTicketSystem, FakeTools, meeting_ok
from miva_backend.watcher.lock import LocalLock, RedisLeaderLock
from miva_contracts import IncidentStatus, Side, Signal
from miva_contracts.incident import ExecutionSection, StepRun, TicketSection

from .test_correlator import healthy, topology

LIPSYNC = {"frame_sync": ("WARN", "reference unstable", {"ref_locked": False}),
           "probe": ("INFO", "picture ok", {"lipsync_ms": 160})}  # fmt: skip


class Inventory:
    def __init__(self, clock):
        self.clock = clock

    async def fetch(self):
        return topology(self.clock)


@pytest.fixture
def system():
    return FakeTicketSystem()


@pytest.fixture
def make(make_backend, cfg, system):
    cfg.watcher.healthy_hold_s = 20
    cfg.watcher.approval_escalate_s = 60

    def build(**kw):
        from miva_backend.testing import Clock

        clock = Clock()
        tools = FakeTools({"meeting_create": meeting_ok(), **system.results()})
        return make_backend(tools=tools, clock=clock, topology_source=Inventory(clock), **kw)

    return build


def feed(be, **over):
    for e in healthy(be.clock, "CH-04", "A", **over) + healthy(be.clock, "CH-04", "B"):
        be.window.add(e)


async def lipsync_incident(be) -> str:
    feed(be, **LIPSYNC)
    out = await be.controller.on_signal(Signal(detector="lipsync_report", channel="CH-04", side=Side.A,
                                               summary="CH-04 side A: lip-sync drift"))  # fmt: skip
    await be.controller.drain()
    return out.incident_id


async def test_healthy_for_the_hold_time_means_mitigated_and_a_relapse_reopens(make):
    async with make() as be:
        iid = await lipsync_incident(be)
        await be.watcher.tick()
        st = await be.store.get(iid)
        assert st.watch.health == "unhealthy" and st.status != IncidentStatus.MITIGATED
        before = st.status
        be.clock.advance(5)
        feed(be)  # fixed
        await be.watcher.tick()
        assert (await be.store.get(iid)).status == before  # not held long enough yet
        be.clock.advance(25)
        feed(be)
        await be.watcher.tick()
        st = await be.store.get(iid)
        assert st.status == IncidentStatus.MITIGATED and st.watch.mitigated_at is not None
        be.clock.advance(10)
        feed(be, **LIPSYNC)  # the fault is back
        await be.watcher.tick()
        await be.controller.drain()
        st = await be.store.get(iid)
        kinds = [n.kind for n in await be.notices.store.recent()]
    assert st.status == before and st.watch.relapses == 1 and st.watch.replans_requested == 1
    assert "mitigated" in kinds and "relapsed" in kinds
    assert any("planning again" in e.event for e in st.timeline)


async def test_a_stalled_approval_is_escalated_once(make, system):
    async with make() as be:
        iid = await lipsync_incident(be)
        run = StepRun(n=2, action="Restart the frame sync", tool="restart_pod", status="waiting_approval",
                      started_at=be.clock() - timedelta(seconds=120))  # fmt: skip
        await be.store.put_section(iid, "execution", ExecutionSection(status="waiting_approval", steps=[run]),
                                   writer="executor_agent")  # fmt: skip
        await be.watcher.tick()
        await be.watcher.tick()
        st = await be.store.get(iid)
        escalated = [n for n in await be.notices.store.recent() if n.kind == "escalated"]
    assert st.watch.escalated_steps == [2] and len(escalated) == 1 and len(system.pages) == 1


async def test_a_ticket_closed_in_the_ticket_system_is_noticed(make, system):
    async with make() as be:
        iid = await lipsync_incident(be)
        t = system.add("CH-04 A lip-sync", incident_id=iid)
        await be.store.put_section(iid, "ticket", TicketSection(ticket_id=t.id, system="simulated"),
                                   writer="ticket_desk")  # fmt: skip
        await be.watcher.tick()
        assert (await be.store.get(iid)).watch.ticket_status == "open"
        system.tickets[t.id] = t.model_copy(update={"status": "closed"})
        be.clock.advance(61)
        feed(be, **LIPSYNC)
        await be.watcher.tick()
        st = await be.store.get(iid)
        closed = [n for n in await be.notices.store.recent() if n.kind == "ticket_closed"]
    assert st.watch.ticket_status == "closed" and len(closed) == 1


async def test_findings_are_retried_when_t1_becomes_confident(make):
    from miva_contracts.incident import Situation, TroubleshootingFindings, TroubleshootingSection

    async with make() as be:
        iid = await lipsync_incident(be)
        unsure = Situation(status="inconclusive", channel="CH-04", side=Side.A)
        await be.store.put_section(iid, "situation", unsure, writer="correlator")
        findings = TroubleshootingFindings(summary="not enough to go on", findings=["lip-sync on A"])
        await be.store.put_section(iid, "troubleshooting", TroubleshootingSection(status="findings", findings=findings),
                                   writer="troubleshooting_agent")  # fmt: skip
        await be.watcher.tick()
        await be.controller.drain()
        st = await be.store.get(iid)
    assert st.situation.confident and st.situation.suspected_component == "frame_sync-ch04-a"
    assert st.watch.replans_requested == 1 and any("T1 is now confident" in e.event for e in st.timeline)


async def test_closed_incidents_are_not_watched_and_the_brief_carries_the_health(make):
    from miva_backend.state.brief import incident_brief

    async with make() as be:
        iid = await lipsync_incident(be)
        await be.watcher.tick()
        brief = incident_brief(await be.store.get(iid))
        await be.controller.close(iid, "console:sre-1", "frame sync restarted")
        counts = await be.watcher.tick()
    assert brief.health == "unhealthy" and counts["incidents"] == 0


class FakeRedis:
    def __init__(self):
        self.kv = {}

    async def set(self, k, v, nx=False, px=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def pexpire(self, k, ms):
        return True

    async def delete(self, k):
        self.kv.pop(k, None)


async def test_only_one_watcher_leads():
    r = FakeRedis()
    a, b = RedisLeaderLock(r, "lead", 30), RedisLeaderLock(r, "lead", 30)
    assert await a.acquire() and not await b.acquire() and await a.acquire()  # the leader renews
    await a.release()
    assert await b.acquire() and await LocalLock().acquire()
