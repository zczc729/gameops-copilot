import numpy as np

from src.rag.retrieval_ranking import rank_document_indices


def test_rank_document_indices():
    query_vector = np.array([1.0, 0.0])

    document_vectors = np.array([
        [1.0, 0.0],
        [0.0, 1.0],
        [0.8, 0.6],
    ])

    expect = [0, 2, 1]

    result = rank_document_indices(query_vector, document_vectors)

    assert result == expect