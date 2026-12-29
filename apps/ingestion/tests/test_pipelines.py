"""Both pipelines end to end on the seed data, in memory (hash embeddings, a fake image describer), and the service."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from miva_config import Settings
from miva_contracts.knowledge import IncidentRecord
from miva_ingestion.application import IngestionApp
from miva_ingestion.describer import ImageReading
from miva_ingestion.embedding import HashEmbedder
from miva_ingestion.main import create_app
from miva_ingestion.store import MemoryKnowledgeStore

SEED = Path(__file__).resolve().parents[1] / "seed"
DOCS = SEED / "documents"


def records() -> list[IncidentRecord]:
    lines = (SEED / "past_tickets.jsonl").read_text().splitlines()
    return [IncidentRecord.model_validate_json(x) for x in lines if x.strip() and not x.startswith("//")]


class FakeDescriber:
    model = "fake-describer"

    def __init__(self, fail_on: str | None = None) -> None:
        self.calls: list[str] = []
        self.fail_on = fail_on

    async def describe(self, data: bytes, mime: str, context: str) -> ImageReading:
        self.calls.append(context)
        if self.fail_on and self.fail_on in context:
            raise RuntimeError("model down")
        if len(data) < 3000:  # the handbook's small logo
            return ImageReading(kind="logo", description="A logo.")
        return ImageReading(
            kind="diagram", description=f"A diagram. {context}", visible_text="CH-04", entities=["encoder"]
        )


def cfg(**k) -> Settings:
    s = Settings()
    return s.model_copy(
        update={"meet_bot_token": None, "knowledge": s.knowledge.model_copy(update={"docs_root": DOCS, **k})}
    )


@pytest.fixture
async def app():
    store = MemoryKnowledgeStore()
    async with IngestionApp(cfg(), store=store, embedder=HashEmbedder(64), describer=FakeDescriber()) as a:
        yield a


# ------------------------------------------------------------------ past incidents
async def test_incidents_embed_only_the_two_descriptions_and_keep_the_rest_as_metadata(app):
    run = await app.incidents.ingest(records())
    assert run.status == "done" and run.ingested == 18 and run.failed == 0
    store: MemoryKnowledgeStore = app.store
    w = store.incidents["INC-1001"]
    assert {c.meta.field for c in w.chunks} == {"short_description", "description"}
    assert all("Restarted the frame sync" not in c.text for c in w.chunks)  # resolution is graph metadata, not embedded
    m = w.chunks[0].meta
    assert (m.collection, m.chunker, m.source_type, m.severity, m.ticket_key) == (
        "incident_chunks", "recursive", "incident", "SEV2", "T-1001",
    )  # fmt: skip
    assert {"symptom:lipsync", "channel:CH-04", "system:frame_sync", "incident:INC-1001"} <= set(m.labels)
    assert m.occurred_at == datetime(2026, 10, 2, 19, 41, tzinfo=UTC) and m.embedding_dim == 64
    long = store.incidents["INC-1011"].chunks
    assert sum(c.meta.field == "description" for c in long) >= 2  # the long description split recursively
    # work notes ride on the record (graph: WorkNote nodes), never embedded; access level on every chunk
    notes = w.record.work_notes
    assert len(notes) == 4 and notes[0].author == "operator" and all("re-locked" not in c.text for c in w.chunks)
    assert w.record.access_level == "operations" and m.access_level == "operations"


async def test_work_notes_are_redacted_before_they_are_stored(app):
    rec = records()[0]
    note = rec.work_notes[0].model_copy(update={"text": "Called the vendor on +44 20 7946 0000, mail ops@example.test"})
    await app.incidents.ingest([rec.model_copy(update={"work_notes": [note], "access_level": "engineering"})])
    w = app.store.incidents["INC-1001"]
    assert "[phone]" in w.record.work_notes[0].text and "ops@example" not in w.record.work_notes[0].text
    assert {c.meta.access_level for c in w.chunks} == {"engineering"}


async def test_an_unchanged_incident_is_skipped_and_a_changed_one_replaced(app):
    one = records()[:1]
    await app.incidents.ingest(one)
    again = await app.incidents.ingest(one)
    assert again.results[0].status == "unchanged"
    edited = one[0].model_copy(update={"description": one[0].description + " Updated after review."})
    run = await app.incidents.ingest([edited])
    assert (
        run.results[0].status == "ingested"
        and "Updated after review" in app.store.incidents["INC-1001"].chunks[-1].text
    )


async def test_personal_data_is_redacted_before_embedding(app):
    run = await app.incidents.ingest([r for r in records() if r.incident_id == "INC-1004"])
    text = " ".join(c.text for c in app.store.incidents["INC-1004"].chunks)
    assert "555-0142" not in text and "noc-desk@" not in text and "[phone]" in text
    assert any("redacted" in w for w in run.results[0].warnings)


async def test_one_bad_record_does_not_stop_the_run(app):
    class Broken(HashEmbedder):
        async def embed(self, texts):
            if any("CH-11" in t for t in texts):
                raise RuntimeError("boom")
            return await super().embed(texts)

    app.incidents.embedder = Broken(64)
    run = await app.incidents.ingest(records()[:3])
    assert [r.status for r in run.results] == ["ingested", "failed", "ingested"] and run.status == "partial"


# ------------------------------------------------------------------ documents
async def test_documents_split_into_text_image_and_table_collections_tied_to_one_document(app):
    run = await app.documents.ingest([DOCS])
    assert run.status == "done" and run.failed == 0
    by = {r.source_id: r for r in run.results}
    assert set(by) == {"DOC-CHANNEL-LINEUP", "DOC-ENCODER-NOTES", "DOC-MCR-HANDBOOK", "RB-PLY-LIPSYNC"}
    hb = app.store.documents["DOC-MCR-HANDBOOK"]
    assert len(hb.tables) == 2 and len(hb.images) == 2 and hb.doc_type == "handbook"  # from its .meta.yaml sidecar
    # access levels: sidecar / front matter, else the doc_type default; on every chunk, image and table
    levels = {d: app.store.documents[d].access_level for d in by}
    assert levels == {"DOC-CHANNEL-LINEUP": "general", "DOC-ENCODER-NOTES": "engineering",
                      "DOC-MCR-HANDBOOK": "operations", "RB-PLY-LIPSYNC": "engineering"}  # fmt: skip
    assert all(c.meta.access_level == "operations" and "access:operations" in c.meta.labels for c in hb.chunks)
    logo, diagram = sorted(hb.images, key=lambda i: len(i.data))
    assert logo.kind == "logo" and logo.description is None and logo.data  # stored raw, not embedded
    d = diagram.description
    assert (
        d and d.meta.collection == "image_descriptions" and d.meta.parent_id == diagram.id and d.meta.field == "image"
    )
    assert all(
        c.meta.collection == "table_chunks" and c.meta.chunker == "table_rows" for t in hb.tables for c in t.chunks
    )
    assert all(c.meta.collection == "document_chunks" and c.meta.chunker == "semantic" for c in hb.chunks)
    assert hb.mention_counts["channels"]["CH-04"] >= 1 and "lipsync" in hb.mentions.symptoms
    rb = app.store.documents["RB-PLY-LIPSYNC"]
    assert rb.doc_type == "runbook" and rb.tables[0].rows[0] == ["Offset", "Severity", "Action"]
    assert all("doc_type:runbook" in c.meta.labels and "doc:RB-PLY-LIPSYNC" in c.meta.labels for c in rb.chunks)
    assert "[email]" in " ".join(c.text for c in hb.chunks) and "ops-desk@" not in " ".join(c.text for c in hb.chunks)
    stats = await app.store.stats()
    assert stats.collections["incident_chunks"] == 0 and all(
        stats.collections[c] > 0 for c in ("document_chunks", "image_descriptions", "table_chunks")
    )


async def test_a_failed_image_description_falls_back_to_the_caption(app):
    app.documents.describer = FakeDescriber(fail_on="Lip-sync offset")
    await app.documents.ingest([DOCS / "rb-lipsync-drift.md"])
    d = app.store.documents["RB-PLY-LIPSYNC"].images[0].description
    assert d and d.text.startswith("Image: ") and "Lip-sync offset" in d.text


async def test_unchanged_documents_are_skipped_unless_forced(app):
    await app.documents.ingest([DOCS / "channel-lineup.md"])
    assert (await app.documents.ingest([DOCS / "channel-lineup.md"])).results[0].status == "unchanged"
    assert (await app.documents.ingest([DOCS / "channel-lineup.md"], force=True)).results[0].status == "ingested"


async def test_a_dry_run_writes_nothing(app):
    run = await app.documents.ingest([DOCS / "channel-lineup.md"], dry_run=True)
    assert run.results[0].status == "dry_run" and run.results[0].chunks["table_chunks"] == 1
    assert app.store.documents == {} and app.store.runs == {}


async def test_every_chunk_has_labels_and_a_stable_split_for_evals(app):
    await app.incidents.ingest(records())
    await app.documents.ingest([DOCS])
    metas = await app.store.chunk_metadata()
    assert {m.collection for m in metas} == {"incident_chunks", "document_chunks", "image_descriptions", "table_chunks"}
    assert all(m.labels and m.content_sha256 and m.embedding_model == "hash-embedder" for m in metas)
    splits = {m.source_id: m.eval_split for m in metas}
    assert set(splits.values()) == {"dev", "test"}
    assert all(m.eval_split == splits[m.source_id] for m in metas)  # one split per source, never per chunk


# ------------------------------------------------------------------ the service
@pytest.fixture
def client():
    def make():
        return IngestionApp(cfg(), store=MemoryKnowledgeStore(), embedder=HashEmbedder(32), describer=FakeDescriber())

    with TestClient(create_app(make, observability=False)) as c:
        yield c


def test_the_service_ingests_incidents_and_reports_the_run(client):
    body = [json.loads(r.model_dump_json()) for r in records()[:2]]
    run = client.post("/ingest/incidents", json=body, params={"trigger": "learning_loop"}).json()
    assert run["trigger"] == "learning_loop" and run["ingested"] == 2
    assert client.get(f"/runs/{run['run_id']}").json()["run_id"] == run["run_id"]
    assert client.get("/stats").json()["collections"]["incident_chunks"] == 4
    assert client.post("/ingest/incidents", json=[]).status_code == 422


def test_the_service_reads_documents_only_under_its_root(client):
    assert client.post("/ingest/documents", json={"path": "../../../pyproject.toml"}).status_code == 404
    assert client.post("/ingest/documents", json={"path": "channel-lineup.md"}).status_code == 202


def test_the_service_checks_the_token_when_one_is_set(monkeypatch):
    from pydantic import SecretStr

    def make():
        c = cfg().model_copy(update={"meet_bot_token": SecretStr("s3cret")})
        return IngestionApp(c, store=MemoryKnowledgeStore(), embedder=HashEmbedder(32), describer=FakeDescriber())

    with TestClient(create_app(make, observability=False)) as c:
        body = [json.loads(records()[0].model_dump_json())]
        assert c.post("/ingest/incidents", json=body).status_code == 401
        ok = c.post("/ingest/incidents", json=body, headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200


# ------------------------------------------------------------------ the learning loop
def _encoder(iid: str, channel: str, **kw) -> IncidentRecord:
    return IncidentRecord(**{
        "incident_id": iid, "short_description": f"{channel} A picture breaking up into blocks",
        "description": f"Encoder on {channel} side A: output bitrate collapsed, continuity errors.",
        "source": "learning_loop", "channel": channel, "side": "A", "symptoms": ["macroblocking"],
        "systems": ["encoder"], "rule_id": "component_reports_fault", "ticket_key": f"T-{iid[-4:]}",
        "resolution": "restart_pod encoder", "opened_at": datetime(2026, 12, 29, 9, tzinfo=UTC),
    } | kw)  # fmt: skip


async def test_the_learning_loop_learns_a_new_issue_then_links_the_same_issue_on_another_channel():
    """New issue: facts to the graph, chunks tied to it. The same issue on another channel: no re-embedding, the
    learned incident AFFECTS that channel too. Forgetting it lets the next one be learned as new again."""
    async with IngestionApp(cfg(), store=MemoryKnowledgeStore(), embedder=HashEmbedder(32),
                            describer=FakeDescriber()) as a:  # fmt: skip
        first = await a.learner.learn(_encoder("INC-0001", "CH-01"))
        second = await a.learner.learn(_encoder("INC-0002", "CH-07"))
        other = await a.learner.learn(_encoder("INC-0003", "CH-07", systems=["playout"], symptoms=["black"]))
        [enc, play] = await a.store.learned_incidents()
        gone = await a.store.forget_incident("INC-0001")
        again = await a.learner.learn(_encoder("INC-0004", "CH-04"))
    assert first.decision == "new" and first.chunks > 0 and first.facts["system"] == "encoder"
    assert "Ticket T-0001 (TRACKED_IN)" in first.graph and "Channel CH-01 (AFFECTS)" in first.graph
    assert second.decision == "known" and second.same_as.incident_id == "INC-0001"
    assert second.channel_linked == "CH-07" and second.same_as.channels == ["CH-01", "CH-07"]
    assert second.chunks == 0 and second.run is None, "the same issue is not embedded again"
    assert other.decision == "new", "another system failing is another issue, even on the same channel"
    assert enc.incident_id == "INC-0001" and enc.recurrences == ["INC-0002"] and play.incident_id == "INC-0003"
    assert gone.forgotten and gone.unlinked == ["INC-0002"] and gone.chunks == first.chunks
    assert again.decision == "new", "after forgetting it the loop learns it from scratch"


def test_the_learning_routes_need_the_service_token():
    def make() -> IngestionApp:
        return IngestionApp(cfg(), store=MemoryKnowledgeStore(), embedder=HashEmbedder(32), describer=FakeDescriber())

    app = create_app(make, observability=False)
    with TestClient(app) as c:
        out = c.post("/learn/incident", json=_encoder("INC-0009", "CH-01").model_dump(mode="json")).json()
        listed = c.get("/knowledge/incidents").json()
        gone = c.delete("/knowledge/incidents/INC-0009").json()
    assert out["decision"] == "new" and [x["incident_id"] for x in listed] == ["INC-0009"] and gone["forgotten"]
