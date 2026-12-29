"""Neo4j knowledge index: the vector indexes and the graph written by the ingestion service (apps/ingestion).

- Candidates: the query is embedded the way ingestion embedded the chunks (`miva_graph.embedding`, the
  "task: search result | query: …" prefix), then each collection's vector index is searched with the Cypher 25
  SEARCH clause. The index over-fetches (`overfetch` x n) and the access filter runs in the same query, so a chunk
  above the caller's levels never leaves Neo4j; the best `n` that pass are returned.
- Incidents: properties + work notes (WorkNote -[:NOTE_ON]-> Incident, in `seq` order), access-checked.
- Document extras: the DocImage / DocTable nodes of the matched sections (same document_id + section), and the ones
  whose description / rows matched, access-checked; raw image bytes only when asked.
Labels and index names come from `miva_graph.knowledge` (fixed strings); every value is a query parameter.
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any

from miva_contracts.knowledge import WorkNote
from miva_contracts.retrieval import ImageContext, RetrievedIncident, TableContext
from miva_graph.client import GraphClient
from miva_graph.embedding import Embedder, query_text
from miva_graph.knowledge import BY_NAME, INCIDENT_CHUNKS
from miva_observability import get_logger

from .index import DOCUMENT_COLLECTIONS, Candidate, DocumentExtras, DocumentWant

log = get_logger(__name__)

_CHUNK_FIELDS = (
    "k.id AS chunk_id, k.collection AS collection, k.source_id AS source_id, k.parent_id AS parent_id, "
    "k.text AS text, k.title AS title, k.field AS field, k.section AS section, k.page AS page, "
    "k.doc_type AS doc_type, k.access_level AS access_level, k.labels AS labels, score"
)
_INCIDENT_FIELDS = (
    "short_description", "description", "severity", "channel", "side", "status", "owning_team", "ticket_key",
    "rule_id", "symptoms", "systems", "root_cause", "resolution", "citations", "tags", "opened_at", "closed_at",
)  # fmt: skip


def _native(v: Any) -> Any:
    return v.to_native() if hasattr(v, "to_native") else v


class Neo4jKnowledgeIndex:
    name = "neo4j"

    def __init__(self, graph: GraphClient, embedder: Embedder, *, overfetch: int = 4) -> None:
        self.g, self.embedder, self.overfetch = graph, embedder, max(1, overfetch)

    async def _vector(self, query: str) -> list[float]:
        t0 = time.perf_counter()
        [v] = await self.embedder.embed([query_text(query)])
        log.debug("query embedded", extra={"model": self.embedder.model, "ms": _ms(t0)})
        return v

    async def _search(
        self, collection: str, v: list[float], n: int, levels: list[str], doc_types: list[str] | None = None,
        approved_only: bool = False,
    ) -> list[Candidate]:  # fmt: skip
        c = BY_NAME[collection]
        n, fetch = int(n), int(n) * self.overfetch  # ints only: they are written into the query text
        where = "k.access_level IN $levels" + (" AND k.doc_type IN $doc_types" if doc_types else "")
        where += " AND coalesce(k.approved, true)" if approved_only else ""
        rows = await self.g.read(
            f"CYPHER 25 MATCH (k:{c.label}) SEARCH k IN (VECTOR INDEX {c.name} FOR $v LIMIT {fetch}) SCORE AS score "
            f"WITH k, score WHERE {where} RETURN {_CHUNK_FIELDS} ORDER BY score DESC LIMIT {n}",
            {"v": v, "levels": levels, "doc_types": doc_types or []},
        )
        return [
            Candidate(
                chunk_id=r["chunk_id"],
                collection=r["collection"] or collection,
                source_id=r["source_id"],
                parent_id=r["parent_id"] or r["source_id"],
                text=r["text"] or "",
                vector_score=float(r["score"]),
                title=r["title"] or "",
                chunk_field=r["field"] or "text",
                section=r["section"],
                page=r["page"],
                doc_type=r["doc_type"],
                access_level=r["access_level"],
                labels=list(r["labels"] or []),
            )  # fmt: skip
            for r in rows
        ]

    async def incident_candidates(self, query: str, *, n: int, levels: list[str]) -> list[Candidate]:
        return await self._search(INCIDENT_CHUNKS.name, await self._vector(query), n, levels)

    async def document_candidates(
        self, query: str, *, n: int, levels: list[str], doc_types: list[str], approved_only: bool = False
    ) -> list[Candidate]:
        v = await self._vector(query)
        per = await asyncio.gather(
            *(self._search(c, v, n, levels, doc_types, approved_only) for c in DOCUMENT_COLLECTIONS)
        )
        merged = sorted((x for xs in per for x in xs), key=lambda x: x.vector_score, reverse=True)
        return merged[:n]

    async def incidents(self, ids: list[str], *, levels: list[str]) -> dict[str, RetrievedIncident]:
        if not ids:
            return {}
        proj = ", ".join(f".{f}" for f in _INCIDENT_FIELDS)
        rows = await self.g.read(
            "MATCH (i:Incident) WHERE i.id IN $ids AND i.access_level IN $levels "
            "AND NOT coalesce(i.placeholder, false) "
            "OPTIONAL MATCH (n:WorkNote)-[:NOTE_ON]->(i) WITH i, n ORDER BY n.seq "
            f"RETURN i.id AS id, i {{{proj}}} AS inc, collect(n {{.at, .author, .text}}) AS notes",
            {"ids": ids, "levels": levels},
        )
        out = {}
        for r in rows:
            inc = {k: _native(v) for k, v in r["inc"].items() if v is not None}
            notes = [WorkNote(**{k: _native(v) for k, v in n.items() if v is not None}) for n in r["notes"] if n]
            out[r["id"]] = RetrievedIncident(
                incident_id=r["id"], score=0.0, work_notes=notes,
                **{k: (list(v) if isinstance(v, list | tuple) else v) for k, v in inc.items()},
            )  # fmt: skip
        return out

    async def document_extras(
        self, wants: list[DocumentWant], *, levels: list[str], max_images: int, max_tables: int, with_data: bool
    ) -> dict[str, DocumentExtras]:
        if not wants:
            return {}
        docs = [
            {"id": w.document_id, "sections": w.sections, "images": w.image_ids, "tables": w.table_ids} for w in wants
        ]
        matched = "x.document_id = d.id AND x.access_level IN $levels AND (x.id IN {ids} OR x.section IN d.sections)"
        images, tables = await asyncio.gather(
            self.g.read(
                f"UNWIND $docs AS d MATCH (x:DocImage) WHERE {matched.format(ids='d.images')} "
                "OPTIONAL MATCH (x)<-[:DESCRIBES]-(k:ImageDescription) "
                "WITH d, x, k ORDER BY (x.id IN d.images) DESC, x.index "
                "RETURN d.id AS doc, x {.id, .mime, .page, .section, .kind, .context, .width, .height, .bytes} AS im, "
                "k.text AS description, CASE WHEN $with_data THEN x.data END AS data",
                {"docs": docs, "levels": levels, "with_data": with_data},
            ),
            self.g.read(
                f"UNWIND $docs AS d MATCH (x:DocTable) WHERE {matched.format(ids='d.tables')} "
                "WITH d, x ORDER BY (x.id IN d.tables) DESC, x.index "
                "RETURN d.id AS doc, x {.id, .page, .section, .context, .markdown, .n_rows, .n_cols} AS t",
                {"docs": docs, "levels": levels},
            ),
        )
        out: dict[str, DocumentExtras] = {w.document_id: DocumentExtras() for w in wants}
        for r in images:
            ex, im = out[r["doc"]], r["im"]
            if len(ex.images) >= max_images:
                continue
            data = r["data"]
            ex.images.append(
                ImageContext(
                    image_id=im["id"],
                    document_id=r["doc"],
                    mime=im.get("mime") or "image/png",
                    page=im.get("page"),
                    section=im.get("section"),
                    kind=im.get("kind"),
                    caption=(im.get("context") or "")[:600],
                    description=r["description"],
                    width=im.get("width"),
                    height=im.get("height"),
                    bytes=int(im.get("bytes") or 0),
                    data_b64=base64.b64encode(bytes(data)).decode() if with_data and data else None,
                )  # fmt: skip
            )
        for r in tables:
            ex, t = out[r["doc"]], r["t"]
            if len(ex.tables) < max_tables:
                ex.tables.append(
                    TableContext(
                        table_id=t["id"],
                        document_id=r["doc"],
                        page=t.get("page"),
                        section=t.get("section"),
                        caption=(t.get("context") or "")[:600],
                        markdown=t.get("markdown") or "",
                        n_rows=int(t.get("n_rows") or 0),
                        n_cols=int(t.get("n_cols") or 0),
                    )  # fmt: skip
                )
        return out

    async def document_body(self, document_id: str, *, levels: list[str]) -> str:
        rows = await self.g.read(
            "MATCH (k:DocChunk {source_id: $id}) WHERE k.access_level IN $levels "
            "RETURN k.text AS t ORDER BY k.chunk_index",
            {"id": document_id, "levels": levels},
        )
        return "\n".join(r["t"] or "" for r in rows)

    async def aclose(self) -> None:
        return None  # the graph client belongs to the composition root (shared), which closes it


def _ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)
