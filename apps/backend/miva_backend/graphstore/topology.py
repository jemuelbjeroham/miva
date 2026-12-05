"""Topology in the graph: written by the topology loader only (one writer), read by the correlator's cache.

`sync(topology, at)` MERGEs every node by id and versions the edges: an edge that is new gets `valid_from = at`; a
current edge (valid_to null) that is no longer in the inventory gets `valid_to = at`. Nothing is deleted, so an
incident can be analysed against the topology as it was when it happened (`load(at)`).
Each repo owns one `scope` (the estate by default): it reads, closes and writes only that scope's edges and its own
TopologyVersion, so a second topology in the same graph (an integration test) never closes the estate's wiring.
Edges written before scopes existed have no `scope` property and belong to the estate.
Labels and relationship types come from a fixed whitelist (the `Topology` contract); values are parameters.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Protocol

from miva_contracts.estate import Topology, TopologyEdge, TopologyNode
from miva_graph.client import GraphClient
from miva_observability import get_logger
from neo4j import AsyncManagedTransaction

log = get_logger(__name__)
NODE_LABELS = ("Channel", "Path", "Component", "Probe", "Source")
REL_TYPES = ("HAS_PATH", "INCLUDES", "FEEDS", "MONITORS")
ESTATE = "current"  # the estate's scope; also the id of its TopologyVersion node
IN_SCOPE = f"coalesce(r.scope, '{ESTATE}') = $scope"


def _key(e: TopologyEdge) -> tuple[str, str, str, int | None]:
    return (e.src, e.dst, e.rel, e.order)


class TopologyRepo(Protocol):
    async def sync(self, topo: Topology, at: datetime) -> dict[str, int]: ...
    async def load(self, at: datetime | None = None) -> Topology | None: ...


class MemoryTopologyRepo:
    def __init__(self) -> None:
        self.current: Topology | None = None
        self.syncs = 0

    async def sync(self, topo: Topology, at: datetime) -> dict[str, int]:
        before = {_key(e) for e in self.current.edges} if self.current else set()
        after = {_key(e) for e in topo.edges}
        self.current, self.syncs = topo, self.syncs + 1
        return {"nodes": len(topo.nodes), "edges_added": len(after - before), "edges_closed": len(before - after)}

    async def load(self, at: datetime | None = None) -> Topology | None:
        return self.current


class Neo4jTopologyRepo:
    def __init__(self, graph: GraphClient, scope: str = ESTATE) -> None:
        self.g, self.scope = graph, scope

    async def sync(self, topo: Topology, at: datetime) -> dict[str, int]:
        t0 = time.perf_counter()
        label_of = {n.id: n.label for n in topo.nodes}
        rels = "|".join(REL_TYPES)
        current = await self.g.read(
            f"MATCH (a)-[r:{rels}]->(b) WHERE r.valid_to IS NULL AND {IN_SCOPE} "
            "RETURN a.id AS src, b.id AS dst, type(r) AS rel, r.order AS ord, elementId(r) AS eid",
            {"scope": self.scope},
        )
        have = {(r["src"], r["dst"], r["rel"], r["ord"]): r["eid"] for r in current}
        want = {_key(e): e for e in topo.edges if label_of.get(e.src) and label_of.get(e.dst)}
        closing = [eid for k, eid in have.items() if k not in want]
        adding = [e for k, e in want.items() if k not in have]

        async def tx(t: AsyncManagedTransaction) -> None:
            for label in NODE_LABELS:
                rows = [_node_row(n) for n in topo.nodes if n.label == label]
                if rows:
                    await t.run(f"UNWIND $rows AS r MERGE (n:{label} {{id: r.id}}) SET n += r.props", rows=rows)
            if closing:
                await t.run("MATCH ()-[r]->() WHERE elementId(r) IN $ids SET r.valid_to = $at", ids=closing, at=at)
            groups: dict[tuple[str, str, str], list[dict]] = {}
            for e in adding:
                groups.setdefault((e.rel, label_of[e.src], label_of[e.dst]), []).append(
                    {"src": e.src, "dst": e.dst, "order": e.order}
                )
            for (rel, la, lb), rows in groups.items():
                assert rel in REL_TYPES and la in NODE_LABELS and lb in NODE_LABELS  # whitelisted strings only
                await t.run(
                    f"UNWIND $rows AS e MATCH (a:{la} {{id: e.src}}), (b:{lb} {{id: e.dst}}) "
                    f"CREATE (a)-[r:{rel} {{valid_from: $at, scope: $scope}}]->(b) SET r.order = e.order",
                    rows=rows, at=at, scope=self.scope,
                )  # fmt: skip
            await t.run(
                "MERGE (v:TopologyVersion {id: $scope}) SET v.version = $v, v.loaded_at = $at",
                scope=self.scope, v=topo.version, at=at,
            )  # fmt: skip

        await self.g.write(tx)
        out = {"nodes": len(topo.nodes), "edges_added": len(adding), "edges_closed": len(closing)}
        log.info("topology synced to the graph", extra={**out, "version": topo.version, "ms": _ms(t0)})
        return out

    async def load(self, at: datetime | None = None) -> Topology | None:
        at = at or datetime.now(UTC)
        labels = " OR ".join(f"n:{x}" for x in NODE_LABELS)
        nodes = await self.g.read(
            f"MATCH (n) WHERE ({labels}) AND n.type IS NOT NULL "
            "RETURN n.id AS id, labels(n) AS labels, n.type AS type, n.name AS name, n.channel AS channel, "
            "n.side AS side"
        )
        rels = "|".join(REL_TYPES)
        edges = await self.g.read(
            f"MATCH (a)-[r:{rels}]->(b) WHERE r.valid_from <= $at AND (r.valid_to IS NULL OR r.valid_to > $at) "
            f"AND {IN_SCOPE} RETURN a.id AS src, b.id AS dst, type(r) AS rel, r.order AS ord",
            {"at": at, "scope": self.scope},
        )
        if not nodes:
            return None
        ver = await self.g.read("MATCH (v:TopologyVersion {id: $scope}) RETURN v.version AS v", {"scope": self.scope})
        out_nodes = []
        for n in nodes:
            label = next((x for x in n["labels"] if x in NODE_LABELS), None)
            if label:
                out_nodes.append(
                    TopologyNode(
                        id=n["id"],
                        label=label,
                        type=n["type"],
                        name=n["name"] or n["id"],  # type: ignore[arg-type]
                        channel=n["channel"],
                        side=n["side"],
                    )  # fmt: skip
                )
        return Topology(
            version=(ver[0]["v"] if ver else "unknown") or "unknown", generated_at=at, nodes=out_nodes,
            edges=[TopologyEdge(src=e["src"], dst=e["dst"], rel=e["rel"], order=e["ord"]) for e in edges],
        )  # fmt: skip


def _node_row(n: TopologyNode) -> dict:
    side = str(getattr(n.side, "value", n.side)) if n.side else None
    props = {"name": n.name, "type": n.type, "channel": n.channel, "side": side,
             "aliases_text": " ".join(x for x in (n.id, n.name) if x)}  # fmt: skip
    return {"id": n.id, "props": {k: v for k, v in props.items() if v is not None}}


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
