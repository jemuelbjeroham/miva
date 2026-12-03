"""Append-only audit log. In-memory for tests; the graph (Neo4j) in production (TODO)."""

from datetime import UTC, datetime
from typing import Any


class AuditLog:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def record(self, event: str, data: dict[str, Any]) -> None:
        self.entries.append({"ts": datetime.now(UTC).isoformat(), "event": event, **data})
