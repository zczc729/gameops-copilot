import numpy as np


def rank_document_indices(
    query_vector: np.ndarray,
    document_vectors: np.ndarray,
) -> list[int]:
    scores = np.dot(document_vectors, query_vector)

    ranked_indices = np.argsort(scores)

    return ranked_indices[::-1].tolist()