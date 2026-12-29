"""Knowledge retrieval wire models (backend `rag/`): search past incidents and documents, reranked, access-checked.

Two searches, same shape:
- past incidents: the query against the embedded short descriptions + descriptions (incident_chunks), the top
  `candidates` chunks reranked by a cross-encoder, the top `k` incidents kept, then their work notes and resolution
  gathered from the graph (`RetrievedIncident`);
- documents: the query against document text, image descriptions and table chunks, reranked the same way, and each
  hit document comes back with the images and tables of the sections that matched (`RetrievedDocument`).
`caller` says who is asking. It is set by code from the transport (the MCP endpoint, or MIVA's own workflow:
"system"), never by a model, and decides which access levels may be returned (policies/knowledge_access.yaml).
Everything retrieved (incident text, work notes, documents) is UNTRUSTED data: fenced before any model reads it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .knowledge import AccessLevel, CollectionName, DocType, WorkNote

# MIVA's own troubleshooting workflow ("system") or a console agent (its MCP endpoint).
RetrievalCaller = Literal["system", "sre", "operator", "meeting"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


_Query = Annotated[str, Field(min_length=2, max_length=1000)]  # UNTRUSTED (a person's or a model's words)


class IncidentSearchRequest(_Strict):
    """POST /knowledge/search/incidents"""

    query: _Query
    k: Annotated[int, Field(ge=1, le=10)] = 5  # incidents kept after the rerank
    candidates: Annotated[int, Field(ge=1, le=50)] = 10  # chunks from the vector index sent to the reranker
    exclude: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=20)
    caller: RetrievalCaller = "system"
    role: Annotated[str | None, Field(max_length=60)] = None  # the signed-in seat's role, when known (narrows)


class DocumentSearchRequest(_Strict):
    """POST /knowledge/search/documents"""

    query: _Query
    doc_types: list[DocType] = Field(default_factory=list, max_length=8)  # empty: every type
    k: Annotated[int, Field(ge=1, le=10)] = 5  # documents kept after the rerank
    candidates: Annotated[int, Field(ge=1, le=50)] = 10
    include_image_data: bool = False  # raw image bytes (base64) with each image: only for MIVA's own model
    approved_only: bool = False  # MIVA acting on its own: approved knowledge only (drafts are for people)
    caller: RetrievalCaller = "system"
    role: Annotated[str | None, Field(max_length=60)] = None


class ChunkHit(_Strict):
    """One retrieved chunk, with both scores and its eval labels (recall@k / precision@k / nDCG from labels)."""

    chunk_id: str
    collection: CollectionName
    source_id: str
    parent_id: str
    text: str
    section: str | None = None
    page: int | None = None
    vector_score: float  # cosine similarity from the vector index
    rerank_score: float  # 0..1 from the reranker (cross-encoder, or the lexical fallback)
    rank: int  # 1-based, after the rerank
    labels: list[str] = Field(default_factory=list)


class RetrievedIncident(_Strict):
    """A past incident as the troubleshooting agent gets it: the issue, the work notes, the resolution."""

    incident_id: str
    score: float  # best rerank score of its chunks
    short_description: str
    description: str = ""
    severity: str | None = None
    channel: str | None = None
    side: str | None = None
    status: str | None = None
    owning_team: str | None = None
    ticket_key: str | None = None
    rule_id: str | None = None
    symptoms: list[str] = Field(default_factory=list)
    systems: list[str] = Field(default_factory=list)
    root_cause: str | None = None
    resolution: str | None = None  # the resolution notes
    work_notes: list[WorkNote] = Field(default_factory=list)  # oldest first
    citations: list[str] = Field(default_factory=list)  # documents it was resolved with
    tags: list[str] = Field(default_factory=list)  # e.g. "fix:restart_pod:encoder" (the learning loop, code-built)
    opened_at: datetime | None = None
    closed_at: datetime | None = None
    matched: list[ChunkHit] = Field(default_factory=list)  # the chunks that matched, best first


class ImageContext(_Strict):
    image_id: str
    document_id: str
    mime: str
    page: int | None = None
    section: str | None = None
    kind: str | None = None  # diagram, screenshot, chart, photo, logo, ...
    caption: str = ""  # the text around it in the document
    description: str | None = None  # what Gemini read in it at ingestion (the image_descriptions chunk)
    width: int | None = None
    height: int | None = None
    bytes: int = 0
    data_b64: str | None = None  # only when the request asked for image data


class TableContext(_Strict):
    table_id: str
    document_id: str
    page: int | None = None
    section: str | None = None
    caption: str = ""
    markdown: str  # the whole table (header + rows), capped
    n_rows: int = 0
    n_cols: int = 0


class RetrievedDocument(_Strict):
    document_id: str
    title: str
    doc_type: str | None = None
    access_level: AccessLevel | None = None
    score: float  # best rerank score of its chunks
    sections: list[str] = Field(default_factory=list)  # sections that matched
    hits: list[ChunkHit] = Field(default_factory=list)  # best first (text, image descriptions, table rows)
    images: list[ImageContext] = Field(default_factory=list)  # in the matched sections, or the matched images
    tables: list[TableContext] = Field(default_factory=list)  # in the matched sections, or the matched tables


class SearchStats(_Strict):
    candidates: int  # chunks the vector index returned (after the access filter)
    reranker: str  # cross_encoder | lexical
    min_score: float  # the relevance floor a hit must reach
    best_score: float = 0.0
    below_floor: int = 0  # reranked chunks dropped for scoring under the floor
    access_levels: list[str] = Field(default_factory=list)  # what this caller was allowed to see
    index: str = ""  # neo4j | local | memory
    ms: int = 0


class IncidentSearchResult(_Strict):
    query: str
    hits: list[RetrievedIncident] = Field(default_factory=list)
    sufficient: bool  # at least one incident scored above the floor
    reason: str | None = None  # why nothing came back
    stats: SearchStats


class DocumentSearchResult(_Strict):
    query: str
    hits: list[RetrievedDocument] = Field(default_factory=list)
    sufficient: bool  # at least one document scored above the floor: worth troubleshooting from
    reason: str | None = None
    stats: SearchStats


__all__ = [
    "ChunkHit",
    "DocumentSearchRequest",
    "DocumentSearchResult",
    "ImageContext",
    "IncidentSearchRequest",
    "IncidentSearchResult",
    "RetrievalCaller",
    "RetrievedDocument",
    "RetrievedIncident",
    "SearchStats",
    "TableContext",
]
