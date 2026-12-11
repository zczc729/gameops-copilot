import pytest
import numpy as np

from src.rag.retrieval_evaluation import (
    find_first_relevant_rank,
    evaluate_query_rank,
    evaluate_all_query_ranks,
    calculate_hit_at_k,
    calculate_mrr,
)



@pytest.mark.parametrize(
    ("ranked_source_keys", "relevant_source_keys", "expected"),
    [
        (["A", "B", "C"], ["A"], 1),
        (["A", "B", "C"], ["C"], 3),
        (["A", "B", "C"], ["D"], None),
        ([], ["A"], None),
    ]
)
def test_find_first_relevant_rank(
    ranked_source_keys,
    relevant_source_keys,
    expected,
):
    result = find_first_relevant_rank(
            ranked_source_keys=ranked_source_keys,
            relevant_source_keys=relevant_source_keys,
        )

    assert result == expected


@pytest.mark.parametrize(
    ("relevant_source_keys", "expected"),
    [
        (["A"], 1),
        (["C"], 2),
        (["B"], 3),
        (["D"], None),
    ]
)
def test_evaluate_query_rank(
    relevant_source_keys,
    expected,
):
    query_vector = np.array([1.0, 0.0])

    document_vectors = np.array([
        [1.0, 0.0],
        [0.0, 1.0],
        [0.8, 0.6],
    ])

    document_source_keys = ["A", "B", "C"]

    result = evaluate_query_rank(
        query_vector=query_vector,
        document_vectors=document_vectors,
        document_source_keys=document_source_keys,
        relevant_source_keys=relevant_source_keys,
    )

    assert result == expected


def test_evaluate_all_query_ranks():
    document_vectors = np.array([
        [1.0, 0.0],
        [0.0, 1.0],
        [0.8, 0.6],
    ])

    document_source_keys = ["A", "B", "C"]

    query_vectors = np.array([
        [1.0, 0.0],
        [0.0, 1.0],
        [1.0, 0.0],
    ])

    questions = [
        {
            "query_id": "Q01",
            "relevant_source_keys": ["A"],
        },
        {
            "query_id": "Q02",
            "relevant_source_keys": ["C"],
        },
        {
            "query_id": "Q03",
            "relevant_source_keys": ["D"],
        },
    ]

    expected = {
        "Q01": 1,
        "Q02": 2,
        "Q03": None,
    }

    result = evaluate_all_query_ranks(
        questions=questions,
        query_vectors=query_vectors,
        document_vectors=document_vectors,
        document_source_keys=document_source_keys,
    )

    assert result == expected


@pytest.mark.parametrize(
    ("k", "expected"),
    [
        (1, 0.5),
        (2, 0.75),
        (3, 0.75),
    ]
)
def test_calculate_hit_at_k(k, expected):
    ranks_by_query_id = {
        "Q01": 1,
        "Q02": 2,
        "Q03": None,
        "Q04": 1,
    }

    result = calculate_hit_at_k(
        ranks_by_query_id,
        k
    )

    assert result == expected


@pytest.mark.parametrize(
    ("ranks_by_query_id", "expected"),
    [
        ({"Q01": 1, "Q02": 2, "Q03": None, "Q04": 1}, 0.625),
        ({"Q01": 1, "Q02": 1}, 1.0),
        ({"Q01": None, "Q02": None}	, 0.0),
    ]
)
def test_calculate_mrr(ranks_by_query_id, expected):
    result = calculate_mrr(ranks_by_query_id)

    assert result == pytest.approx(expected)