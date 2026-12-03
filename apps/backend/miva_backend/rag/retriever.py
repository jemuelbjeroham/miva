"""Knowledge retrieval: the two searches MIVA's agents use, on any `KnowledgeIndex`.

    query ─▶ caller's access levels (policies/knowledge_access.yaml; none ─▶ nothing)
          ─▶ vector index: top `candidates` chunks (access-filtered in the store)
          ─▶ reranker (cross-encoder) scores every (query, chunk) pair ─▶ drop chunks under the relevance floor
          ─▶ the best `k` sources (incidents / documents) in rerank order
          ─▶ gather around them by metadata:
               incidents: properties + work notes + resolution (source_id ─▶ Incident ─▶ WorkNote)
               documents: the images and tables of the matched sections, and the matched images / tables
`sufficient` is False when nothing reaches the floor: the troubleshooting agent then reports findings only.
Logged per search: caller, levels, candidates, kept, ids, best score, reranker, index, ms (never the query text).
"""

from __future__ import annotations

import asyncio
import time

from miva_config.config import KnowledgeSettings
from miva_contracts.retrieval import (
    ChunkHit,
    DocumentSearchRequest,
    DocumentSearchResult,
    IncidentSearchRequest,
    IncidentSearchResult,
    RetrievedDocument,
    SearchStats,
)
from miva_observability import get_logger

from .access import KnowledgeAccess
from .index import Candidate, DocumentWant, KnowledgeIndex
from .reranker import Reranker

log = get_logger(__name__)


def _hit(c: Candidate, score: float, rank: int) -> ChunkHit:
    return ChunkHit(
        chunk_id=c.chunk_id, collection=c.collection, source_id=c.source_id, parent_id=c.parent_id,  # type: ignore[arg-type]
        text=c.text, section=c.section, page=c.page, vector_score=round(c.vector_score, 4), rerank_score=score,
        rank=rank, labels=c.labels,
    )  # fmt: skip


def _top_sources(kept: list[tuple[float, Candidate]], k: int) -> list[str]:
    ids: list[str] = []
    for _, c in kept:
        if c.source_id not in ids:
            ids.append(c.source_id)
        if len(ids) == k:
            break
    return ids


class KnowledgeRetriever:
    def __init__(
        self, index: KnowledgeIndex, reranker: Reranker, access: KnowledgeAccess, cfg: KnowledgeSettings
    ) -> None:
        self.index, self.reranker, self.access, self.cfg = index, reranker, access, cfg

    @property
    def reranker_name(self) -> str:
        return getattr(self.reranker, "active", self.reranker).name

    async def _rerank(self, query: str, cands: list[Candidate]) -> list[tuple[float, Candidate]]:
        scores = await self.reranker.scores(query, [c.passage() for c in cands])
        return sorted(zip(scores, cands, strict=True), key=lambda x: (-x[0], -x[1].vector_score))

    def _stats(self, levels: list[str], n: int, floor: float, ranked, t0: float) -> SearchStats:
        return SearchStats(
            candidates=n, reranker=self.reranker_name, min_score=floor,
            best_score=ranked[0][0] if ranked else 0.0, below_floor=sum(1 for s, _ in ranked if s < floor),
            access_levels=levels, index=self.index.name, ms=_ms(t0),
        )  # fmt: skip

    # ------------------------------------------------------------------ past incidents
    async def search_incidents(self, req: IncidentSearchRequest) -> IncidentSearchResult:
        t0 = time.perf_counter()
        levels = self.access.levels(req.caller, req.role)
        floor = self.reranker.incident_floor
        if not levels:
            log.warning("incident search refused: no access", extra={"caller": req.caller, "role": req.role})
            return IncidentSearchResult(
                query=req.query, sufficient=False, reason="this caller may not read past incidents",
                stats=self._stats(levels, 0, floor, [], t0),
            )  # fmt: skip
        async with asyncio.timeout(self.cfg.search_timeout_s):
            cands = await self.index.incident_candidates(req.query, n=req.candidates, levels=levels)
            cands = [c for c in cands if c.source_id not in req.exclude]
            ranked = await self._rerank(req.query, cands)
            kept = [(s, c) for s, c in ranked if s >= floor]
            ids = _top_sources(kept, req.k)
            details = await self.index.incidents(ids, levels=levels)
        rank = {c.chunk_id: i for i, (_, c) in enumerate(ranked, 1)}
        hits = []
        for iid in ids:
            d = details.get(iid)
            if d is None:  # not readable at these levels, or a placeholder: never returned
                continue
            matched = [_hit(c, s, rank[c.chunk_id]) for s, c in kept if c.source_id == iid]
            hits.append(d.model_copy(update={"score": matched[0].rerank_score, "matched": matched}))
        stats = self._stats(levels, len(cands), floor, ranked, t0)
        reason = None if hits else _why_empty(len(cands), stats)
        log.info(
            "past incidents retrieved",
            extra={"caller": req.caller, "levels": levels, "candidates": len(cands), "kept_chunks": len(kept),
                   "incidents": [h.incident_id for h in hits], "best_score": stats.best_score, "floor": floor,
                   "reranker": stats.reranker, "index": stats.index, "ms": stats.ms},
        )  # fmt: skip
        return IncidentSearchResult(query=req.query, hits=hits, sufficient=bool(hits), reason=reason, stats=stats)

    # ------------------------------------------------------------------ documents
    async def search_documents(self, req: DocumentSearchRequest) -> DocumentSearchResult:
        t0 = time.perf_counter()
        levels = self.access.levels(req.caller, req.role)
        floor = self.reranker.doc_floor
        if not levels:
            log.warning("document search refused: no access", extra={"caller": req.caller, "role": req.role})
            return DocumentSearchResult(
                query=req.query, sufficient=False, reason="this caller may not read documents",
                stats=self._stats(levels, 0, floor, [], t0),
            )  # fmt: skip
        cfg = self.cfg
        async with asyncio.timeout(cfg.search_timeout_s):
            cands = await self.index.document_candidates(
                req.query,
                n=req.candidates,
                levels=levels,
                doc_types=list(req.doc_types),
                approved_only=req.approved_only,
            )
            ranked = await self._rerank(req.query, cands)
            kept = [(s, c) for s, c in ranked if s >= floor]
            ids = _top_sources(kept, req.k)
            wants = []
            for did in ids:
                mine = [c for _, c in kept if c.source_id == did]
                wants.append(
                    DocumentWant(
                        did,
                        sections=sorted({c.section for c in mine if c.section and c.collection == "document_chunks"}),
                        image_ids=[c.parent_id for c in mine if c.collection == "image_descriptions"],
                        table_ids=[c.parent_id for c in mine if c.collection == "table_chunks"],
                    )
                )
            extras = await self.index.document_extras(
                wants, levels=levels, max_images=cfg.max_section_images, max_tables=cfg.max_section_tables,
                with_data=req.include_image_data,
            )  # fmt: skip
        rank = {c.chunk_id: i for i, (_, c) in enumerate(ranked, 1)}
        hits = []
        for w in wants:
            mine = [(s, c) for s, c in kept if c.source_id == w.document_id]
            first = mine[0][1]
            ex = extras.get(w.document_id)
            hits.append(
                RetrievedDocument(
                    document_id=w.document_id,
                    title=first.title or w.document_id,
                    doc_type=first.doc_type,
                    access_level=first.access_level,
                    score=mine[0][0],  # type: ignore[arg-type]
                    sections=sorted({c.section for _, c in mine if c.section}),
                    hits=[_hit(c, s, rank[c.chunk_id]) for s, c in mine],
                    images=[
                        im.model_copy(update={"data_b64": None})
                        if im.data_b64 and im.bytes > cfg.image_data_max_bytes
                        else im
                        for im in (ex.images if ex else [])
                    ],
                    tables=[
                        t.model_copy(update={"markdown": t.markdown[: cfg.table_markdown_chars]})
                        for t in (ex.tables if ex else [])
                    ],
                )  # fmt: skip
            )
        stats = self._stats(levels, len(cands), floor, ranked, t0)
        reason = None if hits else _why_empty(len(cands), stats)
        log.info(
            "documents retrieved",
            extra={"caller": req.caller, "levels": levels, "candidates": len(cands), "kept_chunks": len(kept),
                   "documents": [h.document_id for h in hits], "images": sum(len(h.images) for h in hits),
                   "tables": sum(len(h.tables) for h in hits), "best_score": stats.best_score, "floor": floor,
                   "sufficient": bool(hits), "reranker": stats.reranker, "index": stats.index, "ms": stats.ms},
        )  # fmt: skip
        return DocumentSearchResult(query=req.query, hits=hits, sufficient=bool(hits), reason=reason, stats=stats)

    async def document_body(self, document_id: str, *, caller: str, role: str | None = None) -> str:
        levels = self.access.levels(caller, role)
        return await self.index.document_body(document_id, levels=levels) if levels else ""

    async def warm(self) -> bool:
        return await self.reranker.warm()

    async def aclose(self) -> None:
        await self.index.aclose()


def _why_empty(candidates: int, s: SearchStats) -> str:
    if candidates == 0:
        return "nothing in the knowledge base matched this search (at this caller's access levels)"
    return f"nothing relevant enough: best relevance {s.best_score:.2f} is under the floor {s.min_score:.2f}"


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
