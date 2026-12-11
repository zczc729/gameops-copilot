from typing import Dict, List, Any


def merge_benchmark_results(
    result_sets: List[Dict[str, Any]],
) -> Dict[str, Any]:
    merge_result = {}

    for result in result_sets:
        for retriever_name, metrics in result.items():
            if retriever_name in merge_result:
                raise ValueError(f"Duplicate retriever: {retriever_name}")

            merge_result[retriever_name] = metrics


    return merge_result