"""ChunkMetadata for every chunk: filter fields, relation fields and eval labels.

Labels are "<facet>:<value>" strings ("symptom:lipsync", "channel:CH-04", "doc:RB-MON-001", "incident:INC-2041").
Retrieval evals build relevance from them: a golden query labelled `symptom:lipsync` counts a retrieved chunk as
relevant when it carries that label, so recall@k / precision@k / MRR need no hand-marked chunk ids, and stay valid
when documents are re-chunked. `eval_split` is a stable hash of the source id: tune on dev, report on test.
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime
from typing import Any

from miva_contracts.knowledge import ChunkMetadata

from .tagging import Mentions


def eval_split(source_id: str, test_fraction: float) -> str:
    h = int(hashlib.sha1(source_id.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return "test" if h < test_fraction else "dev"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def labels_for(m: ChunkMetadata) -> list[str]:
    out = {
        f"collection:{m.collection}",
        f"source:{m.source_type}",
        f"field:{m.field}",
        f"{'incident' if m.source_type == 'incident' else 'doc'}:{m.source_id}",
    }
    out |= {f"channel:{c}" for c in m.channels}
    out |= {f"symptom:{i}" for i in m.symptoms}
    out |= {f"system:{s}" for s in m.systems}
    out |= {f"domain:{d}" for d in m.fault_domains}
    out |= {f"incident:{i}" for i in m.incident_ids}
    out.add(f"access:{m.access_level}")
    if m.doc_type:
        out.add(f"doc_type:{m.doc_type}")
    if m.severity:
        out.add(f"severity:{m.severity}")
    if m.owning_team:
        out.add(f"team:{m.owning_team}")
    out.add("modality:" + {"image": "image", "table": "table"}.get(m.field, "text"))
    return sorted(out)


def build(
    *,
    text: str,
    chunk_id: str,
    collection: str,
    source_type: str,
    source_id: str,
    parent_id: str,
    index: int,
    count: int,
    chunker: str,
    field: str,
    title: str,
    mentions: Mentions,
    ingested_at: datetime,
    embedding_model: str,
    embedding_dim: int,
    pipeline_version: str,
    test_fraction: float,
    **extra: Any,
) -> ChunkMetadata:
    incident_ids = set(mentions.incidents)
    if source_type == "incident":
        incident_ids.add(source_id)
    m = ChunkMetadata(
        chunk_id=chunk_id,
        collection=collection,  # type: ignore[arg-type]
        source_type=source_type,  # type: ignore[arg-type]
        source_id=source_id,
        parent_id=parent_id,
        chunk_index=index,
        chunk_count=count,
        chunker=chunker,  # type: ignore[arg-type]
        field=field,  # type: ignore[arg-type]
        title=title[:200],
        channels=sorted(mentions.channels),
        sides=sorted(mentions.sides),
        symptoms=sorted(mentions.symptoms),
        systems=sorted(mentions.systems),
        fault_domains=sorted(mentions.domains),
        incident_ids=sorted(incident_ids),
        ingested_at=ingested_at,
        content_sha256=sha(text),
        char_count=len(text),
        token_estimate=math.ceil(len(text) / 4),
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        pipeline_version=pipeline_version,
        eval_split=eval_split(source_id, test_fraction),  # type: ignore[arg-type]
        **extra,
    )
    return m.model_copy(update={"labels": labels_for(m)})
