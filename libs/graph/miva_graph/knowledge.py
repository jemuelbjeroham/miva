"""The knowledge part of MIVA's graph: node labels, the four vector collections, and the schema statements.

Shared by ingestion (writes) and retrieval (the backend's rag/: reads), so both agree on names.

    (:Incident)<-[:CHUNK_OF]-(:IncidentChunk)                      collection incident_chunks (the two descriptions)
    (:Incident)<-[:NOTE_ON]-(:WorkNote {seq, at, author, text})     work notes: not embedded, read with the incident
    (:Document)<-[:CHUNK_OF]-(:DocChunk)-[:NEXT]->(:DocChunk)      collection document_chunks   (semantic text chunks)
    (:Document)<-[:IN_DOCUMENT]-(:DocImage)<-[:DESCRIBES]-(:ImageDescription)   collection image_descriptions
    (:Document)<-[:IN_DOCUMENT]-(:DocTable)<-[:PART_OF_TABLE]-(:TableChunk)       collection table_chunks
    every chunk ─[:MENTIONS]─▶ (:Channel) (:Symptom) (:System) (:Incident)
    (:Incident)─[:AFFECTS]─▶(:Channel) ─[:HAS_SYMPTOM]─▶(:Symptom) ─[:INVOLVES]─▶(:System)
               ─[:ORIGINATED_AT]─▶(:Component)
               ─[:OWNED_BY]─▶(:Team)    ─[:TRACKED_IN]─▶(:Ticket) ─[:CITES]─▶(:Document)
    (:Document)─[:ABOUT_CHANNEL|ABOUT_SYMPTOM|ABOUT_SYSTEM {mentions}]─▶ ...     (:IngestionRun) records each run
Every chunk node also carries the label `KnowledgeChunk`, its metadata as properties (filters) and `embedding`.
`access_level` is on every chunk, Document, DocImage and DocTable: retrieval filters on it inside the query.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Collection:
    name: str  # the vector index name (and what the contracts call the collection)
    label: str  # the chunk node label


INCIDENT_CHUNKS = Collection("incident_chunks", "IncidentChunk")
DOCUMENT_CHUNKS = Collection("document_chunks", "DocChunk")
IMAGE_DESCRIPTIONS = Collection("image_descriptions", "ImageDescription")
TABLE_CHUNKS = Collection("table_chunks", "TableChunk")
COLLECTIONS = (INCIDENT_CHUNKS, DOCUMENT_CHUNKS, IMAGE_DESCRIPTIONS, TABLE_CHUNKS)
BY_NAME = {c.name: c for c in COLLECTIONS}

CHUNK_LABEL = "KnowledgeChunk"
ENTITY_LABELS = ("Channel", "Symptom", "System", "Component", "Team", "Ticket")
SOURCE_LABELS = ("Incident", "WorkNote", "Document", "DocImage", "DocTable", "IngestionRun")


def schema_statements(dim: int) -> list[str]:
    """Idempotent constraints + indexes (IF NOT EXISTS). `dim` is the embedding size (config, not hard-coded)."""
    if not 1 <= dim <= 4096:
        raise ValueError("Neo4j vector indexes take 1..4096 dimensions")
    out = [
        f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE"
        for label in (*SOURCE_LABELS, *ENTITY_LABELS, CHUNK_LABEL, *(c.label for c in COLLECTIONS))
    ]
    out += [
        f"CREATE VECTOR INDEX {c.name} IF NOT EXISTS FOR (n:{c.label}) ON n.embedding "
        f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, `vector.similarity_function`: 'cosine'}}}}"
        for c in COLLECTIONS
    ]
    # hybrid retrieval later: keyword search over the same chunk text
    out.append(
        "CREATE FULLTEXT INDEX knowledge_text IF NOT EXISTS "
        f"FOR (n:{'|'.join(c.label for c in COLLECTIONS)}) ON EACH [n.text]"
    )
    # filters retrieval and evals use
    out += [
        f"CREATE INDEX {c.label.lower()}_source IF NOT EXISTS FOR (n:{c.label}) ON (n.source_id)" for c in COLLECTIONS
    ]
    out.append("CREATE INDEX incident_opened IF NOT EXISTS FOR (n:Incident) ON (n.opened_at)")
    out.append("CREATE INDEX document_type IF NOT EXISTS FOR (n:Document) ON (n.doc_type)")
    out.append(f"CREATE INDEX chunk_access IF NOT EXISTS FOR (n:{CHUNK_LABEL}) ON (n.access_level)")
    out.append("CREATE INDEX docimage_document IF NOT EXISTS FOR (n:DocImage) ON (n.document_id, n.section)")
    out.append("CREATE INDEX doctable_document IF NOT EXISTS FOR (n:DocTable) ON (n.document_id, n.section)")
    return out
