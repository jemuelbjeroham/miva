"""In-memory knowledge index: brute-force cosine over chunk vectors, with the same metadata, access filter and
extras as the Neo4j index. For tests and the offline retrieval eval (evals/components/retrieval.py loads it from
the ingestion pipelines' output), so recall@k / precision@k / nDCG run with no Neo4j and no network.
"""

from __future__ import annotations

import base64
import math

from miva_contracts.knowledge import ChunkMetadata
from miva_contracts.retrieval import ImageContext, RetrievedIncident, TableContext
from miva_graph.embedding import Embedder, query_text

from .index import DOCUMENT_COLLECTIONS, Candidate, DocumentExtras, DocumentWant


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class MemoryKnowledgeIndex:
    name = "memory"

    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder
        self.chunks: list[tuple[ChunkMetadata, str, list[float]]] = []
        self.incident_rows: dict[str, tuple[str, RetrievedIncident]] = {}  # id -> (access level, details)
        self.images: list[tuple[str, ImageContext, bytes]] = []  # (access level, image, raw bytes)
        self.tables: list[tuple[str, TableContext]] = []

    # ------------------------------------------------------------------ loading
    def add_chunk(self, meta: ChunkMetadata, text: str, embedding: list[float]) -> None:
        self.chunks.append((meta, text, embedding))

    def add_incident(self, details: RetrievedIncident, access_level: str) -> None:
        self.incident_rows[details.incident_id] = (access_level, details)

    def add_image(self, image: ImageContext, access_level: str, data: bytes = b"") -> None:
        self.images.append((access_level, image, data))

    def add_table(self, table: TableContext, access_level: str) -> None:
        self.tables.append((access_level, table))

    # ------------------------------------------------------------------ KnowledgeIndex
    async def _ranked(self, query: str, collections: tuple[str, ...], n: int, levels: list[str],
                      doc_types: list[str] | None = None, approved_only: bool = False) -> list[Candidate]:  # fmt: skip
        [v] = await self.embedder.embed([query_text(query)])
        out = []
        for m, text, emb in self.chunks:
            if m.collection not in collections or m.access_level not in levels:
                continue
            if (doc_types and m.doc_type not in doc_types) or (approved_only and not m.approved):
                continue
            out.append(
                Candidate(
                    chunk_id=m.chunk_id,
                    collection=m.collection,
                    source_id=m.source_id,
                    parent_id=m.parent_id,
                    text=text,
                    vector_score=round(_cos(v, emb), 6),
                    title=m.title,
                    chunk_field=m.field,
                    section=m.section,
                    page=m.page,
                    doc_type=m.doc_type,
                    access_level=m.access_level,
                    labels=list(m.labels),
                )  # fmt: skip
            )
        return sorted(out, key=lambda c: (-c.vector_score, c.chunk_id))[:n]

    async def incident_candidates(self, query: str, *, n: int, levels: list[str]) -> list[Candidate]:
        return await self._ranked(query, ("incident_chunks",), n, levels)

    async def document_candidates(
        self, query: str, *, n: int, levels: list[str], doc_types: list[str], approved_only: bool = False
    ) -> list[Candidate]:
        return await self._ranked(query, DOCUMENT_COLLECTIONS, n, levels, doc_types, approved_only)

    async def document_body(self, document_id: str, *, levels: list[str]) -> str:
        texts = sorted((m.chunk_index, t) for m, t, _ in self.chunks
                       if m.source_id == document_id and m.collection == "document_chunks"
                       and m.access_level in levels)  # fmt: skip
        return "\n".join(t for _, t in texts)

    async def incidents(self, ids: list[str], *, levels: list[str]) -> dict[str, RetrievedIncident]:
        return {i: d for i in ids if (row := self.incident_rows.get(i)) and row[0] in levels for d in [row[1]]}

    async def document_extras(
        self, wants: list[DocumentWant], *, levels: list[str], max_images: int, max_tables: int, with_data: bool
    ) -> dict[str, DocumentExtras]:
        out = {}
        for w in wants:
            ex = DocumentExtras()

            def wanted(doc: str, xid: str, section: str | None, ids: list[str], w: DocumentWant = w) -> int:
                if doc != w.document_id:
                    return 0
                return 2 if xid in ids else (1 if section and section in w.sections else 0)

            ims = [(wanted(i.document_id, i.image_id, i.section, w.image_ids), i, d)
                   for lvl, i, d in self.images if lvl in levels]  # fmt: skip
            for _, im, data in sorted((x for x in ims if x[0]), key=lambda x: -x[0])[:max_images]:
                b64 = base64.b64encode(data).decode() if with_data and data else None
                ex.images.append(im.model_copy(update={"data_b64": b64}))
            tbs = [(wanted(t.document_id, t.table_id, t.section, w.table_ids), t)
                   for lvl, t in self.tables if lvl in levels]  # fmt: skip
            ex.tables = [t for _, t in sorted((x for x in tbs if x[0]), key=lambda x: -x[0])[:max_tables]]
            out[w.document_id] = ex
        return out

    async def aclose(self) -> None:
        return None
