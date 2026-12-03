"""The ranking metrics adapter (evals/ranking.py): values checked by hand."""

import math

from evals.ranking import Judgment, evaluate, query_metrics, to_trec_qrels, to_trec_run


def test_precision_recall_mrr_and_hit_by_hand():
    j = Judgment("q", ids={"a": 3, "c": 1})
    m = query_metrics(["x", "a", "y", "c"], j, None, ks=(1, 2, 4))
    assert m["precision@1"] == 0 and m["precision@2"] == 0.5 and m["precision@4"] == 0.5
    assert m["recall@2"] == 0.5 and m["recall@4"] == 1.0 and m["mrr"] == 0.5 and m["hit@1"] == 0


def test_ndcg_uses_graded_gains_and_the_ideal_order():
    j = Judgment("q", ids={"a": 3, "b": 1})
    worst = query_metrics(["b", "a"], j, None, ks=(2,))["ndcg@2"]
    best = query_metrics(["a", "b"], j, None, ks=(2,))["ndcg@2"]
    dcg = 1 / math.log2(2) + 7 / math.log2(3)
    ideal = 7 / math.log2(2) + 1 / math.log2(3)
    assert best == 1.0 and math.isclose(worst, dcg / ideal)


def test_label_rules_grade_any_item_and_recall_counts_the_corpus():
    corpus = {"INC-1": ["symptom:lipsync"], "INC-2": ["symptom:lipsync"], "INC-3": ["symptom:black"]}
    j = Judgment("q", ids={"INC-1": 3}, labels={"symptom:lipsync": 1})
    m = query_metrics(["INC-1", "INC-3"], j, corpus, ks=(2,))
    assert m["recall@2"] == 0.5 and m["precision@2"] == 0.5  # INC-2 is relevant (label) but was not returned


def test_forbidden_items_are_counted_not_averaged():
    j1, j2 = Judgment("q1", ids={"a": 1}, forbidden=frozenset({"secret"})), Judgment("q2", ids={"b": 1})
    rep = evaluate({"q1": ["a", "secret"], "q2": ["b"]}, [j1, j2], ks=(1,))
    assert rep.mean["forbidden_returned"] == 1 and rep.mean["mrr"] == 1.0


def test_trec_exports():
    run = to_trec_run({"q": ["a", "b"]}, {"q": [0.9, 0.5]}, tag="t")
    assert run.splitlines() == ["q Q0 a 1 0.900000 t", "q Q0 b 2 0.500000 t"]
    assert to_trec_qrels([Judgment("q", ids={"a": 3, "z": 0})]) == "q 0 a 3\n"
