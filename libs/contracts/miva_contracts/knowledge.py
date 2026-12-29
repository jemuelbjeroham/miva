"""Knowledge ingestion wire models (apps/ingestion): what goes in (past incidents, documents), what each stored chunk
carries as metadata (filters, relations, eval labels), and what a run reports.

Text from tickets and documents is UNTRUSTED: it is chunked, embedded and stored as data, never acted on.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

CollectionName = Literal["incident_chunks", "document_chunks", "image_descriptions", "table_chunks"]
DocType = Literal["runbook", "handbook", "policy", "guide", "org", "vendor_manual", "incident_report", "other"]
Pipeline = Literal["incidents", "documents"]
Chunker = Literal["recursive", "semantic", "table_rows", "image_description"]
# Who may read a document (or a past incident) at retrieval, lowest first. policies/knowledge_access.yaml says which
# levels each caller (MIVA's own workflow, the SRE console, the operator console) and each seat role may see.
AccessLevel = Literal["general", "operations", "engineering", "restricted"]
ACCESS_LEVELS: tuple[str, ...] = ("general", "operations", "engineering", "restricted")

_Short = Annotated[str, Field(max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkNote(_Strict):
    """One work note (ticket comment) on an incident: who did or saw what, when. Stored in the graph (WorkNote nodes,
    NOTE_ON the Incident), never embedded; retrieval hands them to the troubleshooting agent with the incident."""

    at: datetime | None = None
    author: _Short | None = None  # a role or seat ("operator", "playout_sre"), never an email (redacted anyway)
    text: Annotated[str, Field(min_length=1, max_length=4000)]


class IncidentRecord(_Strict):
    """A past incident / ticket. Only `short_description` and `description` are embedded; the rest goes to the graph
    as properties and relations (channel, issue, system, team, ticket, cited documents), work notes as WorkNote
    nodes."""

    incident_id: Annotated[str, Field(min_length=1, max_length=64)]
    short_description: Annotated[str, Field(min_length=3, max_length=300)]
    description: Annotated[str, Field(max_length=20000)] = ""
    source: Literal["learning_loop", "ticket_export", "manual"] = "ticket_export"
    ticket_key: Annotated[str | None, Field(max_length=64)] = None
    ticket_system: Literal["simulated", "jira", "servicenow"] | None = None
    status: Literal["open", "mitigated", "resolved", "closed"] = "closed"
    severity: Literal["SEV1", "SEV2", "SEV3", "SEV4"] | None = None
    priority: Literal["low", "medium", "high", "critical"] | None = None
    channel: Annotated[str | None, Field(max_length=40)] = None
    side: Literal["A", "B"] | None = None
    fault_domain: Literal["source", "playout", "monitoring"] | None = None
    owning_team: _Short | None = None
    rule_id: _Short | None = None  # the detector rule that opened it, if any
    symptoms: list[_Short] = Field(default_factory=list, max_length=20)  # lipsync, black, silence, ...
    systems: list[_Short] = Field(default_factory=list, max_length=20)  # encoder, playout, frame_sync, ...
    root_cause: Annotated[str | None, Field(max_length=2000)] = None
    resolution: Annotated[str | None, Field(max_length=4000)] = None  # the resolution notes
    work_notes: list[WorkNote] = Field(default_factory=list, max_length=100)  # oldest first
    plan_summary: Annotated[str | None, Field(max_length=4000)] = None
    citations: list[_Short] = Field(default_factory=list, max_length=20)  # runbook / document ids used
    opened_at: datetime
    closed_at: datetime | None = None
    reviewed_by: _Short | None = None
    tags: list[_Short] = Field(default_factory=list, max_length=20)
    access_level: AccessLevel | None = None  # None: knowledge.incident_access_level


class DocumentIngestRequest(_Strict):
    """POST /ingest/documents: a file (or a folder of them) under the service's docs root."""

    path: Annotated[str, Field(min_length=1, max_length=500)]  # relative to knowledge.docs_root
    doc_type: DocType | None = None  # None: from the file's front matter, else "other"
    title: _Short | None = None
    tags: list[_Short] = Field(default_factory=list, max_length=20)
    access_level: AccessLevel | None = None  # None: front matter `access_level`, else the default for the doc_type
    force: bool = False  # re-ingest even when the content hash is unchanged


class ChunkMetadata(_Strict):
    """Stored on every chunk in every collection. Filters, relations and eval labels all come from here."""

    chunk_id: str
    collection: CollectionName
    source_type: Literal["incident", "document"]
    source_id: str  # incident id / document id
    parent_id: str  # incident / document / image / table id the chunk belongs to
    chunk_index: int
    chunk_count: int
    chunker: Chunker
    field: Literal["short_description", "description", "text", "image", "table"]
    title: str
    section: str | None = None  # heading path, e.g. "Escalation > Out of hours"
    page: int | None = None
    doc_type: DocType | None = None
    access_level: AccessLevel = "operations"  # retrieval filters on it (policies/knowledge_access.yaml)
    approved: bool = True  # front matter `status: draft` / `approved: false`: never used for automated decisions
    channels: list[str] = Field(default_factory=list)
    sides: list[str] = Field(default_factory=list)
    symptoms: list[str] = Field(default_factory=list)
    systems: list[str] = Field(default_factory=list)
    fault_domains: list[str] = Field(default_factory=list)
    incident_ids: list[str] = Field(default_factory=list)  # incidents this chunk is about or mentions
    severity: str | None = None
    owning_team: str | None = None
    ticket_key: str | None = None
    occurred_at: datetime | None = None  # when the incident opened (documents: None)
    ingested_at: datetime
    content_sha256: str
    char_count: int
    token_estimate: int
    embedding_model: str
    embedding_dim: int
    pipeline_version: str
    labels: list[str] = Field(default_factory=list)  # "symptom:lipsync", "channel:CH-04", ... (eval relevance)
    eval_split: Literal["dev", "test"] = "dev"  # stable per source: tune on dev, report recall@k on test


class IngestResult(_Strict):
    run_id: str
    pipeline: Pipeline
    source_id: str
    status: Literal["ingested", "unchanged", "failed", "dry_run"]
    chunks: dict[CollectionName, int] = Field(default_factory=dict)
    images: int = 0
    tables: int = 0
    mentions: dict[str, list[str]] = Field(default_factory=dict)  # channels / symptoms / systems / incidents
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    ms: int = 0


class IngestionRun(_Strict):
    run_id: str
    pipeline: Pipeline
    trigger: Literal["cli", "api", "learning_loop"]
    started_at: datetime
    finished_at: datetime | None = None
    status: Literal["running", "done", "partial", "failed"] = "running"
    sources: int = 0
    ingested: int = 0
    unchanged: int = 0
    failed: int = 0
    chunks: dict[CollectionName, int] = Field(default_factory=dict)
    results: list[IngestResult] = Field(default_factory=list)


class KnowledgeStats(_Strict):
    collections: dict[CollectionName, int]
    nodes: dict[str, int]
    relationships: int
    embedding_model: str
    embedding_dim: int


# ------------------------------------------------------------------ the learning loop
def same_issue(
    a_systems: list[str], a_symptoms: list[str], a_rule: str | None,
    b_systems: list[str], b_symptoms: list[str], b_rule: str | None,
) -> bool:  # fmt: skip
    """Two incidents are the same issue when the same kind of system failed (the system that was fixed: encoder,
    playout, ...) and they share the detector rule or at least one symptom. The channel never counts: the same
    fault on another channel is the same issue. Code, no model; used by the learning loop and the troubleshooting
    agent alike."""
    if not a_systems or not b_systems or a_systems[0] != b_systems[0]:
        return False
    return bool(a_rule and a_rule == b_rule) or bool(set(a_symptoms) & set(b_symptoms))


class KnownIssue(_Strict):
    """A learned incident the new one is the same issue as."""

    incident_id: str
    short_description: str
    channels: list[str] = Field(default_factory=list)  # every channel it has affected so far
    ticket_key: str | None = None
    rule_id: str | None = None
    systems: list[str] = Field(default_factory=list)
    symptoms: list[str] = Field(default_factory=list)
    resolution: str | None = None
    occurrences: int = 1


class LearningOutcome(_Strict):
    """POST /learn/incident: what the learning loop did with a closed incident."""

    incident_id: str
    decision: Literal["known", "new", "updated"]  # updated: this incident was learned before (re-closed)
    same_as: KnownIssue | None = None  # known: the learned incident it matches
    channel_linked: str | None = None  # known: the channel added to it (AFFECTS)
    facts: dict[str, str] = Field(default_factory=dict)  # what was extracted: channel, symptoms, system, ticket, ...
    graph: list[str] = Field(default_factory=list)  # nodes / relations written, e.g. "Channel CH-07 (AFFECTS)"
    chunks: int = 0  # chunks embedded and tied to the Incident node
    run: IngestionRun | None = None


class LearnedIncident(_Strict):
    """GET /knowledge/incidents: one learned incident (to see, or forget, what MIVA knows)."""

    incident_id: str
    short_description: str
    source: str | None = None
    channels: list[str] = Field(default_factory=list)
    systems: list[str] = Field(default_factory=list)
    chunks: int = 0
    recurrences: list[str] = Field(default_factory=list)  # incidents recorded as the same issue
    ingested_at: datetime | None = None


class ForgetOutcome(_Strict):
    """DELETE /knowledge/incidents/{id}: the incident's knowledge removed (chunks, work notes, relations); its
    history (the Incident node the incident archive keeps) stays."""

    incident_id: str
    forgotten: bool
    chunks: int = 0
    work_notes: int = 0
    unlinked: list[str] = Field(default_factory=list)  # recurrences no longer tied to it
