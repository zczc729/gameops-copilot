from typing import TypedDict, Literal, List, Optional
from typing_extensions import NotRequired

from src.rag.document import RAGDocument

from src.sql_tool.sql_executor import SQLExecutionResult


class AgentState(TypedDict):
    """Graph의 원본 질문과 각 Node가 추가하는 조회·검색·답변 상태.

    `question`은 필수 입력이다. 나머지 키는 실행 경로에 따라 채워진다.
    비활성 경로의 전용 질문과 생성 거부·실패 시의 `sql_query`는 None이다.
    통합 Graph의 Answer Node가 생성에 성공하면 `final_answer`가 추가된다.
    """

    question: str  # 운영자의 원본 질문
    route: NotRequired[Literal["rag", "sql", "both"]]  # 선택된 검색 경로
    rag_documents: NotRequired[List[RAGDocument]]  # 검색된 원본 문서
    rag_evidence: NotRequired[str]  # Formatter로 변환한 근거
    sql_query: NotRequired[Optional[str]]  # 생성 및 검증할 SQL
    sql_result: NotRequired[Optional[SQLExecutionResult]]
    sql_execution_status: NotRequired[
        Literal["success", "validation_failed", "execution_failed"]
    ]
    sql_generation_status: NotRequired[Literal["success", "rejected", "failed"]]
    sql_question: NotRequired[Optional[str]]
    rag_question: NotRequired[Optional[str]]
    final_answer: NotRequired[str]
