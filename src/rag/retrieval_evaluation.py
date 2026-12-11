from typing import Any, Dict, List, Optional
import numpy as np

from src.rag.retrieval_ranking import rank_document_indices

def find_first_relevant_rank(
    ranked_source_keys: List[str],
    relevant_source_keys: List[str],
) -> Optional[int]:
    for index, source in enumerate(ranked_source_keys, start=1):
        if source in relevant_source_keys:
            return index
    
    return None


def evaluate_query_rank(
    query_vector: np.ndarray,
    document_vectors: np.ndarray,
    document_source_keys: List[str],
    relevant_source_keys: List[str],
) -> Optional[int]:
    ranked_indices = rank_document_indices(
        query_vector=query_vector,
        document_vectors=document_vectors,
    )

    ranked_source_keys = [document_source_keys[i] for i in ranked_indices]

    return find_first_relevant_rank(
        ranked_source_keys=ranked_source_keys,
        relevant_source_keys=relevant_source_keys,
    )


def evaluate_all_query_ranks(
    questions: List[Dict[str, Any]],
    query_vectors: np.ndarray,
    document_vectors: np.ndarray,
    document_source_keys: List[str],
) -> Dict[str, Optional[int]]:
    ranks_by_query_id = {}

    for index, question in enumerate(questions):
        query_vector = query_vectors[index]

        query_id = question["query_id"]
        relevant_source_keys = question["relevant_source_keys"]

        result = evaluate_query_rank(
            query_vector=query_vector,
            document_vectors=document_vectors,
            document_source_keys=document_source_keys,
            relevant_source_keys=relevant_source_keys,
        )

        ranks_by_query_id[query_id] = result

    return ranks_by_query_id


def calculate_hit_at_k(
    ranks_by_query_id: Dict[str, Optional[int]],
    k: int,
) -> float:
    total_queries = len(ranks_by_query_id)

    hit_count = 0

    for rank in ranks_by_query_id.values():
        if rank is not None and rank <= k:
            hit_count += 1


    return hit_count / total_queries


def calculate_mrr(
    ranks_by_query_id: Dict[str, Optional[int]],
) -> float:
    total_queries = len(ranks_by_query_id)

    reciprocal_rank = 0

    for rank in ranks_by_query_id.values():
        if rank is not None:
            reciprocal_rank += 1 / rank

    return reciprocal_rank / total_queries