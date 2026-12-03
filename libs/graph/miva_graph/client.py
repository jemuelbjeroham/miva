"""Async Neo4j access: one driver per process, transactions with retry on transient errors, the schema on startup.

    async with GraphClient.from_settings(cfg) as g:
        await g.ensure_schema(cfg.knowledge.embedding_dim)
        await g.write(fn, ...)        # one managed write transaction (retried by the driver on transient errors)
        rows = await g.read("MATCH ... RETURN ...", params)
The password comes from .env (NEO4J_PASSWORD) only.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from miva_config import Settings
from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncManagedTransaction

from .knowledge import schema_statements
from .operations import operations_statements

log = logging.getLogger(__name__)
logging.getLogger("neo4j.notifications").setLevel(logging.WARNING)  # "index already exists" on every start
T = TypeVar("T")


class GraphUnavailable(RuntimeError):
    pass


class GraphClient:
    def __init__(self, driver: AsyncDriver, database: str) -> None:
        self.driver, self.database = driver, database

    @classmethod
    def from_settings(cls, cfg: Settings) -> GraphClient:
        k = cfg.knowledge
        if cfg.neo4j_password is None:
            raise GraphUnavailable("NEO4J_PASSWORD is not set in .env")
        driver = AsyncGraphDatabase.driver(
            k.neo4j_uri,
            auth=(k.neo4j_user, cfg.neo4j_password.get_secret_value()),
            connection_timeout=k.neo4j_timeout_s,
            max_transaction_retry_time=k.neo4j_timeout_s,
        )
        return cls(driver, k.neo4j_database)

    async def __aenter__(self) -> GraphClient:
        try:
            await self.driver.verify_connectivity()
        except Exception as e:  # noqa: BLE001
            await self.driver.close()
            raise GraphUnavailable(f"Neo4j unreachable: {type(e).__name__}: {e}"[:300]) from e
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.driver.close()

    async def ensure_schema(self, dim: int) -> None:
        t0 = time.perf_counter()
        stmts = schema_statements(dim) + operations_statements()
        async with self.driver.session(database=self.database) as s:
            for q in stmts:
                await (await s.run(q)).consume()
        log.info("graph schema ensured", extra={"statements": len(stmts), "dim": dim, "ms": _ms(t0)})

    async def write(self, fn: Callable[..., Awaitable[T]], *args: Any, **kw: Any) -> T:
        async with self.driver.session(database=self.database) as s:
            return await s.execute_write(fn, *args, **kw)

    async def read(self, query: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        async def _tx(tx: AsyncManagedTransaction) -> list[dict[str, Any]]:
            res = await tx.run(query, params or {})
            return [r.data() async for r in res]

        async with self.driver.session(database=self.database) as s:
            return await s.execute_read(_tx)


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
