"""Retrieval against a real Neo4j (make neo4j; NEO4J_PASSWORD in .env). Skipped when none is reachable.

Writes a few test-only nodes in the shared knowledge schema (libs/graph: the shape the ingestion service writes),
then runs the real Cypher of `Neo4jKnowledgeIndex` through `KnowledgeRetriever`: vector SEARCH + the access
filter in the query, work notes, and the images / tables of the matched section. Cleans up afterwards.
"""

from __future__ import annotations

import pytest
from miva_backend.rag.access import KnowledgeAccess
from miva_backend.rag.neo4j_index import Neo4jKnowledgeIndex
from miva_backend.rag.reranker import LexicalReranker
from miva_backend.rag.retriever import KnowledgeRetriever
from miva_config import settings
from miva_contracts.retrieval import DocumentSearchRequest, IncidentSearchRequest
from miva_graph.client import GraphClient, GraphUnavailable
from miva_graph.embedding import HashEmbedder, document_text

PREFIX = "RTEST-"


@pytest.fixture
async def retriever():
    cfg = settings()
    try:
        g = await GraphClient.from_settings(cfg).__aenter__()
    except GraphUnavailable as e:
        pytest.skip(f"Neo4j not available: {e}")
    dim = cfg.knowledge.embedding_dim
    await g.ensure_schema(dim)
    emb = HashEmbedder(dim)

    async def chunk(label: str, cid: str, text: str, **props) -> dict:
        [v] = await emb.embed([document_text(props.get("title", ""), text)])
        return {"label": label, "props": {"id": cid, "text": text, **props}, "v": v}

    inc = f"{PREFIX}INC-1"
    rows = [
        await chunk("IncidentChunk", f"{inc}:short_description:0", "CH-04 A lip-sync drifting, audio late",
                    collection="incident_chunks", source_id=inc, parent_id=inc, field="short_description",
                    title="CH-04 A lip-sync drifting", access_level="operations", labels=[f"incident:{inc}"]),
        await chunk("DocChunk", f"{PREFIX}RB:text:0", "When lip-sync drifts, check the frame sync reference lock.",
                    collection="document_chunks", source_id=f"{PREFIX}RB", parent_id=f"{PREFIX}RB", field="text",
                    title="Lip-sync runbook", section="Checks", doc_type="runbook", access_level="engineering"),
        await chunk("DocChunk", f"{PREFIX}HB:text:0", "Operators escalate lip-sync drift to the playout SRE.",
                    collection="document_chunks", source_id=f"{PREFIX}HB", parent_id=f"{PREFIX}HB", field="text",
                    title="Handbook", section="Escalation", doc_type="handbook", access_level="operations"),
    ]  # fmt: skip

    async def setup(tx):
        for r in rows:
            await tx.run(f"CREATE (k:{r['label']}:KnowledgeChunk) SET k = $p, k.embedding = $v", p=r["props"], v=r["v"])
        await tx.run(
            "CREATE (i:Incident {id: $id, short_description: 'CH-04 A lip-sync drifting', resolution: 'Restarted "
            "the frame sync.', access_level: 'operations', channel: 'CH-04'}) "
            "CREATE (:WorkNote {id: $id + ':note:0', seq: 0, author: 'operator', text: 'lips out of sync'})"
            "-[:NOTE_ON]->(i) "
            "CREATE (:WorkNote {id: $id + ':note:1', seq: 1, author: 'playout_sre', text: 'restarted frame sync'})"
            "-[:NOTE_ON]->(i)",
            id=inc,
        )
        await tx.run(
            "CREATE (:DocImage {id: $d + ':img:0', document_id: $d, section: 'Checks', mime: 'image/png', "
            "kind: 'chart', bytes: 4, data: $data, access_level: 'engineering', index: 0}) "
            "CREATE (:DocTable {id: $d + ':tbl:0', document_id: $d, section: 'Checks', markdown: '| a | b |', "
            "n_rows: 1, n_cols: 2, access_level: 'engineering', index: 0})",
            d=f"{PREFIX}RB",
            data=b"\x89PNG",
        )

    await g.write(setup)
    await g.read("CALL db.awaitIndexes(60)")
    yield KnowledgeRetriever(
        Neo4jKnowledgeIndex(g, emb, overfetch=20), LexicalReranker(0.2), KnowledgeAccess.from_dir(cfg.policy_dir),
        cfg.knowledge,
    )  # fmt: skip

    async def cleanup(tx):
        await tx.run("MATCH (n) WHERE n.id STARTS WITH $p OR n.document_id STARTS WITH $p DETACH DELETE n", p=PREFIX)

    await g.write(cleanup)
    await g.__aexit__(None, None, None)


async def test_incidents_come_back_with_their_work_notes_in_order(retriever):
    res = await retriever.search_incidents(IncidentSearchRequest(query="lip-sync drifting audio late", caller="sre"))
    hit = next(h for h in res.hits if h.incident_id == f"{PREFIX}INC-1")
    assert [n.author for n in hit.work_notes] == ["operator", "playout_sre"]
    assert hit.resolution == "Restarted the frame sync." and res.stats.index == "neo4j"


async def test_the_access_filter_runs_inside_the_query_and_extras_follow_the_section(retriever):
    q = "lip-sync drift frame sync reference"
    op = await retriever.search_documents(DocumentSearchRequest(query=q, caller="operator"))
    assert f"{PREFIX}RB" not in [d.document_id for d in op.hits]  # engineering: never leaves Neo4j for operators
    sre = await retriever.search_documents(DocumentSearchRequest(query=q, caller="sre", include_image_data=True))
    rb = next(d for d in sre.hits if d.document_id == f"{PREFIX}RB")
    assert [i.image_id for i in rb.images] == [f"{PREFIX}RB:img:0"] and rb.images[0].data_b64
    assert [t.table_id for t in rb.tables] == [f"{PREFIX}RB:tbl:0"]
