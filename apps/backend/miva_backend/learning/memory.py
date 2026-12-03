"""Incident knowledge: the closed incidents the troubleshooting agent learns from.

`IncidentMemory`: closed, reviewed incidents kept locally, the fallback of retrieval (`rag/` over Neo4j) when no
graph is configured, with the same metadata as filters. Now:
- `LocalIncidentMemory`: ranked by rule id, fault domain, channel and word overlap. Persisted to a JSONL file
  when given a path (file I/O on the thread pool), so it survives restarts in local dev.
Only incidents a person reviewed get in: an approved summary or a resolution note written by whoever closed it.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Protocol

from miva_contracts.incident import PastIncident
from miva_observability import get_logger

log = get_logger(__name__)
_WORD = re.compile(r"[a-z0-9]{3,}")


class IncidentMemory(Protocol):
    async def ingest(self, record: PastIncident) -> None: ...
    async def search(
        self,
        text: str,
        *,
        rule_id: str | None,
        fault_domain: str | None,
        channel: str | None,
        exclude: str | None,
        k: int,
    ) -> list[PastIncident]: ...


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


class LocalIncidentMemory:
    def __init__(self, records: list[PastIncident] | None = None, path: Path | None = None) -> None:
        self.records: dict[str, PastIncident] = {r.incident_id: r for r in records or []}
        self.path = path
        self._lock = asyncio.Lock()

    @classmethod
    def load(cls, path: Path) -> LocalIncidentMemory:
        records: list[PastIncident] = []
        if path.is_file():
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    records.append(PastIncident.model_validate_json(line))
                except ValueError:
                    log.warning("skipped a bad incident knowledge line", extra={"path": str(path), "line": n})
        mem = cls(records, path)
        log.info("incident knowledge loaded", extra={"records": len(mem.records), "path": str(path)})
        return mem

    async def ingest(self, record: PastIncident) -> None:
        async with self._lock:
            self.records[record.incident_id] = record  # re-closing an incident replaces its record
            if self.path is not None:
                await asyncio.to_thread(self._append, record)
        log.info(
            "incident learned",
            extra={"incident_id": record.incident_id, "rule_id": record.rule_id, "summary": record.summary is not None},
        )

    def _append(self, record: PastIncident) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:  # later lines win on load
            f.write(record.model_dump_json() + "\n")

    async def search(
        self,
        text: str,
        *,
        rule_id: str | None,
        fault_domain: str | None,
        channel: str | None,
        exclude: str | None = None,
        k: int = 3,
    ) -> list[PastIncident]:
        words = _words(text)

        def score(r: PastIncident) -> float:
            overlap = len(words & _words(r.text()))
            return (
                (5 if rule_id and (r.rule_id == rule_id or rule_id in r.related_rules) else 0)
                + (2 if fault_domain and r.fault_domain and r.fault_domain.value == fault_domain else 0)
                + (1 if channel and r.channel == channel else 0)
                + overlap / 10
            )

        ranked = sorted(
            ((score(r), r) for r in self.records.values() if r.incident_id != exclude),
            key=lambda x: (x[0], x[1].closed_at),
            reverse=True,
        )
        floor = 2 if rule_id or fault_domain else 0.5  # free text (someone asking): 5 shared words
        hits = [r for s, r in ranked if s >= floor][:k]
        log.debug("incident knowledge search", extra={"rule_id": rule_id, "hits": [r.incident_id for r in hits]})
        return hits
