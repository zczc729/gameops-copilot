from typing import Dict, Any, List, Optional
from dataclasses import dataclass, replace
import json

from src.agent.answer_context import PreparedRAGEvidence

from src.agent.answer_context import PreparedAnswerContext
from src.agent.semantic_metadata import (
    SQLProjectionMetadata,
    extract_sql_projection_metadata,
)
from src.agent.rag_semantic_metadata import (
    RAGDocumentMetadata,
    extract_rag_semantic_metadata,
)
from src.agent.deterministic_compute import (
    extract_computation_results,
    group_computation_results,
)

from src.agent.answer_context import format_selected_sql_evidence
from src.agent.semantic_metadata import format_sql_projection_metadata
from src.agent.rag_semantic_metadata import format_rag_semantic_metadata
from src.agent.deterministic_compute import format_grouped_computation_results


@dataclass
class SQLCompleteness:
    """SQL 근거의 전달 완전성과 분석 제약을 보존한다."""

    executor_truncated: bool
    context_truncated: bool
    executor_returned_row_count: int
    included_row_count: int
    all_query_result_rows_included: bool
    limitations: List[str]


@dataclass
class RAGCompleteness:
    """RAG 근거의 전달 완전성과 분석 제약을 보존한다."""

    retrieved_document_count: int
    included_document_count: int
    context_truncated: bool
    all_retrieved_documents_included: bool
    limitations: List[str]


@dataclass
class ProcessedAnswerEvidence:
    """원본 근거와 근거 분석 결과를 보존한다."""

    prepared: PreparedAnswerContext
    sql_completeness: Optional[SQLCompleteness]
    sql_metadata: List[SQLProjectionMetadata]
    grouped_computations: Dict[str, Any]
    rag_completeness: Optional[RAGCompleteness]
    rag_metadata: List[RAGDocumentMetadata]
    omitted_computation_count: int = 0


def format_sql_completeness_guidance(
    completeness: SQLCompleteness,
) -> str:
    """SQL 근거 완전성 분석 결과를 LLM용 지침으로 변환한다."""

    truncated = completeness.executor_truncated
    context_truncated = completeness.context_truncated
    original_row_count = completeness.executor_returned_row_count
    included_row_count = completeness.included_row_count

    aggregation_guidance = (
        " 단, SQL에서 이미 계산되어 제공된 집계값은 "
        "실행된 SQL의 조회 조건과 집계 그룹에 해당하는 범위 내에서만 "
        "사용할 수 있습니다. "
        "일부 반환 행을 이용하여 전체 집계값을 재계산하지 마십시오."
    )

    if truncated and context_truncated:
        return (
            "SQL Executor의 반환 제한과 Answer Context의 크기 제한으로 "
            "두 단계에서 모두 일부 행이 제외되었습니다. "
            f"Executor가 반환한 {original_row_count}행 중 "
            f"{included_row_count}행만 제공되었습니다. "
            "제공된 행을 전체 쿼리 결과로 간주하여 "
            "합계, 평균, 비율, 순위 등을 산출하지 마십시오."
        ) + aggregation_guidance

    if truncated:
        return (
            "SQL Executor의 반환 제한으로 일부 행이 제외되었습니다. "
            f"Executor가 반환한 {original_row_count}행은 모두 제공되었지만 "
            "전체 쿼리 결과는 아닙니다. "
            "제공된 행을 전체 쿼리 결과로 간주하여 "
            "합계, 평균, 비율, 순위 등을 산출하지 마십시오."
        ) + aggregation_guidance

    if context_truncated:
        return (
            "SQL Executor의 반환 결과는 잘리지 않았지만 "
            "Answer Context의 크기 제한으로 일부 행이 제외되었습니다. "
            f"전체 쿼리 결과 {original_row_count}행 중 "
            f"{included_row_count}행만 제공되었습니다. "
            "제공된 행을 전체 쿼리 결과로 간주하여 "
            "합계, 평균, 비율, 순위 등을 산출하지 마십시오."
        ) + aggregation_guidance

    return (
        "SQL Executor와 Answer Context 구성 과정에서 제외된 행이 없습니다. "
        f"쿼리가 반환한 {included_row_count}행이 모두 제공되었습니다. "
        "단, 분석 범위는 실행된 SQL 쿼리의 조회 조건과 집계 범위에 한정됩니다."
    )


def analyze_sql_completeness(
    payload: Dict[str, Any],
) -> SQLCompleteness:
    """SQL 근거의 전달 완전성과 분석 제약을 분석한다."""

    truncated = payload["truncated"]
    context_truncated = payload["context_truncated"]
    original_row_count = payload["original_row_count"]
    included_row_count = payload["included_row_count"]

    all_query_result_rows_included = not (truncated or context_truncated)
    limitations: List[str] = []

    if truncated:
        limitations.append("executor_truncated")

    if context_truncated:
        limitations.append("context_truncated")

    if truncated or context_truncated:
        limitations.append("incomplete_query_result")

    return SQLCompleteness(
        executor_truncated=truncated,
        context_truncated=context_truncated,
        executor_returned_row_count=original_row_count,
        included_row_count=included_row_count,
        all_query_result_rows_included=all_query_result_rows_included,
        limitations=limitations,
    )


def analyze_rag_completeness(
    evidence: PreparedRAGEvidence,
) -> RAGCompleteness:
    """RAG 근거의 전달 완전성과 분석 제약을 분석한다."""

    if evidence.status != "success":
        raise ValueError("RAG evidence status must be success.")

    retrieved_document_count = evidence.retrieved_document_count

    if retrieved_document_count is None or retrieved_document_count <= 0:
        raise ValueError("Retrieved document count must be positive.")

    included_document_count = len(evidence.documents)

    context_truncated = included_document_count < retrieved_document_count
    all_retrieved_documents_included = not context_truncated

    limitations: List[str] = []

    if context_truncated:
        limitations.append("context_truncated")

    if not all_retrieved_documents_included:
        limitations.append("incomplete_retrieved_documents")

    return RAGCompleteness(
        retrieved_document_count=retrieved_document_count,
        included_document_count=included_document_count,
        context_truncated=context_truncated,
        all_retrieved_documents_included=all_retrieved_documents_included,
        limitations=limitations,
    )


def format_rag_completeness_guidance(
    completeness: RAGCompleteness,
) -> str:
    """RAG 근거 완전성 분석 결과를 LLM용 지침으로 변환한다."""

    retrieved_document_count = completeness.retrieved_document_count
    included_document_count = completeness.included_document_count
    context_truncated = completeness.context_truncated

    if context_truncated:
        return (
            "Answer Context의 크기 제한으로 일부 검색 문서가 제외되었습니다. "
            f"검색된 {retrieved_document_count}개 문서 중 "
            f"{included_document_count}개 문서만 제공되었습니다. "
            "제공되지 않은 문서의 내용을 추측하지 마십시오. "
            "제공된 근거만으로 확인할 수 없는 사항은 명확히 밝히십시오."
        )

    return (
        f"검색된 {retrieved_document_count}개 문서가 모두 제공되었습니다. "
        "단, 검색된 문서가 질문에 필요한 모든 근거를 "
        "포함한다는 의미는 아닙니다. "
        "제공된 근거의 범위 내에서만 답변하십시오."
    )


def process_answer_evidence(
    prepared: PreparedAnswerContext,
) -> ProcessedAnswerEvidence:
    """준비된 SQL과 RAG 근거를 분석한다."""

    sql_evidence = prepared.sql_evidence
    rag_evidence = prepared.rag_evidence

    sql_completeness = None
    sql_metadata = []
    grouped_computations = {"row_index_base": 0, "groups": []}
    rag_completeness = None
    rag_metadata = []

    if sql_evidence.status == "success":
        sql_completeness = analyze_sql_completeness(
            payload=sql_evidence.payload,
        )
        sql_metadata = extract_sql_projection_metadata(
            query=sql_evidence.query,
            output_columns=sql_evidence.payload["columns"],
        )
        computation_results = extract_computation_results(
            payload=sql_evidence.payload,
            metadata_list=sql_metadata,
        )
        grouped_computations = group_computation_results(
            results=computation_results,
            columns=sql_evidence.payload["columns"],
        )

    if rag_evidence.status == "success":
        rag_completeness = analyze_rag_completeness(
            evidence=rag_evidence,
        )
        rag_metadata = extract_rag_semantic_metadata(
            documents=rag_evidence.documents,
        )

    return ProcessedAnswerEvidence(
        prepared=prepared,
        sql_completeness=sql_completeness,
        sql_metadata=sql_metadata,
        grouped_computations=grouped_computations,
        rag_completeness=rag_completeness,
        rag_metadata=rag_metadata,
    )


def format_processed_answer_evidence(
    evidence: ProcessedAnswerEvidence,
) -> str:
    """분석된 근거를 최종 Answer Context 문자열로 구성한다."""

    sql_evidence = evidence.prepared.sql_evidence
    rag_evidence = evidence.prepared.rag_evidence

    sections: List[str] = []

    if sql_evidence.status == "success":
        format_sql_evidence = format_selected_sql_evidence(
            sql_evidence.query, sql_evidence.payload, compact=True
        )
        format_completeness = "[SQL Completeness]\n" + format_sql_completeness_guidance(
            evidence.sql_completeness
        )
        format_sql_metadata = format_sql_projection_metadata(
            evidence.sql_metadata, compact=True
        )
        format_grouped_computation = format_grouped_computation_results(
            evidence.grouped_computations
        )

        sections.extend(
            [
                format_sql_evidence,
                format_completeness,
                format_sql_metadata,
                format_grouped_computation,
            ]
        )
    else:
        sections.append(sql_evidence.context)

    sections.append(format_computation_coverage(evidence))
    sections.append(rag_evidence.context)

    if rag_evidence.status == "success":
        format_rag_completeness = (
            "[RAG Completeness]\n"
            + format_rag_completeness_guidance(evidence.rag_completeness)
        )
        format_rag_metadata = format_rag_semantic_metadata(
            evidence.rag_metadata, compact=True
        )

        sections.extend([format_rag_completeness, format_rag_metadata])

    return "\n\n".join(section for section in sections if section)


def format_computation_coverage(
    evidence: ProcessedAnswerEvidence,
) -> str:
    """예산으로 제외된 파생 계산값 정보를 문자열로 변환한다."""

    if evidence.omitted_computation_count == 0:
        return ""

    included_count = sum(
        len(group["values"])
        for group in evidence.grouped_computations["groups"]
    )

    payload = {
        "included_computation_count": included_count,
        "omitted_computation_count": evidence.omitted_computation_count,
        "omission_reason": "derived_context_budget",
    }

    return "[Derived Computation Coverage]\n" + json.dumps(
        payload,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
        allow_nan=False,
    )



def limit_computation_results(
    evidence: ProcessedAnswerEvidence,
    max_count: int,
) -> ProcessedAnswerEvidence:
    """파생 계산값을 지정된 개수까지 포함한다."""

    groups = evidence.grouped_computations["groups"]
    selected_groups = []
    remaining = max_count

    original_count = sum(
        len(group["values"]) for group in groups
    )

    for group in groups:
        if remaining <= 0:
            break

        values = group["values"][:remaining]

        if values:
            selected_groups.append({
                **group,
                "values": values,
            })

            remaining -= len(values)

    included_count = max_count - remaining

    return replace(
        evidence,
        grouped_computations={
            "row_index_base": 0,
            "groups": selected_groups,
        },
        omitted_computation_count=(
            evidence.omitted_computation_count
            + original_count
            - included_count
        ),
    )