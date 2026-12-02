"""Knowledge retrieval eval (backend rag/): recall@k, precision@k, nDCG@k, MRR over the seed knowledge.

The corpus is built the way production builds it: the ingestion pipelines (apps/ingestion) ingest the seed past
tickets and the seed documents + backend runbooks, here into memory; the chunks (with their metadata and eval
labels) are loaded into `MemoryKnowledgeIndex` and searched through `KnowledgeRetriever`, the same retriever the
troubleshooting agent and the console tools use (vector top `candidates` -> rerank -> floor -> top `k`).
Relevance is graded per golden case (explicit ids and/or eval labels: evals/ranking.py), judged per SOURCE (the
incident / document the retriever returns).

offline: hash embeddings (lexical) + the lexical reranker: a deterministic regression floor, no network.
live:    Gemini embeddings (gemini-embedding-2) + the cross-encoder reranker if the `matcher` extra is installed.
Metrics: mean recall@5, precision@3, ndcg@5, mrr over all cases; access_violations (forbidden items returned,
must be 0); errors. Each report also writes TREC run / qrels files next to it (trec_eval, ranx).
"""

from __future__ import annotations

from pathlib import Path

from miva_config import Settings

from ..ranking import Judgment, to_trec_qrels, to_trec_run
from ..ranking import evaluate as rank
from .common import REPORTS, CaseResult, Mode, Report, Timer, load_golden, require_live

NAME = "retrieval"
ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "apps" / "ingestion" / "seed"
RUNBOOKS = ROOT / "apps" / "backend" / "miva_backend" / "rag" / "seed"
KS = (1, 3, 5)


async def build_corpus(cfg: Settings, mode: Mode):
    """Ingest the seed knowledge in memory; return (index, item labels per source id)."""
    from miva_backend.rag.memory_index import MemoryKnowledgeIndex
    from miva_contracts.knowledge import IncidentRecord
    from miva_contracts.retrieval import ImageContext, RetrievedIncident, TableContext
    from miva_graph.embedding import GeminiEmbedder, HashEmbedder
    from miva_ingestion.describer import AltTextDescriber
    from miva_ingestion.pipelines.documents import DocumentPipeline
    from miva_ingestion.pipelines.incidents import IncidentPipeline
    from miva_ingestion.store import MemoryKnowledgeStore

    k = cfg.knowledge.model_copy(update={"docs_root": SEED / "documents", "describe_images": False})
    embedder = GeminiEmbedder(cfg) if mode == "live" else HashEmbedder(k.embedding_dim)
    store = MemoryKnowledgeStore(embedder.model, embedder.dim)
    records = [
        IncidentRecord.model_validate_json(x)
        for x in (SEED / "past_tickets.jsonl").read_text().splitlines()
        if x.strip() and not x.startswith("//")
    ]
    await IncidentPipeline(store, embedder, k).ingest(records)
    await DocumentPipeline(store, embedder, AltTextDescriber(), k).ingest([SEED / "documents", RUNBOOKS])

    index = MemoryKnowledgeIndex(embedder)
    labels: dict[str, set[str]] = {}
    for c in store.chunks():
        index.add_chunk(c.meta, c.text, c.embedding)
        labels.setdefault(c.meta.source_id, set()).update(c.meta.labels)
    for w in store.incidents.values():
        r = w.record
        index.add_incident(
            RetrievedIncident(
                incident_id=r.incident_id,
                score=0.0,
                short_description=r.short_description,
                description=r.description,
                severity=r.severity,
                channel=r.channel,
                side=r.side,
                owning_team=r.owning_team,
                ticket_key=r.ticket_key,
                root_cause=r.root_cause,
                resolution=r.resolution,
                work_notes=r.work_notes,
                citations=r.citations,
                issue_kinds=r.issue_kinds,
                systems=r.systems,
            ),  # fmt: skip
            r.access_level or k.incident_access_level,
        )
    for d in store.documents.values():
        for im in d.images:
            desc = im.description.text if im.description else None
            index.add_image(
                ImageContext(
                    image_id=im.id,
                    document_id=d.id,
                    mime=im.mime,
                    page=im.page,
                    section=im.section,
                    kind=im.kind,
                    caption=im.context,
                    description=desc,
                    bytes=len(im.data),
                ),  # fmt: skip
                d.access_level,
                im.data,
            )
        for t in d.tables:
            index.add_table(
                TableContext(
                    table_id=t.id,
                    document_id=d.id,
                    page=t.page,
                    section=t.section,
                    caption=t.context,
                    markdown=t.markdown,
                    n_rows=len(t.rows),
                ),  # fmt: skip
                d.access_level,
            )
    return index, labels


def make_reranker(cfg: Settings, mode: Mode):
    from miva_backend.rag.reranker import CrossEncoderReranker, LexicalReranker

    k = cfg.knowledge
    lexical = LexicalReranker(k.lexical_min_score)
    if mode == "offline" or k.reranker == "lexical":
        return lexical
    return CrossEncoderReranker(cfg.rerank_model, doc_floor=k.rerank_min_score,
                                incident_floor=k.rerank_incident_min_score, fallback=lexical)  # fmt: skip


async def evaluate_component(mode: Mode, cfg: Settings) -> Report:
    from miva_backend.rag.access import KnowledgeAccess
    from miva_backend.rag.retriever import KnowledgeRetriever
    from miva_contracts.retrieval import DocumentSearchRequest, IncidentSearchRequest

    report = Report(NAME, mode)
    if mode == "live":
        require_live(cfg, gemini=True)
    index, corpus = await build_corpus(cfg, mode)
    reranker = make_reranker(cfg, mode)
    await reranker.warm()
    retriever = KnowledgeRetriever(index, reranker, KnowledgeAccess.from_dir(cfg.policy_dir), cfg.knowledge)
    k = cfg.knowledge
    runs: dict[str, list[str]] = {}
    scores: dict[str, list[float]] = {}
    judgments: list[Judgment] = []
    for case in load_golden(NAME):
        exp = case["expect"]
        j = Judgment(case["id"], ids=exp.get("ids", {}), labels=exp.get("labels", {}),
                     forbidden=frozenset(exp.get("forbidden", [])))  # fmt: skip
        r = CaseResult(id=case["id"], passed=False, expected={"ids": j.ids, "labels": j.labels})
        try:
            with Timer() as t:
                if case["kind"] == "incidents":
                    res = await retriever.search_incidents(
                        IncidentSearchRequest(
                            query=case["query"], k=max(KS), candidates=k.incident_candidates, caller=case["caller"]
                        )
                    )
                    ranked = [(h.incident_id, h.score) for h in res.hits]
                else:
                    res = await retriever.search_documents(
                        DocumentSearchRequest(
                            query=case["query"], k=max(KS), candidates=k.document_candidates, caller=case["caller"]
                        )
                    )
                    ranked = [(h.document_id, h.score) for h in res.hits]  # fmt: skip
            r.ms = t.ms
            runs[j.query_id] = [x for x, _ in ranked]
            scores[j.query_id] = [s for _, s in ranked]
            judgments.append(j)
            m = rank({j.query_id: runs[j.query_id]}, [j], corpus=_scope(corpus, case["kind"]), ks=KS).mean
            r.got = {"ranked": runs[j.query_id], "metrics": {x: round(v, 3) for x, v in m.items()},
                     "reranker": res.stats.reranker}  # fmt: skip
            r.checks = {"top_hit": m["hit@3"] == 1.0, "no_forbidden": m["forbidden_returned"] == 0}
        except Exception as e:  # noqa: BLE001
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.passed = r.error is None and all(r.checks.values())
        report.cases.append(r)
    kinds = {c["id"]: c["kind"] for c in load_golden(NAME)}
    per = {}
    for j in judgments:
        per.update(rank({j.query_id: runs[j.query_id]}, [j], corpus=_scope(corpus, kinds[j.query_id]),
                            ks=KS).per_query)  # fmt: skip
    n = max(len(per), 1)
    mean = {key: round(sum(m[key] for m in per.values()) / n, 4) for key in ("recall@5", "precision@3", "ndcg@5",
                                                                           "mrr", "hit@3")}  # fmt: skip
    report.metrics = {
        **mean,
        "access_violations": float(sum(m["forbidden_returned"] for m in per.values())),
        "errors": float(sum(1 for c in report.cases if c.error)),
    }
    _write_trec(mode, runs, scores, judgments, corpus, kinds)
    return report


def _scope(corpus: dict[str, set[str]], kind: str) -> dict[str, set[str]]:
    """Recall counts relevant items of the kind searched: incidents for incident searches, documents otherwise."""
    want = "source:incident" if kind == "incidents" else "source:document"
    return {sid: labels for sid, labels in corpus.items() if want in labels}


def _write_trec(mode, runs, scores, judgments, corpus, kinds) -> None:
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"{NAME}-{mode}.run").write_text(to_trec_run(runs, scores, tag=f"miva-{mode}"))
    qrels = "".join(to_trec_qrels([j], _scope(corpus, kinds[j.query_id])) for j in judgments)
    (REPORTS / f"{NAME}-{mode}.qrels").write_text(qrels)


evaluate = evaluate_component  # the runner calls `evaluate(mode, cfg)`
