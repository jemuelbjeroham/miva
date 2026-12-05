"""The graph repositories against a real Neo4j (make neo4j; NEO4J_PASSWORD in .env). Skipped when none is reachable.

Writes test-only nodes (ids starting with GTEST-, topology ids starting with gtest-) and deletes them afterwards.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from miva_backend.graphstore.alarms import AlarmEpisode, Neo4jAlarmRepo
from miva_backend.graphstore.durable import DurableStateStore
from miva_backend.graphstore.neo4j_history import Neo4jIncidentHistory, action_key
from miva_backend.graphstore.topology import ESTATE, Neo4jTopologyRepo
from miva_backend.state.store import MemoryStateStore
from miva_config import settings
from miva_contracts import FaultDomain, IncidentStatus, Severity, Side, Signal
from miva_contracts.estate import Topology, TopologyEdge, TopologyNode
from miva_contracts.incident import (
    Change,
    ClosureSection,
    DetectionSection,
    ExecutionSection,
    Hypothesis,
    SeverityVerdict,
    Situation,
    StepRun,
    TroubleshootingPlan,
    TroubleshootingSection,
    TroubleshootStep,
)
from miva_graph.client import GraphClient, GraphUnavailable

T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


@pytest.fixture
async def graph():
    cfg = settings()
    try:
        g = await GraphClient.from_settings(cfg).__aenter__()
    except GraphUnavailable as e:
        pytest.skip(f"Neo4j not available: {e}")
    await g.ensure_schema(cfg.knowledge.embedding_dim)
    yield g

    async def cleanup(tx):
        await tx.run(  # the live incident (generated id) and everything projected from it
            "MATCH (i:Incident {channel: 'gtest-ch'}) OPTIONAL MATCH (i)-[:HAS_DECISION|HAS_PLAN|HAD_ACTION]->(x) "
            "OPTIONAL MATCH (x)-[:HAS_STEP]->(s) DETACH DELETE s, x, i"
        )
        await tx.run("MATCH (n) WHERE n.id CONTAINS 'gtestch' OR n.id = 'gtest_rule' DETACH DELETE n")
        await tx.run(
            "MATCH (n) WHERE n.id STARTS WITH 'GTEST-' OR n.id STARTS WITH 'gtest-' OR n.id STARTS WITH 'INC-gtest' "
            "OR n.id STARTS WITH 'ALM-gtest' DETACH DELETE n"
        )

    await g.write(cleanup)
    await g.__aexit__(None, None, None)


async def test_an_incident_is_written_through_projected_and_rebuilt(graph):
    history = Neo4jIncidentHistory(graph)
    store = DurableStateStore(MemoryStateStore(), history)
    sig = Signal(detector="gtest_rule", channel="gtest-ch", side=Side.A, summary="gtest-ch A: lip-sync drift")
    st = await store.open_incident(sig, DetectionSection(signal=sig, rule_id="gtest_rule",
                                                         fault_domain=FaultDomain.PLAYOUT))  # fmt: skip
    iid = st.incident_id
    await store.put_section(iid, "situation", Situation(
        status="localised", channel="gtest-ch", side=Side.A, suspected_component="gtest-fs-a",
        fault_domain=FaultDomain.PLAYOUT, confidence=0.9, confident=True, symptoms=["lipsync"],
        matched_rule_ids=["component_reports_fault"]), writer="correlator")  # fmt: skip
    await store.put_section(iid, "severity", SeverityVerdict(label=Severity.SEV2, source="jev", row="r3"),
                            writer="controller")  # fmt: skip
    plan = TroubleshootingPlan(
        summary="Frame sync lost its reference.", confidence="high", citations=["RB-PLY-LIPSYNC"],
        hypotheses=[Hypothesis(cause="reference lost", likelihood="high")],
        steps=[TroubleshootStep(n=1, action="Restart the frame sync", tool="restart_pod", why="re-lock")],
    )  # fmt: skip
    await store.put_section(iid, "troubleshooting", TroubleshootingSection(status="ready", plan=plan),
                            writer="troubleshooting_agent")  # fmt: skip
    run = StepRun(n=1, action="Restart the frame sync", tool="restart_pod", status="running",
                  args={"channel": "gtest-ch", "system": "frame_sync"}, started_at=T0)  # fmt: skip
    await store.put_section(iid, "execution", ExecutionSection(status="running", steps=[run]), writer="executor_agent")
    # write-ahead: the Action exists (running) before the tool is called
    key = action_key(iid, 0, 1, "restart_pod")
    pre = await graph.read("MATCH (:Incident {id: $i})-[:HAD_ACTION]->(a:Action {id: $k}) RETURN a.status AS s",
                           {"i": iid, "k": key})  # fmt: skip
    assert pre == [{"s": "running"}]
    done = run.model_copy(update={"status": "done", "approval_token": "GTEST-tok", "observation": "re-locked"})
    await store.put_section(iid, "execution", ExecutionSection(status="done", steps=[done]), writer="executor_agent")
    await store.put_section(iid, "closure", ClosureSection(closed_by="console:sre-1"), writer="controller")
    await store.set_status(iid, IncidentStatus.CLOSED)

    r = (await graph.read(
        "MATCH (i:Incident {id: $i}) RETURN i.status AS status, i.severity AS sev, "
        "[(i)-[:HAS_DECISION]->(d) | d.kind] AS decisions, [(i)-[:ORIGINATED_AT]->(c) | c.id] AS origin, "
        "[(i)-[:HAS_PLAN]->(:Plan)-[:HAS_STEP]->(s) | s.status] AS steps, "
        "[(i)-[:HAD_ACTION]->(a) | a.status] AS actions, "
        "[(i)-[:HAD_ACTION]->(:Action)-[:HAS_APPROVAL]->(p) | p.approved] AS approvals, "
        "[(i)-[:HAD_ACTION]->(:Action)-[:TARGETED]->(c) | c.id] AS targets, [(i)-[:HAS_SYMPTOM]->(s) | s.id] AS sym",
        {"i": iid},
    ))[0]  # fmt: skip
    assert (r["status"], r["sev"], sorted(r["decisions"])) == ("closed", "SEV2", ["localisation", "severity"])
    assert r["origin"] == ["gtest-fs-a"] and r["steps"] == ["done"] and r["actions"] == ["done"]
    assert r["approvals"] == [True] and sorted(r["targets"]) == ["frame_sync-gtestch-a", "frame_sync-gtestch-b"]
    assert r["sym"] == ["lipsync"]
    back = await history.get(iid)
    assert back.situation.suspected_component == "gtest-fs-a" and back.execution.steps[0].status == "done"
    assert iid not in [s.incident_id for s in await history.open_states()]  # closed: not restored


async def test_topology_edges_are_versioned_not_deleted(graph):
    repo = Neo4jTopologyRepo(graph, scope="gtest-topology")  # never the estate's scope: this is the dev graph
    estate = ("MATCH ()-[r:HAS_PATH|INCLUDES|FEEDS|MONITORS]->() WHERE r.valid_to IS NULL "
              "AND coalesce(r.scope, $s) = $s RETURN count(r) AS n")  # fmt: skip
    estate_before = await graph.read(estate, {"s": ESTATE})

    def topo(version: str, feeds: list[tuple[str, str]]) -> Topology:
        nodes = [TopologyNode(id=x, label="Component", type="encoder", name=x) for x in ("gtest-a", "gtest-b",
                                                                                          "gtest-c")]  # fmt: skip
        return Topology(version=version, generated_at=T0, nodes=nodes,
                        edges=[TopologyEdge(src=a, dst=b, rel="FEEDS") for a, b in feeds])  # fmt: skip

    await repo.sync(topo("gv1", [("gtest-a", "gtest-b")]), T0)
    out = await repo.sync(topo("gv2", [("gtest-a", "gtest-c")]), T0 + timedelta(hours=1))
    assert out["edges_added"] == 1 and out["edges_closed"] >= 1
    q = ("MATCH (a {id: 'gtest-a'})-[r:FEEDS]->(b) WHERE r.valid_from <= $at AND (r.valid_to IS NULL OR "
         "r.valid_to > $at) RETURN b.id AS b")  # fmt: skip
    assert await graph.read(q, {"at": T0 + timedelta(minutes=30)}) == [{"b": "gtest-b"}]  # as it was then
    assert await graph.read(q, {"at": T0 + timedelta(hours=2)}) == [{"b": "gtest-c"}]  # as it is now
    assert (await repo.load(T0 + timedelta(hours=2))).version == "gv2"
    assert await graph.read(estate, {"s": ESTATE}) == estate_before  # the estate's wiring is untouched


async def test_alarm_episodes_and_changes(graph):
    repo = Neo4jAlarmRepo(graph)
    ep = AlarmEpisode(id="ALM-gtest-1", rule_id="gtest_rule", channel="gtest-ch", side="A", started_at=T0, last_at=T0,
                      count=3, incident_id="INC-gtest-1", symptoms=["black"], probe="gtest-probe")  # fmt: skip
    await repo.write_episode(ep)
    await repo.clear_incident("INC-gtest-1", T0 + timedelta(minutes=5))
    q = ("MATCH (a:Alarm {id: 'ALM-gtest-1'})-[:PART_OF]->(i) RETURN a.state AS s, a.count AS n, "
         "[(a)-[:SHOWS]->(y) | y.id] AS sym, [(d:Detector)-[:RAISED]->(a) | d.id] AS det")  # fmt: skip
    r = (await graph.read(q))[0]
    assert (r["s"], r["n"], r["sym"], r["det"]) == ("cleared", 3, ["black"], ["gtest_rule"])
    await repo.record_change(Change(id="GTEST-CHG-1", type="config", component="gtest-a", at=T0))
    assert [c.id for c in await repo.changes_on(["gtest-a"], T0 - timedelta(hours=1))] == ["GTEST-CHG-1"]
    assert await repo.changes_on(["gtest-a"], T0 + timedelta(hours=1)) == []


async def test_users_live_on_person_nodes_and_deleting_keeps_the_person(graph):
    from miva_backend.auth.passwords import hash_password, verify_password
    from miva_backend.auth.users import Neo4jUserStore, UserRecord

    store = Neo4jUserStore(graph)
    u = UserRecord(id="GTEST-USR-1", username="gtest-user", display_name="G Test", role="sre",
                   password_hash=hash_password("a-long-password"))  # fmt: skip
    await store.save(u)
    got = await store.by_username("GTEST-USER")
    assert got is not None and got.role == "sre" and verify_password("a-long-password", got.password_hash)
    got.role, got.email = "operator", None
    await store.save(got)
    assert (await store.get("GTEST-USR-1")).role == "operator"
    assert await store.delete("GTEST-USR-1")
    assert await store.get("GTEST-USR-1") is None
    left = await graph.read("MATCH (p:Person {id: 'GTEST-USR-1'}) RETURN p.password_hash AS h, p.deleted_at AS d")
    assert left and left[0]["h"] is None and left[0]["d"] is not None  # the Person stays for audit, no credentials
