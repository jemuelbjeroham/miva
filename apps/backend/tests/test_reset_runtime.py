"""`make reset-runtime`: runtime records go, knowledge, topology and sessions stay.

The graph part runs against a real Neo4j (skipped when none is reachable) on test-only nodes (ids GTEST-RESET-*),
and deletes only those: it never calls the full reset.
"""

from __future__ import annotations

import fakeredis
import pytest
from miva_backend.graphstore.reset import clear_redis, delete_incidents, runtime_incident_ids
from miva_config import settings
from miva_graph.client import GraphClient, GraphUnavailable

SEED = """
MERGE (i:Incident {id: 'GTEST-RESET-1'})
MERGE (ch:Channel {id: 'GTEST-RESET-CH'})
MERGE (i)-[:AFFECTS]->(ch)
MERGE (i)-[:HAS_PLAN]->(p:Plan {id: 'GTEST-RESET-P'})
MERGE (p)-[:HAS_STEP]->(ps:PlanStep {id: 'GTEST-RESET-PS'})
MERGE (i)-[:HAD_ACTION]->(a:Action {id: 'GTEST-RESET-A'})
MERGE (a)-[:PART_OF_PLAN]->(ps)
MERGE (a)-[:HAS_APPROVAL]->(:Approval {id: 'GTEST-RESET-AP'})
MERGE (i)-[:HAS_DECISION]->(:Decision {id: 'GTEST-RESET-D'})
MERGE (:Alarm {id: 'GTEST-RESET-AL'})-[:PART_OF]->(i)
MERGE (i)-[:TRACKED_IN]->(:Ticket {id: 'GTEST-RESET-T'})
MERGE (k:Incident {id: 'GTEST-RESET-K'})
MERGE (:IngestionRun {id: 'GTEST-RESET-RUN'})-[:INGESTED]->(k)
MERGE (k)-[:TRACKED_IN]->(:Ticket {id: 'GTEST-RESET-KT'})
MERGE (k)-[:AFFECTS]->(ch)
"""


@pytest.fixture
async def graph():
    try:
        g = await GraphClient.from_settings(settings()).__aenter__()
    except GraphUnavailable as e:
        pytest.skip(f"Neo4j not available: {e}")

    async def run(tx, q):
        await tx.run(q)

    await g.write(run, SEED)
    yield g
    await g.write(run, "MATCH (n) WHERE n.id STARTS WITH 'GTEST-RESET-' DETACH DELETE n")
    await g.__aexit__(None, None, None)


async def ids_left(g) -> set[str]:
    rows = await g.read("MATCH (n) WHERE n.id STARTS WITH 'GTEST-RESET-' RETURN n.id AS id")
    return {r["id"] for r in rows}


async def test_runtime_incidents_and_their_parts_go_knowledge_stays(graph):
    ids = await runtime_incident_ids(graph)
    assert "GTEST-RESET-1" in ids and "GTEST-RESET-K" not in ids  # the ingested one is knowledge

    deleted = await delete_incidents(graph, ["GTEST-RESET-1"])

    assert deleted == 8
    assert await ids_left(graph) == {"GTEST-RESET-K", "GTEST-RESET-KT", "GTEST-RESET-RUN", "GTEST-RESET-CH"}


async def test_nothing_to_delete():
    assert await delete_incidents(object(), []) == 0


async def test_redis_runtime_keys_go_sessions_and_other_apps_stay():
    r = fakeredis.FakeAsyncRedis(decode_responses=True)
    runtime = [
        "miva:inc:INC-1", "miva:inc:INC-1:timeline", "miva:open:probe_offline:CH-01", "miva:triage",
        "miva:triage:ids", "miva:incidents", "miva:activity", "miva:convs:sre", "miva:conv:CONV-1",
        "miva:conv:CONV-1:turns", "miva:leader:watcher",
    ]  # fmt: skip
    kept = ["miva:session:abc", "miva:user-sessions:USR-1", "lisa:conversation:x", "other:inc:1"]
    for k in runtime + kept:
        await r.set(k, "1")

    assert await clear_redis(r, "miva") == len(runtime)
    assert sorted(await r.keys("*")) == sorted(kept)


def test_the_prompt_never_shows_the_redis_password():
    from miva_backend.graphstore.reset import redis_where

    url = "rediss://:s3cret-token@10.0.0.5:6378/0?ssl_ca_certs=/var/run/x/REDIS_CA_PEM"
    assert redis_where(url) == "rediss://10.0.0.5:6378/0"
    assert redis_where("redis://localhost:6379") == "redis://localhost:6379"
