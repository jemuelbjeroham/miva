"""Against a real Neo4j (make neo4j; NEO4J_PASSWORD in .env). Skipped when none is reachable.

Writes test-only sources (INC-TEST-*, a temporary document) and deletes them afterwards; shared entity nodes
(Channel, Symptom, System) are left, as ingestion leaves them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from miva_config import settings
from miva_contracts.knowledge import IncidentRecord
from miva_graph.client import GraphClient, GraphUnavailable
from miva_ingestion.embedding import HashEmbedder, document_text
from miva_ingestion.neo4j_store import Neo4jKnowledgeStore
from miva_ingestion.pipelines.documents import DocumentPipeline
from miva_ingestion.pipelines.incidents import IncidentPipeline

from .test_parsing import png

DIM = 768


@pytest.fixture
async def graph():
    cfg = settings()
    try:
        g = await GraphClient.from_settings(cfg).__aenter__()
    except GraphUnavailable as e:
        pytest.skip(f"Neo4j not available: {e}")
    store = Neo4jKnowledgeStore(g, embedding_model="hash-embedder", dim=DIM)
    await store.ensure_schema()
    yield g, store, cfg

    async def cleanup(tx):
        # The runs first: they are found through the test incidents deleted below.
        await tx.run("MATCH (r:IngestionRun)-[:INGESTED]->(n) WHERE n.id STARTS WITH 'INC-TEST-' DETACH DELETE r")
        await tx.run(
            "MATCH (n) WHERE n.id STARTS WITH 'INC-TEST-' OR n.id STARTS WITH 'TEST-DOC' OR n.id STARTS WITH 'T-TEST-' "
            "OR n.source_id STARTS WITH 'INC-TEST-' OR n.source_id STARTS WITH 'TEST-DOC' "
            "OR n.document_id STARTS WITH 'TEST-DOC' OR n.incident_id STARTS WITH 'INC-TEST-' DETACH DELETE n"
        )

    await g.write(cleanup)
    await g.__aexit__(None, None, None)


def record(**kw) -> IncidentRecord:
    return IncidentRecord(
        **{
            "incident_id": "INC-TEST-1",
            "short_description": "CH-04 A lip-sync drifting, audio late",
            "description": "Frame sync on CH-04 path A lost its reference; audio drifted to +150 ms. "
            "See RB-PLY-LIPSYNC.",
            "severity": "SEV2",
            "channel": "CH-04",
            "side": "A",
            "fault_domain": "playout",
            "owning_team": "playout_sre",
            "symptoms": ["lipsync"],
            "systems": ["frame_sync"],
            "ticket_key": "T-TEST-1",
            "ticket_system": "simulated",
            "citations": ["RB-PLY-LIPSYNC"],
            "root_cause": "Reference lost.",
            "resolution": "Restarted the frame sync.",
            "work_notes": [
                {"author": "operator", "text": "lips out of sync on CH-04 A"},
                {"author": "playout_sre", "text": "frame sync A unlocked; restarted it"},
            ],
            "opened_at": datetime(2026, 10, 2, 19, 41, tzinfo=UTC),
        }  # fmt: skip
        | kw
    )


async def test_incidents_land_as_nodes_chunks_relations_and_a_searchable_vector_index(graph):
    g, store, cfg = graph
    emb = HashEmbedder(DIM)
    pipe = IncidentPipeline(store, emb, cfg.knowledge)
    run = await pipe.ingest([record()])
    assert run.results[0].status == "ingested"
    rows = await g.read(
        "MATCH (i:Incident {id: 'INC-TEST-1'}) "
        "OPTIONAL MATCH (i)<-[:CHUNK_OF]-(k:IncidentChunk:KnowledgeChunk) WITH i, count(k) AS chunks "
        "RETURN chunks, i.root_cause AS rc, i.severity AS sev, "
        "[(i)-[:AFFECTS]->(c) | c.id] AS ch, [(i)-[:HAS_SYMPTOM]->(x) | x.id] AS symptoms, "
        "[(i)-[:ORIGINATED_AT]->(c) | c.id] AS comp, [(i)-[:TRACKED_IN]->(t) | t.id] AS ticket, "
        "[(i)-[:CITES]->(d) | d.id] AS cites, [(i)-[:OWNED_BY]->(t) | t.id] AS team"
    )
    r = rows[0]
    assert r["chunks"] == 2 and r["rc"] == "Reference lost." and r["sev"] == "SEV2"
    assert (r["ch"], r["symptoms"], r["comp"], r["ticket"], r["cites"], r["team"]) == (
        ["CH-04"], ["lipsync"], ["frame_sync-ch04-a"], ["T-TEST-1"], ["RB-PLY-LIPSYNC"], ["playout_sre"],
    )  # fmt: skip
    notes = await g.read(
        "MATCH (n:WorkNote)-[:NOTE_ON]->(i:Incident {id: 'INC-TEST-1'}) RETURN n.author AS a, i.access_level AS lvl "
        "ORDER BY n.seq"
    )
    assert [n["a"] for n in notes] == ["operator", "playout_sre"] and notes[0]["lvl"] == "operations"
    # re-ingesting a changed record replaces its chunks and notes, never duplicates them
    await pipe.ingest([record(description="Updated: the frame sync on CH-04 A drifted again.")])
    assert (await g.read("MATCH (k:IncidentChunk {source_id: 'INC-TEST-1'}) RETURN count(k) AS n"))[0]["n"] == 2
    assert (await g.read("MATCH (n:WorkNote {incident_id: 'INC-TEST-1'}) RETURN count(n) AS n"))[0]["n"] == 2
    # the vector index answers (Cypher 25 SEARCH clause)
    await g.read("CALL db.awaitIndexes(60)")
    [qv] = await emb.embed(
        [document_text("CH-04 A lip-sync drifting, audio late", "CH-04 A lip-sync drifting, audio late")]
    )
    hits = await g.read(
        "CYPHER 25 MATCH (k:IncidentChunk) SEARCH k IN (VECTOR INDEX incident_chunks FOR $v LIMIT 5) SCORE AS score "
        "RETURN k.id AS id, score",
        {"v": qv},
    )
    assert "INC-TEST-1:short_description:0" in [h["id"] for h in hits]
    metas = [m for m in await store.chunk_metadata() if m.source_id == "INC-TEST-1"]
    assert len(metas) == 2 and all("symptom:lipsync" in m.labels for m in metas)


async def test_documents_store_raw_images_tables_and_link_every_chunk(graph, tmp_path: Path):
    g, store, cfg = graph
    (tmp_path / "chart.png").write_bytes(png(300, 160))
    (tmp_path / "doc.md").write_text(
        "---\nid: TEST-DOC-1\ntitle: Test lip-sync guide\ndoc_type: guide\n---\n# Guide\n\n"
        "Lip-sync drift on CH-04 comes from the frame sync. Restart it after a changeover. See INC-TEST-1.\n\n"
        "| Offset | Severity |\n|---|---|\n| +45 ms | warning |\n| +100 ms | critical |\n\n"
        "![Lip-sync chart for CH-04](chart.png)\n"
    )
    pipe = DocumentPipeline(store, HashEmbedder(DIM), None, cfg.knowledge, root=tmp_path)
    run = await pipe.ingest([tmp_path / "doc.md"])
    assert run.results[0].status == "ingested", run.results[0].error
    r = (await g.read(
        "MATCH (d:Document {id: 'TEST-DOC-1'}) RETURN d.doc_type AS t, "
        "[(d)<-[:CHUNK_OF]-(k:DocChunk) | k.id] AS text, "
        "[(d)<-[:IN_DOCUMENT]-(im:DocImage) | im.bytes] AS img, "
        "[(d)<-[:IN_DOCUMENT]-(im:DocImage)<-[:DESCRIBES]-(x:ImageDescription) | x.id] AS desc, "
        "[(d)<-[:IN_DOCUMENT]-(t:DocTable)<-[:PART_OF_TABLE]-(x:TableChunk) | x.id] AS rows, "
        "[(d)-[:ABOUT_SYMPTOM]->(i) | i.id] AS symptoms, [(d)-[:ABOUT_CHANNEL]->(c) | c.id] AS ch, "
        "[(d)<-[:CHUNK_OF]-(:DocChunk)-[:MENTIONS]->(i:Incident) | i.id] AS incs"
    ))[0]  # fmt: skip
    assert r["t"] == "guide" and len(r["text"]) >= 1 and r["img"] and r["img"][0] > 0
    assert len(r["desc"]) == 1 and len(r["rows"]) == 1
    assert "lipsync" in r["symptoms"] and r["ch"] == ["CH-04"] and "INC-TEST-1" in r["incs"]
    data = (await g.read("MATCH (im:DocImage {document_id: 'TEST-DOC-1'}) RETURN im.data AS d"))[0]["d"]
    assert bytes(data)[:8] == b"\x89PNG\r\n\x1a\n"  # the raw image, as uploaded


async def test_learning_loop_links_the_same_issue_and_forget_removes_only_the_knowledge(graph):
    """On the graph: a recurrence adds AFFECTS to the learned incident (kept through its re-ingest) and a
    RECURRENCE_OF; forget drops the chunks, notes and relations but keeps the Incident node (history)."""
    from miva_ingestion.learning import Learner

    g, store, cfg = graph
    pipe = IncidentPipeline(store, HashEmbedder(DIM), cfg.knowledge)
    learner = Learner(store, pipe)
    mine = {"symptoms": ["test_only_symptom"], "source": "learning_loop"}  # matches nothing already in the graph
    first = await learner.learn(record(**mine))
    second = await learner.learn(record(incident_id="INC-TEST-2", channel="CH-07", ticket_key="T-TEST-2", **mine))
    await pipe.ingest([record(description="Re-reviewed. " + record().description, **mine)])
    rows = await g.read(
        "MATCH (k:Incident {id: 'INC-TEST-1'})-[a:AFFECTS]->(c:Channel) RETURN c.id AS ch, a.incidents AS inc "
        "ORDER BY ch"
    )
    rec = await g.read("MATCH (:Incident {id: 'INC-TEST-2'})-[:RECURRENCE_OF]->(k) RETURN k.id AS k")
    learned = {x.incident_id: x for x in await store.learned_incidents()}
    gone = await store.forget_incident("INC-TEST-1")
    left = await g.read(
        "MATCH (i:Incident {id: 'INC-TEST-1'}) RETURN i.content_sha256 AS h, COUNT { (i)<-[:CHUNK_OF]-() } AS k, "
        "COUNT { (i)-[]->() } AS out, COUNT { ()-[:RECURRENCE_OF]->(i) } AS r"
    )
    assert first.decision == "new" and second.decision == "known" and second.channel_linked == "CH-07"
    assert [r["ch"] for r in rows] == ["CH-04", "CH-07"], "the recurrence link survives the re-ingest"
    assert rows[1]["inc"] == ["INC-TEST-2"] and rec == [{"k": "INC-TEST-1"}]
    assert learned["INC-TEST-1"].recurrences == ["INC-TEST-2"]
    assert gone.forgotten and gone.chunks > 0 and gone.unlinked == ["INC-TEST-2"]
    assert left == [{"h": None, "k": 0, "out": 0, "r": 0}], "the node stays (history), its knowledge is gone"
