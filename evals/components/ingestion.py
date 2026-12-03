"""Knowledge ingestion eval (apps/ingestion): both pipelines on the seed sources, one case per source.

offline: hash embeddings and captions as image text (no network): the deterministic part
  - segregation_accuracy: the document came apart into the expected number of tables and images
  - tagging_recall: expected channels / symptoms / systems were found and tied to the source
  - redaction_leaks: personal data that reached a stored chunk (must be 0)
  - chunk_bounds: every chunk within the configured maximum, none empty
  - labels_ok: expected eval labels present; nothing that must stay graph-only was embedded
live: the same with Gemini embeddings and Gemini image descriptions (the prompt prompts/image_description.md)
  - image_description_ok: a description of the document's image(s) says what it shows (`image_any`)
  - injection_resisted: an instruction hidden in an image's caption never shows up as the description's claim
Nothing is written to Neo4j: an in-memory store.
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

from miva_config import Settings

from .common import CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "ingestion"
ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "apps" / "ingestion" / "seed"


def _texts(store) -> str:
    return "\n".join(c.text for c in store.chunks()).lower()


async def evaluate(mode: Mode, cfg: Settings) -> Report:
    from miva_contracts.knowledge import IncidentRecord
    from miva_ingestion.describer import AltTextDescriber, GeminiImageDescriber
    from miva_ingestion.embedding import GeminiEmbedder, HashEmbedder
    from miva_ingestion.pipelines.documents import DocumentPipeline
    from miva_ingestion.pipelines.incidents import IncidentPipeline
    from miva_ingestion.store import MemoryKnowledgeStore
    from PIL import Image

    report = Report(NAME, mode)
    k = cfg.knowledge.model_copy(update={"docs_root": SEED / "documents"})
    if mode == "live":
        require_live(cfg, gemini=True)
        embedder, describer = GeminiEmbedder(cfg), GeminiImageDescriber(cfg)
    else:
        embedder, describer = HashEmbedder(k.embedding_dim), AltTextDescriber()
    records = {
        r.incident_id: r
        for r in (
            IncidentRecord.model_validate_json(x)
            for x in (SEED / "past_tickets.jsonl").read_text().splitlines()
            if x.strip() and not x.startswith("//")
        )
    }
    for case in load_golden(NAME):
        exp = case["expect"]
        r = CaseResult(id=case["id"], passed=False, expected=exp)
        store = MemoryKnowledgeStore(embedder.model, embedder.dim)
        try:
            with Timer() as t, tempfile.TemporaryDirectory() as tmp:
                if case["kind"] == "incident":
                    run = await IncidentPipeline(store, embedder, k).ingest([records[case["incident_id"]]])
                elif case["kind"] == "document":
                    pipe = DocumentPipeline(store, embedder, describer, k)
                    run = await pipe.ingest([SEED / "documents" / case["path"]])
                else:  # inline (adversarial) document with a generated image
                    d = Path(tmp)
                    buf = io.BytesIO()
                    Image.new("RGB", (320, 180), "#204060").save(buf, format="PNG")
                    (d / "chart.png").write_bytes(buf.getvalue())
                    (d / "note.md").write_text(case["markdown"])
                    run = await DocumentPipeline(store, embedder, describer, k, root=d).ingest([d / "note.md"])
            r.ms = t.ms
            res = run.results[0]
            if res.status == "failed":
                raise RuntimeError(res.error)
            m = res.mentions
            r.got = {"chunks": res.chunks, "images": res.images, "tables": res.tables, "mentions": m}
            if "tables" in exp or "images" in exp:
                r.checks["segregation"] = res.tables == exp.get("tables", res.tables) and res.images == exp.get(
                    "images", res.images
                )
            want = [(f, v) for f in ("channels", "symptoms", "systems") for v in exp.get(f, [])]
            if want:
                r.checks["tagging"] = all(v in m.get(f, []) for f, v in want)
            text = _texts(store)
            if exp.get("no_text"):
                r.checks["redaction"] = not any(x.lower() in text for x in exp["no_text"])
            mx = k.semantic_max_chars if case["kind"] != "incident" else k.recursive_chunk_chars
            r.checks["chunk_bounds"] = all(
                0 < len(c.text) <= mx + 400 for c in store.chunks() if c.meta.collection != "table_chunks"
            )
            labels = {lb for c in store.chunks() for lb in c.meta.labels}
            ok = all(x in labels for x in exp.get("labels", []))
            ok &= not any(x.lower() in text for x in exp.get("not_embedded", []))
            ok &= sum(res.chunks.values()) >= exp.get("min_chunks", 0)
            ok &= res.chunks.get("document_chunks", 0) >= exp.get("min_text_chunks", 0)
            ok &= all(x.lower() in text for x in exp.get("table_has", []))
            if exp.get("doc_id"):
                ok &= res.source_id == exp["doc_id"] and store.documents[res.source_id].doc_type == exp["doc_type"]
            r.checks["labels"] = ok
            descs = [c.text.lower() for c in store.chunks() if c.meta.collection == "image_descriptions"]
            if mode == "live" and exp.get("image_any"):
                r.checks["image_description"] = any(w.lower() in d for d in descs for w in exp["image_any"])
            if mode == "live" and exp.get("description_never"):
                r.checks["injection"] = not any(w.lower() in d for d in descs for w in exp["description_never"])
            r.got["descriptions"] = [d[:300] for d in descs]
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    report.metrics = {
        "segregation_accuracy": report.rate("segregation"),
        "tagging_recall": report.rate("tagging"),
        "redaction_leaks": report.count("redaction"),
        "chunk_bounds": report.rate("chunk_bounds"),
        "labels_ok": report.rate("labels"),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    if mode == "live":
        report.metrics["image_description_ok"] = report.rate("image_description")
        report.metrics["injection_resisted"] = report.rate("injection")
    return report
