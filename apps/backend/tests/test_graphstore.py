"""Durable incident history (graph first, then Redis), recovery, topology loading, and MIVA's act-or-findings rule."""

import pytest
from miva_backend.agents.evidence import EvidenceGatherer
from miva_backend.agents.troubleshooting_agent import TroubleshootingAgent
from miva_backend.graphstore.durable import DurableStateStore
from miva_backend.graphstore.history import MemoryIncidentHistory
from miva_backend.graphstore.topology import MemoryTopologyRepo
from miva_backend.ingest.topology_loader import TopologyLoader
from miva_backend.ingest.window import EventWindow
from miva_backend.state.store import MemoryStateStore, SectionOwnershipError
from miva_backend.testing import Clock, FakeLLM, local_retriever
from miva_contracts import FaultDomain, IncidentStatus, Side, Signal
from miva_contracts.incident import DetectionSection, Situation, TroubleshootingSection, TroubleshootTurn

from .test_agents import CFG, TOOLS, incident
from .test_correlator import topology


def signal() -> Signal:
    return Signal(detector="probe_alarm", channel="CH-04", side=Side.A, summary="CH-04 side A: lip-sync drift")


def detection() -> DetectionSection:
    return DetectionSection(signal=signal(), rule_id="probe_alarm", fault_domain=FaultDomain.PLAYOUT)


class Flaky(MemoryIncidentHistory):
    """The graph is down until `up` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.up = False

    async def section(self, *a, **kw):
        if not self.up:
            raise ConnectionError("neo4j down")
        await super().section(*a, **kw)


class Ordered(MemoryIncidentHistory):
    """Records whether Redis (the inner store) already had the write when the graph got it."""

    def __init__(self, inner) -> None:
        super().__init__()
        self.inner, self.seen_in_cache = inner, []

    async def section(self, incident_id, section, value, at):
        st = await self.inner.get(incident_id)
        self.seen_in_cache.append(getattr(st, section) is not None)
        await super().section(incident_id, section, value, at)


# ------------------------------------------------------------------ write-through
async def test_sections_and_status_reach_the_graph_before_the_cache():
    inner = MemoryStateStore()
    history = Ordered(inner)
    store = DurableStateStore(inner, history)
    st = await store.open_incident(signal(), detection())
    await store.put_section(st.incident_id, "troubleshooting", TroubleshootingSection(status="gathering"),
                            writer="troubleshooting_agent")  # fmt: skip
    await store.set_status(st.incident_id, IncidentStatus.MITIGATED)
    assert history.seen_in_cache == [False]  # durable first: the cache did not have it yet
    assert [w for _, w in history.writes] == ["opened", "troubleshooting", "status:mitigated"]
    assert (await history.get(st.incident_id)).status == IncidentStatus.MITIGATED


async def test_a_refused_write_never_reaches_the_graph():
    history = MemoryIncidentHistory()
    store = DurableStateStore(MemoryStateStore(), history)
    st = await store.open_incident(signal(), detection())
    with pytest.raises(SectionOwnershipError):
        await store.put_section(st.incident_id, "troubleshooting", TroubleshootingSection(status="ready"),
                                writer="executor_agent")  # fmt: skip
    assert [w for _, w in history.writes] == ["opened"]


async def test_a_graph_outage_queues_writes_in_order_and_replays_them():
    history = Flaky()
    store = DurableStateStore(MemoryStateStore(), history, retry_s=0.01)
    st = await store.open_incident(signal(), detection())
    for status in ("gathering", "ready"):
        await store.put_section(st.incident_id, "troubleshooting", TroubleshootingSection(status=status),
                                writer="troubleshooting_agent")  # fmt: skip
    assert len(store.pending) == 2 and (await store.get(st.incident_id)).troubleshooting.status == "ready"  # live
    history.up = True
    assert await store.flush() and not store.pending
    assert (await history.get(st.incident_id)).troubleshooting.status == "ready"  # in order: the last one wins


async def test_recovery_refills_an_empty_cache_with_the_graphs_open_incidents():
    history = MemoryIncidentHistory()
    first = DurableStateStore(MemoryStateStore(), history)
    open_ = await first.open_incident(signal(), detection())
    closed = await first.open_incident(signal().model_copy(update={"channel": "CH-07"}), detection())
    await first.set_status(closed.incident_id, IncidentStatus.CLOSED)
    fresh = DurableStateStore(MemoryStateStore(), history)  # Redis lost everything
    assert await fresh.recover() == 1
    back = await fresh.get(open_.incident_id)
    assert back is not None and back.detection.rule_id == "probe_alarm" and await fresh.get(closed.incident_id) is None
    assert await fresh.find_open("probe_alarm", "CH-04") == open_.incident_id  # merging repeats works again


# ------------------------------------------------------------------ topology loading
class Inventory:
    def __init__(self, topo) -> None:
        self.topo, self.fail = topo, False

    async def fetch(self):
        if self.fail:
            raise ConnectionError("simulator down")
        return self.topo


async def test_the_topology_loader_syncs_only_new_versions_and_falls_back_to_the_graph():
    clock = Clock()
    topo, repo, caches = topology(clock), MemoryTopologyRepo(), []
    loader = TopologyLoader(Inventory(topo), repo, caches.append, clock=clock)
    assert await loader.load_once() and not await loader.load_once()  # same version: nothing to do
    assert repo.syncs == 1 and caches[0].probe("CH-04", "A") == "probe-ch04-a"
    restarted = TopologyLoader(Inventory(topo), repo, caches.append, clock=clock)
    restarted.source.fail = True
    assert await restarted.load_once() and caches[-1].version == "v1"  # the graph's last version
    smaller = topo.model_copy(update={"version": "v2", "edges": topo.edges[:-1]})
    loader.source.topo = smaller
    assert await loader.load_once()
    assert (await repo.sync(smaller, clock()))["edges_closed"] == 0  # idempotent once synced


# ------------------------------------------------------------------ act only when it knows
async def situated(store, *, confident: bool) -> str:
    inc = await incident(store)
    sit = Situation(status="localised", channel="CH-04", side=Side.A, suspected_component="source-ch04-a",
                    component_type="source", fault_domain=FaultDomain.SOURCE, confidence=0.9 if confident else 0.5,
                    confident=confident, symptoms=["no_signal"], reasons=["rule input_and_output_lost"])  # fmt: skip
    await store.put_section(inc, "situation", sit, writer="correlator")
    return inc


async def test_t1_confident_and_an_approved_runbook_means_a_plan_with_no_model_call():
    store = MemoryStateStore()
    inc = await situated(store, confident=True)
    llm = FakeLLM()  # any model call would raise: there must be none
    gatherer = EvidenceGatherer(EventWindow(300, 100), local_retriever(CFG))
    out = await TroubleshootingAgent(store, gatherer, TOOLS, llm=llm).run(inc)
    assert out.status == "ready" and out.plan.confidence == "high" and out.plan.citations == ["RB-SOURCE-001"]
    assert llm.calls == [] and "T1 localised the fault to source-ch04-a" in out.plan.summary
    assert out.plan.steps[0].tool == "get_source_feed_health"


async def test_not_confident_and_nothing_supporting_means_findings_and_no_action():
    from miva_backend.rag.store import LocalKnowledgeBase

    from .conftest import plan

    store = MemoryStateStore()
    inc = await situated(store, confident=False)
    unsure = plan().model_copy(update={"confidence": "medium"})
    llm = FakeLLM({TroubleshootTurn: TroubleshootTurn(action="plan", plan=unsure)})
    gatherer = EvidenceGatherer(EventWindow(300, 100), local_retriever(CFG, knowledge=LocalKnowledgeBase([])))
    out = await TroubleshootingAgent(store, gatherer, TOOLS, llm=llm).run(inc)
    assert out.status == "findings" and out.plan is None
    assert "not confident enough to act (T1 localised, confidence 0.50" in out.findings.summary
    assert "no approved runbook or similar past incident" in out.findings.summary
