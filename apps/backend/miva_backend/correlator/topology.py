"""The estate's topology in memory (networkx), for T1: what feeds what, which components a channel path carries,
which probe watches it, and what a fault in one place takes down. Built from a `Topology` (the graph's current
version, or the inventory directly); rebuilt whenever the loader syncs a new version. Pure, no I/O.

    FEEDS     a -> b          signal flows from a to b (contribution link -> source -> playout -> ... -> encoder)
    INCLUDES  path -> comp     (order) the components a channel path owns
    HAS_PATH  channel -> path
    MONITORS  probe -> comp    the probe watching that component's output
"""

from __future__ import annotations

import networkx as nx
from miva_contracts.estate import Topology, TopologyNode


class TopologyCache:
    def __init__(self, topo: Topology) -> None:
        self.version = topo.version
        self.nodes: dict[str, TopologyNode] = {n.id: n for n in topo.nodes}
        self.feeds = nx.DiGraph()
        self.feeds.add_nodes_from(self.nodes)
        self.paths: dict[tuple[str, str], str] = {}  # (channel, side) -> path id
        self.includes: dict[str, list[tuple[int, str]]] = {}  # path -> [(order, component)]
        self.probe_of: dict[str, str] = {}  # component -> probe watching it
        self.source_of: dict[str, str] = {}  # component -> Source node that INCLUDES it (contribution tiles)
        for e in topo.edges:
            if e.rel == "FEEDS":
                self.feeds.add_edge(e.src, e.dst)
            elif e.rel == "HAS_PATH":
                p = self.nodes.get(e.dst)
                if p is not None and p.side is not None:
                    self.paths[(e.src, str(getattr(p.side, "value", p.side)))] = e.dst
            elif e.rel == "INCLUDES":
                if self.nodes.get(e.src) and self.nodes[e.src].label == "Source":
                    self.source_of[e.dst] = e.src
                else:
                    self.includes.setdefault(e.src, []).append((e.order or 0, e.dst))
            elif e.rel == "MONITORS":
                self.probe_of[e.dst] = e.src

    @classmethod
    def empty(cls) -> TopologyCache:
        from datetime import UTC, datetime

        return cls(Topology(version="empty", generated_at=datetime.now(UTC), nodes=[], edges=[]))

    def type_of(self, node_id: str) -> str | None:
        n = self.nodes.get(node_id)
        return n.type if n else None

    def path_of(self, channel: str, side: str) -> str | None:
        return self.paths.get((channel, side))

    def sides(self, channel: str) -> list[str]:
        return sorted(s for (c, s) in self.paths if c == channel)

    def own_chain(self, channel: str, side: str) -> list[str]:
        """The path's own components, upstream first (source, playout, frame_sync, audio, encoder)."""
        p = self.path_of(channel, side)
        return [c for _, c in sorted(self.includes.get(p, []))] if p else []

    def chain(self, channel: str, side: str) -> list[str]:
        """Everything that carries the path's picture, upstream first: shared contribution components included."""
        own = self.own_chain(channel, side)
        if not own:
            return []
        upstream = list(reversed(self.upstream(own[0], hops=6)))
        return upstream + own

    def probe(self, channel: str, side: str) -> str | None:
        own = self.own_chain(channel, side)
        return self.probe_of.get(own[-1]) if own else None

    def upstream(self, node: str, hops: int = 6) -> list[str]:
        """What feeds `node`, nearest first, along FEEDS (at most `hops` deep)."""
        out, frontier = [], [node]
        for _ in range(hops):
            nxt = [p for f in frontier if f in self.feeds for p in self.feeds.predecessors(f)]
            nxt = [p for p in dict.fromkeys(nxt) if p not in out and p != node]
            if not nxt:
                break
            out += nxt
            frontier = nxt
        return out

    def downstream_channels(self, node: str) -> list[str]:
        """Blast radius: the channels whose paths carry `node` or anything it feeds."""
        hit = {node} | (nx.descendants(self.feeds, node) if node in self.feeds else set())
        return sorted({ch for (ch, side), p in self.paths.items() if hit & set(self.chain(ch, side))})

    def downstream_paths(self, node: str) -> list[str]:
        hit = {node} | (nx.descendants(self.feeds, node) if node in self.feeds else set())
        return sorted(p for (ch, side), p in self.paths.items() if hit & set(self.chain(ch, side)))

    def contribution_source(self, component: str) -> str | None:
        """The contribution tile (Source node, e.g. LINK-1) a link component belongs to: its logs carry that id."""
        return self.source_of.get(component)
