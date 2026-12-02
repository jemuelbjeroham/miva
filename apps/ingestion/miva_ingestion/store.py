"""Where ingestion writes: the `KnowledgeStore` port, the write bundles the pipelines hand it, and an in-memory store.

A write is one source at a time and replaces what that source had before (its chunks, images, tables, relations),
so re-ingesting a changed document or an updated incident never leaves stale chunks behind. `source_hash` lets a
pipeline skip a source whose content has not changed.
Concrete stores: `MemoryKnowledgeStore` (tests, dry runs) here; `Neo4jKnowledgeStore` in neo4j_store.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

from miva_contracts.knowledge import ChunkMetadata, IncidentRecord, IngestionRun, KnowledgeStats

from .tagging import Mentions


@dataclass
class Chunk:
    meta: ChunkMetadata
    text: str
    embedding: list[float]


@dataclass
class ImageWrite:
    id: str
    data: bytes
    mime: str
    index: int
    sha256: str
    page: int | None
    section: str | None
    context: str
    width: int | None
    height: int | None
    kind: str | None = None  # what the describer saw: diagram, screenshot, chart, logo, ...
    description: Chunk | None = None  # None: not described (logo, or describing failed)


@dataclass
class TableWrite:
    id: str
    index: int
    page: int | None
    section: str | None
    context: str
    rows: list[list[str]]
    markdown: str
    chunks: list[Chunk] = field(default_factory=list)


@dataclass
class DocumentWrite:
    id: str
    title: str
    doc_type: str
    source_path: str
    mime: str
    sha256: str
    tags: list[str]
    run_id: str
    ingested_at: datetime
    chunks: list[Chunk]
    images: list[ImageWrite]
    tables: list[TableWrite]
    mentions: Mentions  # the whole document (ABOUT_* relations)
    access_level: str = "operations"  # on the Document, its images and tables (and every chunk's metadata)
    mention_counts: dict[str, dict[str, int]] = field(default_factory=dict)  # facet -> value -> chunks


@dataclass
class IncidentWrite:
    record: IncidentRecord
    sha256: str
    run_id: str
    ingested_at: datetime
    chunks: list[Chunk]
    mentions: Mentions


class KnowledgeStore(Protocol):
    async def ensure_schema(self) -> None: ...
    async def source_hash(self, kind: Literal["incident", "document"], source_id: str) -> str | None: ...
    async def write_incident(self, w: IncidentWrite) -> None: ...
    async def write_document(self, w: DocumentWrite) -> None: ...
    async def record_run(self, run: IngestionRun) -> None: ...
    async def stats(self) -> KnowledgeStats: ...
    async def chunk_metadata(self) -> list[ChunkMetadata]: ...
    async def aclose(self) -> None: ...


class MemoryKnowledgeStore:
    def __init__(self, embedding_model: str = "hash-embedder", dim: int = 768) -> None:
        self.embedding_model, self.dim = embedding_model, dim
        self.incidents: dict[str, IncidentWrite] = {}
        self.documents: dict[str, DocumentWrite] = {}
        self.runs: dict[str, IngestionRun] = {}

    async def ensure_schema(self) -> None:
        return None

    async def source_hash(self, kind: Literal["incident", "document"], source_id: str) -> str | None:
        w = (self.incidents if kind == "incident" else self.documents).get(source_id)
        return w.sha256 if w else None

    async def write_incident(self, w: IncidentWrite) -> None:
        self.incidents[w.record.incident_id] = w

    async def write_document(self, w: DocumentWrite) -> None:
        self.documents[w.id] = w

    async def record_run(self, run: IngestionRun) -> None:
        self.runs[run.run_id] = run

    def chunks(self) -> list[Chunk]:
        out = [c for w in self.incidents.values() for c in w.chunks]
        for d in self.documents.values():
            out += d.chunks
            out += [im.description for im in d.images if im.description]
            out += [c for t in d.tables for c in t.chunks]
        return out

    async def stats(self) -> KnowledgeStats:
        counts = {"incident_chunks": 0, "document_chunks": 0, "image_descriptions": 0, "table_chunks": 0}
        for c in self.chunks():
            counts[c.meta.collection] += 1
        images = sum(len(d.images) for d in self.documents.values())
        tables = sum(len(d.tables) for d in self.documents.values())
        return KnowledgeStats(
            collections=counts,  # type: ignore[arg-type]
            nodes={
                "Incident": len(self.incidents),
                "Document": len(self.documents),
                "DocImage": images,
                "DocTable": tables,
            },
            relationships=0,
            embedding_model=self.embedding_model,
            embedding_dim=self.dim,
        )

    async def chunk_metadata(self) -> list[ChunkMetadata]:
        return [c.meta for c in self.chunks()]

    async def aclose(self) -> None:
        return None
