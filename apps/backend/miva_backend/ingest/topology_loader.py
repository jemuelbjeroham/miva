"""Topology loader: the estate's inventory (system of record) -> the graph (versioned) -> the correlator's cache.

Dev: the simulator's GET /inventory/topology (the CMDB stand-in); prod: a CMDB / inventory adapter behind the same
`TopologySource` port. Never hand-maintained. Polled every `refresh_s`; the graph and the cache change only when the
inventory's `version` changes. If the inventory is unreachable at startup, the last version in the graph is used.
The only writer of topology nodes and edges.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

import httpx
from miva_contracts.estate import Topology
from miva_observability import get_logger

from ..correlator.topology import TopologyCache
from ..graphstore.topology import TopologyRepo

log = get_logger(__name__)


class TopologySource(Protocol):
    async def fetch(self) -> Topology: ...


class SimulatorInventory:
    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None, timeout_s: float = 5.0) -> None:
        self.http = client or httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s)

    async def fetch(self) -> Topology:
        r = await self.http.get("/inventory/topology")
        r.raise_for_status()
        return Topology.model_validate(r.json())

    async def aclose(self) -> None:
        await self.http.aclose()


class TopologyLoader:
    def __init__(
        self,
        source: TopologySource,
        repo: TopologyRepo | None,
        on_change: Callable[[TopologyCache], None],
        *,
        refresh_s: float = 60.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.source, self.repo, self.on_change, self.refresh_s, self.clock = source, repo, on_change, refresh_s, clock
        self.version: str | None = None

    async def load_once(self) -> bool:
        """Fetch the inventory; on a new version: sync the graph, rebuild the cache. True when it changed."""
        try:
            topo = await self.source.fetch()
        except Exception as e:  # noqa: BLE001 - fall back to the graph's last version
            log.warning("topology inventory unreachable", extra={"error": type(e).__name__})
            if self.version is None and self.repo is not None:
                try:
                    stored = await self.repo.load()
                except Exception:  # noqa: BLE001
                    stored = None
                if stored is not None:
                    self.version = stored.version
                    self.on_change(TopologyCache(stored))
                    log.info("topology loaded from the graph", extra={"version": stored.version})
                    return True
            return False
        if topo.version == self.version:
            return False
        if self.repo is not None:
            try:
                await self.repo.sync(topo, self.clock())
            except Exception:  # noqa: BLE001 - the cache still updates; the graph catches up next version
                log.error("topology not written to the graph", exc_info=True)
        self.version = topo.version
        self.on_change(TopologyCache(topo))
        log.info("topology loaded", extra={"version": topo.version, "nodes": len(topo.nodes), "edges": len(topo.edges)})
        return True

    async def run(self) -> None:
        while True:
            await self.load_once()
            await asyncio.sleep(self.refresh_s)
