"""Clear MIVA's runtime records for a fresh test run (`make reset-runtime`): every incident MIVA opened itself (with its
alarms, decisions, plans, actions, approvals, meetings, reviews and tickets) from Neo4j, and the live state from Redis
(open incidents, open alarms, triage notices, the activity feed, console conversations, the watcher's leader lock).

Kept: the knowledge (incidents the ingestion loaded: the ones an IngestionRun INGESTED, with their work notes,
tickets and documents), the topology, symptoms, changes, users and sign-in sessions. Keys of other applications
sharing the Redis are never touched (only `<key_prefix>:` keys are).

Stop the backend first, or restart it after: it keeps a little state in memory. Asks before deleting unless --yes.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any
from urllib.parse import urlsplit

from miva_config import settings
from miva_graph.client import GraphClient, GraphUnavailable
from miva_observability import Observability, get_logger

log = get_logger(__name__)

# Redis key families that are runtime (under `<prefix>:`). Sessions (`session:`, `user-sessions:`) are kept.
REDIS_RUNTIME = (
    "inc:*",
    "open:*",
    "triage",
    "triage:*",
    "incidents",
    "activity",
    "convs:*",
    "conv:*",
    "leader:*",
    "history:*",
)

# Nodes that only exist for a runtime incident, reached from it by these relationships.
_INCIDENT_PARTS = """
MATCH (i:Incident) WHERE i.id IN $ids
OPTIONAL MATCH (i)-[:HAS_PLAN]->(p:Plan)
OPTIONAL MATCH (p)-[:HAS_STEP]->(ps:PlanStep)
OPTIONAL MATCH (i)-[:HAD_ACTION]->(a:Action)
OPTIONAL MATCH (a)-[:HAS_APPROVAL]->(ap:Approval)
OPTIONAL MATCH (i)-[:HAS_DECISION]->(d:Decision)
OPTIONAL MATCH (al:Alarm)-[:PART_OF]->(i)
OPTIONAL MATCH (i)-[:DISCUSSED_IN]->(m:Meeting)
OPTIONAL MATCH (i)-[:PRODUCED]->(r:Review)
OPTIONAL MATCH (i)-[:TRACKED_IN]->(k:Ticket)
  WHERE NOT EXISTS { (:IngestionRun)-[:INGESTED]->(:Incident)-[:TRACKED_IN]->(k) }
WITH collect(DISTINCT i) + collect(DISTINCT p) + collect(DISTINCT ps) + collect(DISTINCT a)
     + collect(DISTINCT ap) + collect(DISTINCT d) + collect(DISTINCT al) + collect(DISTINCT m)
     + collect(DISTINCT r) + collect(DISTINCT k) AS ns
UNWIND ns AS n
DETACH DELETE n
RETURN count(n) AS deleted
"""

# Runtime nodes left with no incident at all (an alarm episode that never became an incident, a half-written plan).
_ORPHANS = """
MATCH (n) WHERE (n:Alarm OR n:Decision OR n:Plan OR n:PlanStep OR n:Action OR n:Approval OR n:Meeting OR n:Review)
  AND NOT EXISTS { (n)-[*1..3]-(:Incident) }
DETACH DELETE n
RETURN count(n) AS deleted
"""


async def runtime_incident_ids(graph: Any) -> list[str]:
    """Incidents MIVA opened itself: every incident no ingestion run loaded."""
    rows = await graph.read(
        "MATCH (i:Incident) WHERE NOT EXISTS { (:IngestionRun)-[:INGESTED]->(i) } RETURN i.id AS id ORDER BY id"
    )
    return [r["id"] for r in rows]


async def delete_incidents(graph: Any, ids: list[str]) -> int:
    """Delete these incidents and the runtime nodes that belong to them; returns how many nodes went."""
    if not ids:
        return 0

    async def tx_fn(tx):
        res = await tx.run(_INCIDENT_PARTS, ids=ids)
        return (await res.single())["deleted"]

    return await graph.write(tx_fn)


async def delete_orphans(graph: Any) -> int:
    async def tx_fn(tx):
        return (await (await tx.run(_ORPHANS)).single())["deleted"]

    return await graph.write(tx_fn)


async def redis_runtime_keys(r: Any, prefix: str) -> list[str]:
    keys: set[str] = set()
    for pattern in REDIS_RUNTIME:
        async for k in r.scan_iter(match=f"{prefix}:{pattern}", count=500):
            keys.add(k if isinstance(k, str) else k.decode())
    return sorted(keys)


def redis_where(url: str) -> str:
    """Host, port and db of a Redis URL for the prompt: never its password or query (CA paths)."""
    u = urlsplit(url)
    return f"{u.scheme}://{u.hostname or 'localhost'}{f':{u.port}' if u.port else ''}{u.path or ''}"


async def clear_redis(r: Any, prefix: str) -> int:
    keys = await redis_runtime_keys(r, prefix)
    for i in range(0, len(keys), 500):
        await r.delete(*keys[i : i + 500])
    return len(keys)


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reset-runtime", description=__doc__.split("\n\n")[0])
    ap.add_argument("--yes", action="store_true", help="do not ask")
    args = ap.parse_args(argv)
    cfg = settings()
    import redis.asyncio as aioredis

    async with Observability("reset-runtime", cfg):
        r = aioredis.from_url(cfg.state.redis_url, decode_responses=True)
        try:
            graph = await GraphClient.from_settings(cfg).__aenter__()
        except GraphUnavailable as e:
            print(f"Neo4j unavailable: {e}", file=sys.stderr)
            await r.aclose()
            return 1
        try:
            ids = await runtime_incident_ids(graph)
            keys = await redis_runtime_keys(r, cfg.state.key_prefix)
            where = redis_where(cfg.state.redis_url)
            print(f"runtime incidents in Neo4j: {len(ids)}; runtime keys in Redis ({where}): {len(keys)}")
            if (
                not args.yes
                and (await asyncio.to_thread(input, "delete them? knowledge, topology and users are kept [y/N] "))
                .strip()
                .lower()
                != "y"
            ):
                print("nothing deleted")
                return 1
            nodes = await delete_incidents(graph, ids)
            orphans = await delete_orphans(graph)
            gone = await clear_redis(r, cfg.state.key_prefix)
            log.warning(
                "runtime records reset",
                extra={"incidents": len(ids), "graph_nodes": nodes + orphans, "redis_keys": gone},
            )
            print(f"deleted {len(ids)} incidents ({nodes + orphans} graph nodes) and {gone} Redis keys")
            print("restart the backend so it forgets what it held in memory")
        finally:
            await graph.__aexit__(None, None, None)
            await r.aclose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
