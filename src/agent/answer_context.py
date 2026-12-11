"""AgentState에서 원본 상태를 유지하며 답변 생성에 전달할 근거를 구성한다."""

import json
from src.agent.state import AgentState
from src.sql_tool.sql_executor import SQLExecutionResult
from src.rag.document import RAGDocument
from dataclasses import dataclass

from typing import Optional, Dict, Any, List, Literal

from src.rag.evidence_formatter import (
    format_rag_evidence as format_rag_documents,
)

MAX_SQL_EVIDENCE_CHARS = 6000
MAX_RAG_EVIDENCE_CHARS = 10000


@dataclass
class PreparedRAGEvidence:
    """답변 생성에 실제로 사용되는 RAG 근거와 처리 상태를 보존한다."""

    status: Literal[
        "not_requested", "no_documents", "context_limit_exceeded", "success"
    ]
    documents: List[RAGDocument]
    retrieved_document_count: Optional[int]
    context: str


@dataclass
class PreparedSQLEvidence:
    """답변 생성에 실제로 사용되는 SQL 근거와 처리 상태를 보존한다."""

    status: Literal[
        "not_requested",
        "rejected",
        "failed",
        "validation_failed",
        "execution_failed",
        "context_limit_exceeded",
        "success",
    ]
    query: Optional[str]
    payload: Optional[Dict[str, Any]]
    context: str


@dataclass
class PreparedAnswerContext:
    """답변 생성에 사용할 통합 근거와 구조화된 데이터를 보존한다."""

    sql_evidence: PreparedSQLEvidence
    rag_evidence: PreparedRAGEvidence
    context: str


def format_sql_result(
    result: SQLExecutionResult,
    max_chars: int,
) -> Optional[str]:
    payload = select_sql_result_payload(result, max_chars)

    return (
        json.dumps(payload, ensure_ascii=False, default=str, indent=2)
        if payload is not None
        else None
    )


def format_sql_evidence(state: AgentState) -> str:

    return prepare_sql_evidence(state).context


def format_rag_evidence(state: AgentState) -> str:

    prepared_evidence = prepare_rag_evidence(state)

    return prepared_evidence.context


def build_answer_context(state: AgentState) -> str:

    return prepare_answer_context(state).context


def select_sql_result_payload(
    result: SQLExecutionResult,
    max_chars: int,
) -> Optional[Dict[str, Any]]:
    """문자 수 예산에 맞는 SQL 근거 데이터를 선택한다.

    원본 행의 순서를 유지하며 예산을 충족하는 연속된 행을 선택한다.
    기본 payload 또는 첫 번째 행을 포함할 수 없으면 None을 반환한다.
    """
    original_row_count = len(result.rows)

    payload = build_sql_result_payload(result, 0)

    size = len(
        json.dumps(
            payload,
            ensure_ascii=False,
            default=str,
            indent=2,
        )
    )

    if size > max_chars:
        return None

    for i in range(1, original_row_count + 1):
        candidate_payload = build_sql_result_payload(result, i)

        candidate_size = len(
            json.dumps(
                candidate_payload,
                ensure_ascii=False,
                default=str,
                indent=2,
            )
        )

        if candidate_size > max_chars:
            break

        payload = candidate_payload

    if result.rows and not payload["rows"]:
        return None

    return payload


def format_selected_rag_evidence(
    documents: List[RAGDocument],
    original_document_count: int,
) -> str:
    """선택된 RAG 문서와 메타데이터를 근거 문자열로 변환한다."""

    context_truncated = len(documents) < original_document_count

    formatted_documents = format_rag_documents(documents)

    return (
        "[RAG Evidence]\n"
        "Status: success\n"
        f"Retrieved document count: {original_document_count}\n"
        f"Included document count: {len(documents)}\n"
        f"Context truncated: {str(context_truncated).lower()}\n\n"
        f"{formatted_documents}"
    )


def select_rag_documents(
    documents: List[RAGDocument],
    max_chars: int,
) -> List[RAGDocument]:
    """문자 수 예산을 충족하는 연속된 RAG 문서를 선택한다."""

    original_document_count = len(documents)
    included_documents: List[RAGDocument] = []

    for i in range(1, original_document_count + 1):
        candidate_documents = documents[:i]

        formatted_evidence = format_selected_rag_evidence(
            candidate_documents,
            original_document_count,
        )

        if len(formatted_evidence) > max_chars:
            break

        included_documents = candidate_documents

    return included_documents


def prepare_rag_evidence(
    state: AgentState,
    included_document_count: Optional[int] = None,
) -> PreparedRAGEvidence:
    """답변 생성에 사용할 RAG 근거와 처리 상태를 구성한다."""

    route = state.get("route")

    if route == "sql":
        return PreparedRAGEvidence(
            status="not_requested",
            documents=[],
            retrieved_document_count=None,
            context="",
        )

    if route not in ["rag", "both"]:
        raise ValueError(f"Invalid route: {route!r}")

    rag_documents = state.get("rag_documents")

    if not isinstance(rag_documents, list):
        raise ValueError("RAG documents must be a list.")

    if not rag_documents:
        return PreparedRAGEvidence(
            status="no_documents",
            documents=[],
            retrieved_document_count=0,
            context=(
                "[RAG Evidence]\n"
                "Status: no_documents\n"
                "검색된 운영 문서가 없습니다."
            ),
        )

    retrieved_document_count = len(rag_documents)

    if included_document_count is None:
        selected_documents = select_rag_documents(rag_documents, MAX_RAG_EVIDENCE_CHARS)
    else:
        selected_documents = rag_documents[:included_document_count]

    if not selected_documents:
        return PreparedRAGEvidence(
            status="context_limit_exceeded",
            documents=[],
            retrieved_document_count=retrieved_document_count,
            context=(
                "[RAG Evidence]\n"
                "Status: context_limit_exceeded\n"
                "문서 검색에는 성공했지만 답변 생성용 입력 크기 제한으로 "
                "검색 근거를 제공할 수 없습니다."
            ),
        )

    context = format_selected_rag_evidence(selected_documents, retrieved_document_count)

    return PreparedRAGEvidence(
        status="success",
        documents=selected_documents,
        retrieved_document_count=retrieved_document_count,
        context=context,
    )


def prepare_sql_evidence(
    state: AgentState,
    included_row_count: Optional[int] = None,
) -> PreparedSQLEvidence:
    """답변 생성에 사용할 SQL 근거와 처리 상태를 구성한다."""

    route = state.get("route")

    if route == "rag":
        return PreparedSQLEvidence(
            status="not_requested", query=None, payload=None, context=""
        )

    if route not in ["sql", "both"]:
        raise ValueError(f"Invalid route: {route!r}")

    generation_errors = {
        "rejected": "SQL 생성이 거부되어 조회 결과를 확보하지 못했습니다.",
        "failed": "SQL 생성에 실패하여 조회 결과를 확보하지 못했습니다.",
    }

    execution_errors = {
        "validation_failed": "SQL 검증에 실패하여 조회 결과를 확보하지 못했습니다.",
        "execution_failed": "SQL 실행에 실패하여 조회 결과를 확보하지 못했습니다.",
    }

    generation_status = state.get("sql_generation_status")
    execution_status = state.get("sql_execution_status")

    if isinstance(generation_status, str) and generation_status in generation_errors:
        return PreparedSQLEvidence(
            status=generation_status,
            query=None,
            payload=None,
            context=(
                "[SQL Evidence]\n"
                f"Status: {generation_status}\n"
                f"{generation_errors[generation_status]}"
            ),
        )

    if generation_status != "success":
        raise ValueError(f"Invalid SQL generation status: {generation_status!r}")

    if isinstance(execution_status, str) and execution_status in execution_errors:
        return PreparedSQLEvidence(
            status=execution_status,
            query=None,
            payload=None,
            context=(
                "[SQL Evidence]\n"
                f"Status: {execution_status}\n"
                f"{execution_errors[execution_status]}"
            ),
        )

    if execution_status != "success":
        raise ValueError(f"Invalid SQL execution status: {execution_status!r}")

    sql_result = state.get("sql_result")

    if not isinstance(sql_result, SQLExecutionResult):
        raise ValueError("SQL result is missing or invalid.")

    sql_query = sql_result.executed_sql

    if not isinstance(sql_query, str) or not sql_query.strip():
        raise ValueError("Executed SQL is missing or invalid.")

    header = (
        "[SQL Evidence]\n" "Status: success\n\n" f"Query:\n{sql_query}\n\n" "Result:\n"
    )

    if included_row_count is None:
        payload = select_sql_result_payload(
            result=sql_result,
            max_chars=MAX_SQL_EVIDENCE_CHARS - len(header),
        )
    else:
        if sql_result.rows and included_row_count == 0:
            raise ValueError("Cannot exclude all returned SQL rows.")

        payload = build_sql_result_payload(
            result=sql_result,
            included_row_count=included_row_count,
        )

    if payload is None:
        return PreparedSQLEvidence(
            status="context_limit_exceeded",
            query=None,
            payload=None,
            context=(
                "[SQL Evidence]\n"
                "Status: context_limit_exceeded\n"
                "SQL 조회에는 성공했지만 답변 생성용 입력 크기 제한으로 "
                "조회 결과를 제공할 수 없습니다."
            ),
        )

    return PreparedSQLEvidence(
        status="success",
        query=sql_query,
        payload=payload,
        context=format_selected_sql_evidence(sql_query, payload),
    )


def prepare_answer_context(
    state: AgentState,
    included_row_count: Optional[int] = None,
    included_document_count: Optional[int] = None,
) -> PreparedAnswerContext:
    """SQL과 RAG의 구조화된 근거 및 통합 Context를 구성한다."""

    sql_evidence = prepare_sql_evidence(state, included_row_count)
    rag_evidence = prepare_rag_evidence(state, included_document_count)

    sql_context = sql_evidence.context
    rag_context = rag_evidence.context

    context = "\n\n".join([text for text in [sql_context, rag_context] if text])

    return PreparedAnswerContext(
        sql_evidence=sql_evidence, rag_evidence=rag_evidence, context=context
    )


def build_sql_result_payload(
    result: SQLExecutionResult,
    included_row_count: int,
) -> Dict[str, Any]:
    """지정된 행 수만큼 SQL 결과 payload를 구성한다."""

    original_row_count = len(result.rows)

    if type(included_row_count) is not int:
        raise ValueError("Included row count must be an integer.")

    if included_row_count < 0 or original_row_count < included_row_count:
        raise ValueError("Included row count is out of range.")

    payload = {
        "columns": result.columns,
        "rows": result.rows[:included_row_count],
        "truncated": result.truncated,
        "context_truncated": included_row_count < original_row_count,
        "original_row_count": original_row_count,
        "included_row_count": included_row_count,
    }

    return payload


def format_selected_sql_evidence(
    query: str,
    payload: Dict[str, Any],
    compact: bool = False,
) -> str:
    """선택된 SQL 결과를 근거 문자열로 변환한다."""

    header = "[SQL Evidence]\n" "Status: success\n\n" f"Query:\n{query}\n\n" "Result:\n"

    if compact:
        return header + json.dumps(
            payload,
            ensure_ascii=False,
            default=str,
            separators=(",", ":"),
            allow_nan=False
        )

    return header + json.dumps(
        payload,
        ensure_ascii=False,
        default=str,
        indent=2,
    )
