"""Tagging, redaction, chunking, metadata labels and the graph schema (no network)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from miva_graph.knowledge import COLLECTIONS, schema_statements
from miva_ingestion.chunking import recursive_chunks, semantic_chunks, table_chunks, table_markdown
from miva_ingestion.embedding import HashEmbedder, document_text
from miva_ingestion.metadata import build, eval_split
from miva_ingestion.redact import redact
from miva_ingestion.tagging import Mentions, tag


def test_tagging_finds_channels_issues_systems_incidents_and_domains():
    m = tag("CH-04 side A lip-sync drift after the frame sync lost reference (see INC-2041); ch-07 was fine.")
    assert m.channels == {"CH-04", "CH-07"} and m.sides == {"A"} and m.incidents == {"INC-2041"}
    assert m.symptoms == {"lipsync"} and m.systems == {"frame_sync"} and m.domains == {"playout"}
    assert tag("blackbird flew over the silencer").symptoms == set()  # whole words only


def test_redaction_removes_contacts_and_secrets_but_not_broadcast_numbers():
    text, counts = redact("Call +44 20 7946 0000 or 555-0142, mail noc@example.test, password: hunter22")
    assert "[phone]" in text and "[email]" in text and "hunter22" not in text
    assert counts == {"email": 1, "password": 1, "phone": 2}
    clean = "1920 1080 at 25 fps, CH-04 since 10:02 on 2026-12-02, -23 LUFS, +160 ms, INC-2041"
    assert redact(clean) == (clean, {})


def test_recursive_chunks_respect_size_and_overlap():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(6))
    chunks = recursive_chunks(text, 400, 60)
    assert len(chunks) > 3 and all(len(c) <= 400 for c in chunks)
    assert recursive_chunks("   ", 400, 60) == []


async def test_semantic_chunks_break_where_the_topic_changes():
    a = " ".join(f"The encoder bitrate collapsed and continuity errors appeared in step {i}." for i in range(6))
    b = " ".join(f"Lunch is served in the canteen from noon on day {i} of the menu rotation." for i in range(6))
    chunks = await semantic_chunks(f"{a} {b}", HashEmbedder(256), percentile=80, buffer=1, min_chars=150, max_chars=900)
    assert len(chunks) >= 2
    assert "encoder" in chunks[0] and "canteen" in chunks[-1] and "canteen" not in chunks[0]
    assert all(len(c) <= 900 for c in chunks)


async def test_semantic_chunks_keep_short_text_whole():
    assert await semantic_chunks("One line. Two lines.", HashEmbedder(64), percentile=90, buffer=1, min_chars=200,
                                 max_chars=900) == ["One line. Two lines."]  # fmt: skip


def test_tables_become_row_groups_with_the_header_repeated():
    rows = [["Alarm", "After"]] + [[f"a{i}", f"{i} s"] for i in range(7)]
    chunks = table_chunks(rows, context="Doc — Thresholds", rows_per_chunk=3, max_cell=50)
    assert len(chunks) == 3 and all(c.startswith("Doc — Thresholds\n| Alarm | After |") for c in chunks)
    assert table_markdown([["a|b", "x" * 10]], 5).startswith("| a/b | xxxx…")


async def test_hash_embedder_is_deterministic_and_normalised():
    e = HashEmbedder(64)
    v1, v2 = await e.embed(["lip-sync drift on CH-04", "lip-sync drift on CH-04"])
    assert v1 == v2 and abs(sum(x * x for x in v1) - 1) < 1e-9
    assert document_text("", "x") == "title: none | text: x"


def test_chunk_metadata_carries_filters_relations_and_eval_labels():
    m = build(
        text="CH-04 lip-sync", chunk_id="INC-1:description:0", collection="incident_chunks", source_type="incident",
        source_id="INC-1", parent_id="INC-1", index=0, count=1, chunker="recursive", field="description",
        title="t", mentions=Mentions({"CH-04"}, {"A"}, {"lipsync"}, {"frame_sync"}, {"playout"}, set()),
        ingested_at=datetime(2026, 12, 2, tzinfo=UTC), embedding_model="m", embedding_dim=8, pipeline_version="1",
        test_fraction=0.2, severity="SEV2", owning_team="playout_sre",
    )  # fmt: skip
    assert m.incident_ids == ["INC-1"] and m.channels == ["CH-04"] and m.token_estimate == 4
    assert {"symptom:lipsync", "channel:CH-04", "system:frame_sync", "domain:playout", "incident:INC-1",
            "severity:SEV2", "team:playout_sre", "modality:text",
            "collection:incident_chunks"} <= set(m.labels)  # fmt: skip
    assert eval_split("INC-1", 0.2) == m.eval_split and eval_split("x", 0.0) == "dev" and eval_split("x", 1.0) == "test"


def test_schema_has_a_vector_index_per_collection_with_the_configured_dimension():
    stmts = schema_statements(768)
    assert [c.name for c in COLLECTIONS] == ["incident_chunks", "document_chunks", "image_descriptions", "table_chunks"]
    for c in COLLECTIONS:
        assert any(
            s.startswith(f"CREATE VECTOR INDEX {c.name} IF NOT EXISTS FOR (n:{c.label})") and "768" in s for s in stmts
        )
    assert all("IF NOT EXISTS" in s for s in stmts)
    with pytest.raises(ValueError):
        schema_statements(5000)
