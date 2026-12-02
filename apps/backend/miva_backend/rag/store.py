"""Knowledge for the troubleshooting agent: approved runbooks (and later screenshots / transcripts).

`LocalKnowledgeBase`: markdown files in `rag/seed/` with a small front matter, ranked by rule id, fault domain and
word overlap. Only `approved: true` documents are ever returned. Retrieval (`rag/retriever.py`) reads them through
`LocalKnowledgeIndex` when no Neo4j is configured; with Neo4j, the same runbooks are ingested by the ingestion
service (make ingest-docs) and searched through the vector indexes instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import yaml
from miva_observability import get_logger

log = get_logger(__name__)

_WORD = re.compile(r"[a-z0-9]{3,}")


@dataclass
class KnowledgeDoc:
    id: str
    title: str
    body: str
    kind: str = "runbook"
    rule_ids: list[str] = field(default_factory=list)
    fault_domain: str | None = None
    approved: bool = False
    access_level: str | None = None  # None: knowledge.default_access_levels for its kind

    def steps(self) -> list[str]:
        return [m.group(1).strip() for m in re.finditer(r"^\s*\d+\.\s+(.+)$", self.body, re.M)]


class KnowledgeBase(Protocol):
    async def search(
        self, text: str, *, rule_id: str | None, fault_domain: str | None, k: int
    ) -> list[KnowledgeDoc]: ...


def parse_doc(text: str) -> KnowledgeDoc:
    if not text.startswith("---"):
        raise ValueError("missing front matter")
    _, fm, body = text.split("---", 2)
    meta = yaml.safe_load(fm) or {}
    return KnowledgeDoc(body=body.strip(), **{k: v for k, v in meta.items() if k in KnowledgeDoc.__dataclass_fields__})


class LocalKnowledgeBase:
    def __init__(self, docs: list[KnowledgeDoc]) -> None:
        self.docs = [d for d in docs if d.approved]
        log.info(
            "knowledge loaded", extra={"approved": len(self.docs), "skipped_unapproved": len(docs) - len(self.docs)}
        )

    @classmethod
    def from_dir(cls, path: Path) -> LocalKnowledgeBase:
        return cls([parse_doc(p.read_text()) for p in sorted(path.glob("*.md"))] if path.is_dir() else [])

    async def search(self, text: str, *, rule_id: str | None, fault_domain: str | None, k: int) -> list[KnowledgeDoc]:
        words = set(_WORD.findall(text.lower()))

        def score(d: KnowledgeDoc) -> float:
            overlap = len(words & set(_WORD.findall(f"{d.title} {d.body}".lower())))
            return (
                (5 if rule_id and rule_id in d.rule_ids else 0)
                + (2 if d.fault_domain == fault_domain else 0)
                + (overlap / 10)
            )

        ranked = sorted(((score(d), d) for d in self.docs), key=lambda x: x[0], reverse=True)
        floor = 2 if rule_id or fault_domain else 0.5  # free text (someone asking): 5 shared words
        hits = [d for s, d in ranked if s >= floor][:k]
        log.debug("knowledge search", extra={"rule_id": rule_id, "hits": [d.id for d in hits]})
        return hits
