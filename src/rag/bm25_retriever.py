from typing import List
from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi
import numpy as np

from src.rag.document import RAGDocument
from src.rag.retrieval_text import build_retrieval_text


def tokenize_korean(
    text: str,
    kiwi: Kiwi,
) -> List[str]:
    tokens = kiwi.tokenize(text)

    result = []

    for token in tokens:
        result.append((token.form).lower())

    return result


class BM25SearchService:
    def __init__(
        self,
        documents: List[RAGDocument],
    ) -> None:
        self.documents = documents
        self.kiwi = Kiwi()

        tokenized_corpus = []

        for document in documents:
            text = build_retrieval_text(document)
            tokenized_corpus.append(tokenize_korean(text, self.kiwi))

        self.bm25 = BM25Okapi(tokenized_corpus)

    def search(
        self,
        query: str,
        top_k: int = 3,
    ) -> List[RAGDocument]:
        query_tokens = tokenize_korean(query, self.kiwi)
        scores = self.bm25.get_scores(query_tokens)

        top_indexes = np.argsort(scores)[::-1][:top_k]

        result = []

        for index in top_indexes:
            result.append(self.documents[index])

        return result
