import math

from evals.metrics import mrr, ndcg_at_k, recall_at_k


def test_ndcg_perfect_and_reversed():
    grades = {"a": 3, "b": 2, "c": 0}
    assert ndcg_at_k(["a", "b", "c"], grades) == 1.0
    worst = ndcg_at_k(["c", "b", "a"], grades)
    # hand-computed: dcg = 0 + 3/log2(3) + 7/2 ; idcg = 7 + 3/log2(3)
    expected = (3 / math.log2(3) + 7 / 2) / (7 + 3 / math.log2(3))
    assert abs(worst - expected) < 1e-9


def test_recall_and_mrr():
    grades = {"a": 3, "b": 2, "c": 1}
    assert recall_at_k(["c", "a", "x"], grades, k=2) == 0.5
    assert mrr(["c", "x", "b"], grades) == 1 / 3
    assert mrr(["x"], grades) == 0.0
