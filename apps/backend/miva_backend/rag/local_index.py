"""Local knowledge index, for when no Neo4j is configured (knowledge.retrieval = "local", or no NEO4J_PASSWORD):
the approved runbook files (`rag/seed/`, `LocalKnowledgeBase`) and the local incident memory (closed incidents the
learning loop kept). No vectors: candidates are ranked by shared words, plus a boost when the query names the
detector rule a runbook / incident is about. The retriever's reranker and floors still apply on top, so the
troubleshooting flow (and "not enough supporting documents") behaves the same without the graph.
"""

from __future__ import annotations

import re

from miva_contracts.incident import PastIncident
from miva_contracts.knowledge import ACCESS_LEVELS, WorkNote
from miva_contracts.retrieval import RetrievedIncident

from ..learning.memory import LocalIncidentMemory
from .index import Candidate, DocumentExtras, DocumentWant
from .store import KnowledgeDoc, LocalKnowledgeBase

_WORD = re.compile(r"[a-z0-9_]{3,}")


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def _overlap(q: set[str], text: str, boost: bool) -> float:
    return round(min(1.0, len(q & _words(text)) / max(len(q), 1) + (0.5 if boost else 0.0)), 4)


def past_to_retrieved(p: PastIncident) -> RetrievedIncident:
    """A locally kept closed incident in the shape retrieval returns (its reviewed summary as the notes)."""
    s = p.summary
    notes = [WorkNote(author="bridge", text=w) for w in (s.what_worked if s else [])]
    return RetrievedIncident(
        incident_id=p.incident_id,
        score=0.0,
        short_description=(s.headline if s else p.issue)[:300],
        description=(s.what_happened if s else p.issue),
        severity=p.severity.value if p.severity else None,
        channel=p.channel,
        status="closed",
        owning_team=p.owning_team.value if p.owning_team else None,
        rule_id=p.rule_id,
        root_cause=s.root_cause if s else None,
        resolution=(s.resolution if s and s.resolution else None) or p.resolution_note,
        work_notes=notes,
        citations=list(p.citations),
        opened_at=p.opened_at,
        closed_at=p.closed_at,
    )


class LocalKnowledgeIndex:
    name = "local"

    def __init__(
        self,
        knowledge: LocalKnowledgeBase,
        memory: LocalIncidentMemory | None,
        *,
        default_levels: dict[str, str],
        incident_level: str = "operations",
    ) -> None:
        self.kb, self.memory = knowledge, memory
        self.default_levels, self.incident_level = default_levels, incident_level

    def level_of(self, d: KnowledgeDoc) -> str:
        lvl = d.access_level or self.default_levels.get(d.kind, "operations")
        return lvl if lvl in ACCESS_LEVELS else "restricted"

    async def incident_candidates(self, query: str, *, n: int, levels: list[str]) -> list[Candidate]:
        if self.memory is None or self.incident_level not in levels:
            return []
        q, low = _words(query), query.lower()
        out = []
        for p in self.memory.records.values():
            boost = bool(p.rule_id and p.rule_id in low)
            r = past_to_retrieved(p)
            out.append(
                Candidate(
                    chunk_id=f"{p.incident_id}:local",
                    collection="incident_chunks",
                    source_id=p.incident_id,
                    parent_id=p.incident_id,
                    text=f"{r.short_description}\n{r.description}",
                    vector_score=_overlap(q, p.text(), boost),
                    title=r.short_description,
                    chunk_field="description",
                    access_level=self.incident_level,
                    labels=[f"incident:{p.incident_id}"],
                )  # fmt: skip
            )
        return sorted(out, key=lambda c: -c.vector_score)[:n]

    async def document_candidates(
        self, query: str, *, n: int, levels: list[str], doc_types: list[str], approved_only: bool = False
    ) -> list[Candidate]:  # local runbooks are approved-only already (LocalKnowledgeBase)
        q, low = _words(query), query.lower()
        out = []
        for d in self.kb.docs:
            lvl = self.level_of(d)
            if lvl not in levels or (doc_types and d.kind not in doc_types):
                continue
            boost = any(r in low for r in d.rule_ids)
            out.append(
                Candidate(
                    chunk_id=f"{d.id}:local",
                    collection="document_chunks",
                    source_id=d.id,
                    parent_id=d.id,
                    text=d.body,
                    vector_score=_overlap(q, f"{d.title} {d.body}", boost),
                    title=d.title,
                    doc_type=d.kind,
                    access_level=lvl,
                    labels=[f"doc:{d.id}", f"doc_type:{d.kind}"],
                )  # fmt: skip
            )
        return sorted(out, key=lambda c: -c.vector_score)[:n]

    async def incidents(self, ids: list[str], *, levels: list[str]) -> dict[str, RetrievedIncident]:
        if self.memory is None or self.incident_level not in levels:
            return {}
        return {i: past_to_retrieved(self.memory.records[i]) for i in ids if i in self.memory.records}

    async def document_body(self, document_id: str, *, levels: list[str]) -> str:
        d = next((x for x in self.kb.docs if x.id == document_id), None)
        return d.body if d is not None and self.level_of(d) in levels else ""

    async def document_extras(
        self, wants: list[DocumentWant], *, levels: list[str], max_images: int, max_tables: int, with_data: bool
    ) -> dict[str, DocumentExtras]:
        return {w.document_id: DocumentExtras() for w in wants}  # runbook files: text only

    async def aclose(self) -> None:
        return None
