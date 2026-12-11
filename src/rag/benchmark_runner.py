from typing import Any, Callable, Dict, List

import time

from src.rag.document import RAGDocument

from src.rag.retrieval_evaluation import (
    find_first_relevant_rank,
    calculate_hit_at_k,
    calculate_mrr,
)


def run_retrieval_benchmark(
    questions: List[Dict[str, Any]],
    retrievers: Dict[str, Callable[[str, int], List[RAGDocument]]],
    top_k: int = 3,
) -> Dict[str, Any]:
    evaluate_results = {}

    for retriever_name, search_fn in retrievers.items():
        ranks_by_query_id = {}
        latencies_ms = []

        for question in questions:
            query_id = question["query_id"]
            query = question["query"]
            relevant_source_keys = question["relevant_source_keys"]

            start_time = time.perf_counter()

            retrieved_documents = search_fn(query, top_k)

            elapsed_ms = (time.perf_counter() - start_time) * 1000
            latencies_ms.append(elapsed_ms)

            ranked_source_keys = [
                document.source_key for document in retrieved_documents
            ]

            query_rank = find_first_relevant_rank(
                ranked_source_keys=ranked_source_keys,
                relevant_source_keys=relevant_source_keys,
            )

            ranks_by_query_id[query_id] = query_rank
            

        hit_at_1 = calculate_hit_at_k(ranks_by_query_id, 1)
        hit_at_3 = calculate_hit_at_k(ranks_by_query_id, 3)
        mrr = calculate_mrr(ranks_by_query_id)

        avg_latency_ms = sum(latencies_ms) / len(latencies_ms) if latencies_ms else 0.0

        evaluate_results[retriever_name] = {
            "hit_at_1": hit_at_1, 
            "hit_at_3": hit_at_3,
            "mrr": mrr,
            "avg_latency_ms": avg_latency_ms,
            "ranks_by_query_id": ranks_by_query_id,
        }


    return evaluate_results