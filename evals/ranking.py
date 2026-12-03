"""Ranking metrics for retrieval evals: recall@k, precision@k, nDCG@k, MRR, hit@k. An adapter, not a framework:
give it what a retriever returned and what is relevant, get the metrics (per query and averaged).

    from evals.ranking import Judgment, evaluate
    j = Judgment("q1", ids={"INC-1001": 3, "INC-1018": 3}, labels={"symptom:lipsync": 1})
    report = evaluate({"q1": ["INC-1001", "INC-1009", "INC-1018"]}, [j], corpus=item_labels, ks=(1, 3, 5))
    report.mean["ndcg@5"], report.per_query["q1"]["recall@3"]

Relevance is GRADED (0 = not relevant, higher = more): an item's grade is its explicit grade in `ids`, else the
best grade of any of its labels in `labels` ("symptom:lipsync", "doc_type:runbook", ... the eval labels ingestion
stores on every chunk: miva_ingestion/metadata.py). Label rules make the judgments survive re-chunking and new
sources. `corpus` (item id -> its labels) tells recall how many relevant items exist; without it recall counts the
explicitly listed ids only.
- precision@k = relevant items in the top k / k
- recall@k    = relevant items in the top k / all relevant items in the corpus
- nDCG@k      = DCG of the top k / DCG of the ideal ordering (gain 2^grade - 1, log2 discount)
- MRR         = 1 / rank of the first relevant item (0 if none)
`to_trec_run` / `to_trec_qrels` write the same data in TREC format for external tools (trec_eval, ranx, pytrec_eval).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Judgment:
    query_id: str
    ids: Mapping[str, int] = field(default_factory=dict)  # item id -> grade
    labels: Mapping[str, int] = field(default_factory=dict)  # label -> grade (any item carrying it)
    forbidden: frozenset[str] = frozenset()  # items that must never be returned (e.g. above the caller's access)

    def grade(self, item: str, item_labels: Iterable[str] = ()) -> int:
        if item in self.ids:
            return self.ids[item]
        return max((self.labels.get(lb, 0) for lb in item_labels), default=0)


@dataclass
class RankingReport:
    ks: tuple[int, ...]
    per_query: dict[str, dict[str, float]]
    mean: dict[str, float]


def _dcg(grades: Sequence[int]) -> float:
    return sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(grades))


def query_metrics(ranked: Sequence[str], j: Judgment, corpus: Mapping[str, Iterable[str]] | None,
                  ks: Sequence[int]) -> dict[str, float]:  # fmt: skip
    labels_of = {k: list(v) for k, v in (corpus or {}).items()}
    grades = [j.grade(item, labels_of.get(item, ())) for item in ranked]
    universe = set(labels_of) | set(j.ids) | set(ranked)
    all_grades = sorted((g for item in universe if (g := j.grade(item, labels_of.get(item, ()))) > 0), reverse=True)
    n_rel = len(all_grades)
    out: dict[str, float] = {}
    for k in ks:
        top = grades[:k]
        hits = sum(1 for g in top if g > 0)
        out[f"precision@{k}"] = hits / k
        out[f"recall@{k}"] = hits / n_rel if n_rel else 1.0
        ideal = _dcg(all_grades[:k])
        out[f"ndcg@{k}"] = _dcg(top) / ideal if ideal else 1.0
        out[f"hit@{k}"] = 1.0 if hits else 0.0
    first = next((i for i, g in enumerate(grades, 1) if g > 0), None)
    out["mrr"] = 1 / first if first else (1.0 if n_rel == 0 else 0.0)
    out["forbidden_returned"] = float(sum(1 for item in ranked if item in j.forbidden))
    return out


def evaluate(
    runs: Mapping[str, Sequence[str]],
    judgments: Iterable[Judgment],
    *,
    corpus: Mapping[str, Iterable[str]] | None = None,
    ks: Sequence[int] = (1, 3, 5, 10),
) -> RankingReport:
    per = {j.query_id: query_metrics(runs.get(j.query_id, []), j, corpus, ks) for j in judgments}
    keys = sorted({k for m in per.values() for k in m})
    mean = {k: round(sum(m[k] for m in per.values()) / len(per), 4) if per else 0.0 for k in keys}
    mean["forbidden_returned"] = sum(m["forbidden_returned"] for m in per.values())  # a count, never averaged
    return RankingReport(tuple(ks), per, mean)


def to_trec_run(runs: Mapping[str, Sequence[str]], scores: Mapping[str, Sequence[float]] | None = None,
                tag: str = "miva") -> str:  # fmt: skip
    lines = []
    for qid, items in runs.items():
        sc = list((scores or {}).get(qid, [])) or [float(len(items) - i) for i in range(len(items))]
        lines += [
            f"{qid} Q0 {item} {rank} {s:.6f} {tag}" for rank, (item, s) in enumerate(zip(items, sc, strict=False), 1)
        ]
    return "\n".join(lines) + ("\n" if lines else "")


def to_trec_qrels(judgments: Iterable[Judgment], corpus: Mapping[str, Iterable[str]] | None = None) -> str:
    lines = []
    for j in judgments:
        items = set(j.ids) | set(corpus or {})
        for item in sorted(items):
            g = j.grade(item, (corpus or {}).get(item, ()))
            if g > 0:
                lines.append(f"{j.query_id} 0 {item} {g}")
    return "\n".join(lines) + ("\n" if lines else "")
