"""The `KnowledgeIndex` port: where the retriever gets candidates and, through their metadata, everything around them.

Three implementations, chosen in the composition root (`application.py`):
- `Neo4jKnowledgeIndex` (neo4j_index.py): the four vector indexes + the graph the ingestion service wrote;
- `LocalKnowledgeIndex` (local_index.py): runbook files + the local incident memory, when no Neo4j is configured;
- `MemoryKnowledgeIndex` (memory_index.py): in-memory vectors, for tests and the offline retrieval eval.
Every method takes the caller's access `levels` and must apply them where the data lives: nothing above them is
returned. Candidate texts are UNTRUSTED.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from miva_contracts.retrieval import ImageContext, RetrievedIncident, TableContext

DOCUMENT_COLLECTIONS = ("document_chunks", "image_descriptions", "table_chunks")


@dataclass
class Candidate:
    """One chunk from the vector index (before the rerank)."""

    chunk_id: str
    collection: str
    source_id: str  # incident id / document id
    parent_id: str  # incident / document / DocImage / DocTable id
    text: str
    vector_score: float
    title: str = ""
    chunk_field: str = "text"  # short_description, description, text, image, table
    section: str | None = None
    page: int | None = None
    doc_type: str | None = None
    access_level: str | None = None
    labels: list[str] = field(default_factory=list)

    def passage(self) -> str:
        """What the reranker reads: the chunk with the title / section it belongs to."""
        if self.chunk_field == "short_description":
            return self.text
        head = " — ".join(x for x in (self.title, self.section) if x)
        return f"{head}\n{self.text}" if head else self.text


@dataclass
class DocumentWant:
    """What to gather around a hit document: the sections that matched, and the images / tables that matched."""

    document_id: str
    sections: list[str] = field(default_factory=list)
    image_ids: list[str] = field(default_factory=list)
    table_ids: list[str] = field(default_factory=list)


@dataclass
class DocumentExtras:
    images: list[ImageContext] = field(default_factory=list)
    tables: list[TableContext] = field(default_factory=list)


class KnowledgeIndex(Protocol):
    name: str

    async def incident_candidates(self, query: str, *, n: int, levels: list[str]) -> list[Candidate]: ...

    async def document_candidates(
        self, query: str, *, n: int, levels: list[str], doc_types: list[str], approved_only: bool = False
    ) -> list[Candidate]: ...

    async def document_body(self, document_id: str, *, levels: list[str]) -> str:
        """The document's text chunks in order (a runbook's full steps), at these levels only."""
        ...

    async def incidents(self, ids: list[str], *, levels: list[str]) -> dict[str, RetrievedIncident]:
        """Details + work notes per incident id (score 0, matched empty: the retriever fills those)."""
        ...

    async def document_extras(
        self, wants: list[DocumentWant], *, levels: list[str], max_images: int, max_tables: int, with_data: bool
    ) -> dict[str, DocumentExtras]: ...

    async def aclose(self) -> None: ...
