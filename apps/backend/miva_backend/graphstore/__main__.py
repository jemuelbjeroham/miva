"""Initialise MIVA's graph (`make graph-init`): schema (constraints, vector / full-text / range indexes for knowledge
and operations), then the estate's topology from the inventory (the simulator in dev), then a count of what is in
the graph. Idempotent: run it as often as you like. Knowledge is loaded separately (make ingest-incidents,
make ingest-docs: the ingestion service)."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime

from miva_config import settings
from miva_graph.client import GraphClient, GraphUnavailable
from miva_observability import Observability

from ..ingest.topology_loader import SimulatorInventory
from .topology import Neo4jTopologyRepo

LABELS = (
    "Channel", "Path", "Component", "Probe", "Source", "Incident", "WorkNote", "Document", "Symptom", "Alarm",
    "Decision", "Plan", "Action", "Change",
)  # fmt: skip


async def main() -> int:
    cfg = settings()
    async with Observability("graph-init", cfg):
        try:
            graph = await GraphClient.from_settings(cfg).__aenter__()
        except GraphUnavailable as e:
            print(f"Neo4j unavailable: {e}", file=sys.stderr)
            return 1
        try:
            await graph.ensure_schema(cfg.knowledge.embedding_dim)
            print("schema ensured")
            inventory = SimulatorInventory(cfg.simulator_url)
            try:
                topo = await inventory.fetch()
                out = await Neo4jTopologyRepo(graph).sync(topo, datetime.now(UTC))
                print(f"topology {topo.version} from {cfg.simulator_url}: {json.dumps(out)}")
            except Exception as e:  # noqa: BLE001
                print(f"topology not loaded ({type(e).__name__}): is the simulator running? (make sim)")
            finally:
                await inventory.aclose()
            counts = {x: (await graph.read(f"MATCH (n:{x}) RETURN count(n) AS n"))[0]["n"] for x in LABELS}
            print(json.dumps(counts, indent=2))
        finally:
            await graph.__aexit__(None, None, None)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
