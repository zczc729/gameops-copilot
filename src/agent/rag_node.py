from typing import Any, Dict

from src.agent.state import AgentState
from src.rag.evidence_formatter import format_rag_evidence


def rag_node(
    state: AgentState,
    rag_service: Any,
) -> Dict[str, Any]:
    """운영 문서 검색 결과 `rag_documents`와 포맷된 `rag_evidence`를 반환한다.

    `rag_question` 키가 없으면 `question`을 읽는다. 선택된 질문이 문자열이 아니거나
    공백을 제외해 비어 있으면 ValueError가 발생한다. 검색 서비스에 상위 3건을 요청한다.
    """
    question = state.get("rag_question", state["question"])

    if not isinstance(question, str):
        raise ValueError("RAG question must be a string.")

    if not question.strip():
        raise ValueError("RAG question must not be empty.")

    documents = rag_service.search(question, top_k=3)

    evidence = format_rag_evidence(documents)

    return {
        "rag_documents": documents,
        "rag_evidence": evidence,
    }
