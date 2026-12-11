from typing import Any, Dict, List, Optional

import numpy as np
from sentence_transformers import SentenceTransformer, CrossEncoder

from src.rag.document import RAGDocument
from src.rag.retriever import retrieve_documents
from src.rag.retrieval_evaluation import find_first_relevant_rank


def evaluate_retriever_questions(
    questions: List[Dict[str, Any]],
    documents: List[RAGDocument],
    document_vectors: np.ndarray,
    embedding_model: SentenceTransformer,
    reranker_model: CrossEncoder,
    top_k: int = 3,
) -> Dict[str, Optional[int]]:
    ranks_by_query_id = {}

    for question in questions:
        query_id = question["query_id"]
        query = question["query"]
        relevant_source_keys = question["relevant_source_keys"]

        retrieved_documents = retrieve_documents(
            query=query,
            documents=documents,
            document_vectors=document_vectors,
            embedding_model=embedding_model,
            reranker_model=reranker_model,
            top_k=top_k,
        )

        ranked_source_keys = [document.source_key for document in retrieved_documents]

        final_rank = find_first_relevant_rank(
            ranked_source_keys=ranked_source_keys,
            relevant_source_keys=relevant_source_keys
        )


        ranks_by_query_id[query_id] = final_rank

    return ranks_by_query_id