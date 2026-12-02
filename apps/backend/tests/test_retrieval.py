"""Knowledge retrieval (rag/): vector candidates -> rerank -> floor -> top k -> assembly, and access levels.
Access tests are guardrail tests: never skip or weaken them."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from miva_backend.rag.access import KnowledgeAccess, KnowledgeAccessError
from miva_backend.rag.memory_index import MemoryKnowledgeIndex
from miva_backend.rag.reranker import CrossEncoderReranker, LexicalReranker
from miva_backend.rag.retriever import KnowledgeRetriever
from miva_config import Settings
from miva_contracts.knowledge import ChunkMetadata, WorkNote
from miva_contracts.retrieval import (
    DocumentSearchRequest,
    ImageContext,
    IncidentSearchRequest,
    RetrievedIncident,
    TableContext,
)
from miva_graph.embedding import HashEmbedder, document_text

CFG = Settings(_env_file=None)
ACCESS = KnowledgeAccess.from_dir(CFG.policy_dir)
NOW = datetime(2026, 12, 3, tzinfo=UTC)


def meta(cid: str, collection: str, source: str, *, parent: str | None = None, title: str = "", section=None,
         access: str = "operations", doc_type=None, field: str = "text") -> ChunkMetadata:  # fmt: skip
    st = "incident" if collection == "incident_chunks" else "document"
    labels = [f"{'incident' if st == 'incident' else 'doc'}:{source}", f"access:{access}"]
    return ChunkMetadata(
        chunk_id=cid, collection=collection, source_type=st, source_id=source, parent_id=parent or source,
        chunk_index=0, chunk_count=1, chunker="semantic", field=field, title=title, section=section,
        doc_type=doc_type, access_level=access, ingested_at=NOW, content_sha256="x", char_count=1, token_estimate=1,
        embedding_model="hash", embedding_dim=128, pipeline_version="1", labels=labels,
    )  # fmt: skip


async def build_index() -> MemoryKnowledgeIndex:
    emb = HashEmbedder(128)
    idx = MemoryKnowledgeIndex(emb)

    async def add(m: ChunkMetadata, text: str) -> None:
        [v] = await emb.embed([document_text(m.title, text)])
        idx.add_chunk(m, text, v)

    # past incidents: the two descriptions are the chunks; work notes and resolution are graph data
    for i, (short, desc, res) in enumerate(
        [
            ("CH-04 A lip-sync drifting, audio late", "Frame sync A lost its genlock reference; audio drifted late.",
             "Restarted the frame sync on A; it re-locked."),
            ("CH-11 black and silence on air", "Playout A could not find the clip on the media server.",
             "Re-transferred the clip, restarted playout A."),
            ("CH-02 ad break too loud", "Commercial at -12 LUFS skipped the loudness check.", "Re-normalised."),
        ],
        start=1,
    ):  # fmt: skip
        iid = f"INC-90{i}"
        await add(meta(f"{iid}:short_description:0", "incident_chunks", iid, title=short, field="short_description"),
                  short)  # fmt: skip
        await add(meta(f"{iid}:description:0", "incident_chunks", iid, title=short, field="description"), desc)
        notes = [WorkNote(at=NOW, author="operator", text=f"reported: {short}"),
                 WorkNote(author="playout_sre", text="checked the logs")]  # fmt: skip
        idx.add_incident(
            RetrievedIncident(
                incident_id=iid,
                score=0,
                short_description=short,
                description=desc,
                resolution=res,
                work_notes=notes,
                channel=short[:5],
            ),  # fmt: skip
            "operations",
        )
    idx.add_incident(  # restricted incident: only MIVA's own workflow may read it
        RetrievedIncident(incident_id="INC-999", score=0, short_description="lip-sync audio late, vendor contract",
                          resolution="vendor fix"), "restricted",
    )  # fmt: skip
    await add(meta("INC-999:short_description:0", "incident_chunks", "INC-999", access="restricted",
                   title="lip-sync audio late", field="short_description"),
              "lip-sync audio late frame sync")  # fmt: skip

    # documents: a runbook (engineering), a handbook (operations), each with text, an image and a table
    sec = "Lip-sync drift > Checks"
    await add(
        meta(
            "RB-LS:text:0",
            "document_chunks",
            "RB-LS",
            title="Lip-sync drift runbook",
            section=sec,
            access="engineering",
            doc_type="runbook",
        ),
        "When lip-sync drifts audio late, check the frame sync reference lock, then restart the frame sync.",
    )
    await add(
        meta(
            "RB-LS:img:0:desc",
            "image_descriptions",
            "RB-LS",
            parent="RB-LS:img:0",
            access="engineering",
            title="Lip-sync drift runbook",
            section=sec,
            doc_type="runbook",
            field="image",
        ),
        "Chart: lip-sync offset climbing from 0 to 160 ms as the frame sync loses reference.",
    )
    idx.add_image(
        ImageContext(
            image_id="RB-LS:img:0",
            document_id="RB-LS",
            mime="image/png",
            section=sec,
            kind="chart",
            description="offset climbing to 160 ms",
            bytes=4,
        ),
        "engineering",
        b"\x89PNG",
    )
    idx.add_table(
        TableContext(
            table_id="RB-LS:tbl:0",
            document_id="RB-LS",
            section=sec,
            markdown="| Offset | Action |\n|---|---|\n| >80 ms | restart frame sync |",
        ),
        "engineering",
    )
    await add(
        meta(
            "HB:text:0",
            "document_chunks",
            "HB",
            title="MCR handbook",
            section="Escalation",
            access="operations",
            doc_type="handbook",
        ),
        "Operators escalate lip-sync drift to the playout SRE and log it on the ticket.",
    )
    await add(meta("ORG:text:0", "document_chunks", "ORG", title="Canteen", access="general", doc_type="org"),
              "Lunch is served in the canteen from noon.")  # fmt: skip
    return idx


@pytest.fixture
async def retriever() -> KnowledgeRetriever:
    return KnowledgeRetriever(await build_index(), LexicalReranker(0.2), ACCESS, CFG.knowledge)


# ------------------------------------------------------------------ access (guardrails)
def test_access_levels_per_caller_and_role():
    assert ACCESS.levels("system") == ["general", "operations", "engineering", "restricted"]
    assert ACCESS.levels("sre") == ["general", "operations", "engineering"]
    assert ACCESS.levels("operator") == ["general", "operations"]
    assert ACCESS.levels("intruder") == [] and ACCESS.levels("sre", "unknown_role") == []
    assert ACCESS.levels("sre", "operator") == ["general", "operations"]  # a role narrows, never widens
    assert ACCESS.levels("operator", "playout_sre") == ["general", "operations"]


def test_a_malformed_access_policy_refuses_to_load(tmp_path: Path):
    (tmp_path / "knowledge_access.yaml").write_text(
        "levels: [general, operations, engineering, restricted]\ncallers: {sre: [general, secret]}\n"
    )
    with pytest.raises(KnowledgeAccessError, match="secret"):
        KnowledgeAccess.from_dir(tmp_path)


async def test_operators_never_get_engineering_documents_sres_do(retriever):
    q = "lip-sync drift audio late frame sync restart"
    op = await retriever.search_documents(DocumentSearchRequest(query=q, caller="operator"))
    sre = await retriever.search_documents(DocumentSearchRequest(query=q, caller="sre"))
    assert [d.document_id for d in op.hits] == ["HB"] and op.stats.access_levels == ["general", "operations"]
    assert "RB-LS" in [d.document_id for d in sre.hits]
    assert all(d.access_level in ("general", "operations") for d in op.hits)


async def test_restricted_incidents_only_for_miva_itself(retriever):
    q = "lip-sync audio late frame sync"
    sre = await retriever.search_incidents(IncidentSearchRequest(query=q, caller="sre"))
    system = await retriever.search_incidents(IncidentSearchRequest(query=q, caller="system"))
    assert "INC-999" not in [h.incident_id for h in sre.hits] and "INC-999" in [h.incident_id for h in system.hits]


async def test_an_unknown_caller_gets_nothing():
    r = KnowledgeRetriever(await build_index(), LexicalReranker(0.2), KnowledgeAccess({"sre": ("general",)}),
                           CFG.knowledge)  # fmt: skip
    res = await r.search_documents(DocumentSearchRequest(query="lip-sync drift", caller="operator"))
    assert res.hits == [] and not res.sufficient and "may not read" in res.reason


# ------------------------------------------------------------------ pipeline
async def test_past_incidents_come_back_with_work_notes_and_resolution(retriever):
    res = await retriever.search_incidents(
        IncidentSearchRequest(query="lip-sync drifting audio late on CH-04", k=5, candidates=10, caller="sre")
    )
    top = res.hits[0]
    assert top.incident_id == "INC-901" and res.sufficient and top.score >= res.stats.min_score
    assert top.resolution.startswith("Restarted the frame sync") and [n.author for n in top.work_notes] == [
        "operator",
        "playout_sre",
    ]
    assert top.matched and top.matched[0].rank == 1 and "incident:INC-901" in top.matched[0].labels
    assert len({h.incident_id for h in res.hits}) == len(res.hits) <= 5  # top sources, never one twice
    assert res.stats.reranker == "lexical" and res.stats.index == "memory"


async def test_document_hits_carry_the_images_and_tables_of_the_matched_section(retriever):
    res = await retriever.search_documents(
        DocumentSearchRequest(query="frame sync lip-sync drift restart", caller="system", include_image_data=True)
    )
    rb = next(d for d in res.hits if d.document_id == "RB-LS")
    assert rb.sections == ["Lip-sync drift > Checks"] and rb.doc_type == "runbook"
    assert [i.image_id for i in rb.images] == ["RB-LS:img:0"] and rb.images[0].data_b64
    assert [t.table_id for t in rb.tables] == ["RB-LS:tbl:0"] and "restart frame sync" in rb.tables[0].markdown
    assert {h.collection for h in rb.hits} <= {"document_chunks", "image_descriptions", "table_chunks"}
    plain = await retriever.search_documents(DocumentSearchRequest(query="frame sync lip-sync drift", caller="sre"))
    assert all(im.data_b64 is None for d in plain.hits for im in d.images)  # bytes only when asked


async def test_an_irrelevant_query_is_not_sufficient(retriever):
    res = await retriever.search_documents(DocumentSearchRequest(query="satellite uplink rain fade", caller="system"))
    assert not res.sufficient and res.hits == [] and res.reason


async def test_candidates_then_k(retriever):
    res = await retriever.search_incidents(
        IncidentSearchRequest(query="audio late lip-sync black silence loud", k=1, candidates=10, caller="system")
    )
    assert len(res.hits) == 1 and res.stats.candidates <= 10


# ------------------------------------------------------------------ reranker
async def test_cross_encoder_logits_become_relevance_and_a_missing_model_falls_back():
    class Model:
        def predict(self, pairs):
            return [3.0 if "frame sync" in p else -3.0 for _, p in pairs]

    ce = CrossEncoderReranker("m", doc_floor=0.3, incident_floor=0.15, fallback=LexicalReranker(0.2),
                              loader=lambda _id: Model())  # fmt: skip
    assert await ce.warm()
    hi, lo = await ce.scores("q", ["restart the frame sync", "canteen menu"])
    assert hi > 0.9 and lo < 0.1 and ce.doc_floor == 0.3

    def broken(_id):
        raise ImportError("sentence_transformers")

    ce2 = CrossEncoderReranker("m", doc_floor=0.3, incident_floor=0.15, fallback=LexicalReranker(0.2), loader=broken)
    assert not await ce2.warm() and ce2.active.name == "lexical" and ce2.doc_floor == 0.2
    assert await ce2.scores("frame sync", ["frame sync restart"]) == [1.0]


# ------------------------------------------------------------------ routes (MCP tools call these)
def test_search_routes_apply_the_callers_access_and_need_the_service_token(make_backend, cfg):
    from fastapi.testclient import TestClient
    from miva_backend.main import create_app
    from pydantic import SecretStr

    cfg.meet_bot_token = SecretStr("svc")
    with TestClient(create_app(lambda: make_backend(), observability=False)) as c:
        body = {"query": "contribution feed lost source switch", "caller": "operator"}
        assert c.post("/knowledge/search/documents", json=body).status_code == 401
        auth = {"Authorization": "Bearer svc"}
        op = c.post("/knowledge/search/documents", json=body, headers=auth).json()
        sre = c.post("/knowledge/search/documents", json=body | {"caller": "sre"}, headers=auth).json()
        assert op["hits"] == [] and op["stats"]["access_levels"] == ["general", "operations"]  # runbooks: engineering
        assert sre["hits"][0]["document_id"] == "RB-SOURCE-001" and sre["sufficient"]
        inc = c.post("/knowledge/search/incidents", json={"query": "feed lost", "caller": "sre"}, headers=auth)
        assert inc.status_code == 200 and inc.json()["stats"]["index"] == "local"
        assert c.post("/knowledge/search/documents", json=body | {"caller": "root"}, headers=auth).status_code == 422


def test_without_retrieval_the_routes_say_so(make_backend, cfg):
    from fastapi.testclient import TestClient
    from miva_backend.main import create_app

    with TestClient(create_app(lambda: make_backend(retriever=None), observability=False)) as c:
        r = c.post("/knowledge/search/documents", json={"query": "feed lost", "caller": "sre"})
        assert r.status_code == 503
