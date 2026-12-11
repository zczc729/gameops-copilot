from typing import List

from src.rag.document import RAGDocument


def format_rag_evidence(
    documents: List[RAGDocument],
) -> str:
    text_list = []

    for rank, document in enumerate(documents, start=1):
        title = document.title
        source_key = document.source_key
        content = document.content

        text_list.append(
            f"[근거 {rank}]\n제목 : {title}\n출처 : {source_key}\n내용 : {content}"
        )

    return "\n\n".join(text_list)
