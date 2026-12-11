"""Verify completeness using evidence produced at the Answer Context boundary."""

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
import re

import pytest

from src.agent.answer_context import (
    MAX_RAG_EVIDENCE_CHARS,
    MAX_SQL_EVIDENCE_CHARS,
    PreparedRAGEvidence,
    prepare_rag_evidence,
    prepare_sql_evidence,
)
from src.agent.evidence_processor import (
    RAGCompleteness,
    SQLCompleteness,
    analyze_rag_completeness,
    analyze_sql_completeness,
    format_rag_completeness_guidance,
    format_sql_completeness_guidance,
)
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult, limit_result_bytes


MARKER_SQL = "SELECT end_reason AS marker FROM ops.v_session_details WHERE user_id = 42"


def prepare_sql(result):
    return prepare_sql_evidence({
        "route": "sql",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": result,
    })


@pytest.mark.parametrize(
    ("executor_cut", "context_cut", "limitations"),
    [
        (False, False, []),
        (True, False, ["executor_truncated", "incomplete_query_result"]),
        (False, True, ["context_truncated", "incomplete_query_result"]),
        (True, True, ["executor_truncated", "context_truncated", "incomplete_query_result"]),
    ],
    ids=["complete", "executor-only", "context-only", "both"],
)
def test_sql_completeness_uses_counts_from_the_correct_boundary(
    executor_cut, context_cut, limitations,
):
    values = ["첫 행", "두 번째 행" * (MAX_SQL_EVIDENCE_CHARS if context_cut else 1)]
    if executor_cut:
        values.append("Executor에서 제외된 행" * (MAX_SQL_EVIDENCE_CHARS * 10))
    result = SQLExecutionResult(
        ["marker"], [{"marker": value} for value in values], False, executed_sql=MARKER_SQL,
    )
    snapshot = deepcopy(result)
    executor_result = limit_result_bytes(result, max_bytes=MAX_SQL_EVIDENCE_CHARS * 30)
    evidence = prepare_sql(executor_result)
    assert evidence.status == "success"
    assert evidence.payload is not None
    payload_snapshot = deepcopy(evidence.payload)

    completeness = analyze_sql_completeness(evidence.payload)
    included = 1 if context_cut else 2
    assert completeness == SQLCompleteness(
        executor_cut, context_cut, 2, included, not limitations, limitations,
    )
    assert evidence.payload["rows"] == result.rows[:included]
    guidance = format_sql_completeness_guidance(completeness)
    assert f"{included}행" in guidance
    if limitations:
        assert "일부 행이 제외" in guidance
        assert re.search(
            r"SQL(?:에서|이)\s+(?:이미|사전에)\s+계산[^.!?]*집계값"
            r"[^.!?]*실행된\s+SQL의\s+조회 조건\s*(?:과|및)\s*집계 그룹"
            r"[^.!?]*범위[^.!?]*에서만\s+사용할 수 있",
            guidance,
        )
        assert re.search(
            r"일부\s+반환 행[^.!?]*전체\s+집계값[^.!?]*재계산하지\s+마십시오",
            guidance,
        )
    else:
        assert "조회 조건과 집계 범위에 한정" in guidance
    assert evidence.payload == payload_snapshot
    assert result == snapshot


@pytest.mark.parametrize("executor_cut", [False, True], ids=["empty-query", "empty-after-cap"])
def test_sql_zero_returned_rows_do_not_hide_executor_truncation(executor_cut):
    rows = [{"marker": "긴 값" * 100}] if executor_cut else []
    result = limit_result_bytes(
        SQLExecutionResult(["marker"], rows, False, executed_sql=MARKER_SQL), max_bytes=100,
    )
    evidence = prepare_sql(result)
    assert evidence.status == "success"
    assert evidence.payload is not None
    completeness = analyze_sql_completeness(evidence.payload)

    assert completeness == SQLCompleteness(
        executor_cut, False, 0, 0, not executor_cut,
        ["executor_truncated", "incomplete_query_result"] if executor_cut else [],
    )
    guidance = format_sql_completeness_guidance(completeness)
    assert "0행" in guidance
    assert ("전체 쿼리 결과는 아닙니다" in guidance) is executor_cut


@pytest.mark.parametrize(
    ("executor_cut", "context_cut"), [(True, False), (False, True), (True, True)],
    ids=["executor-only", "context-only", "both"],
)
def test_sql_partial_result_guidance_limits_existing_aggregates_to_query_filters(
    executor_cut, context_cut,
):
    payload = {
        "columns": ["platform", "total"],
        "rows": [{"platform": "ios", "total": Decimal("1500")}],
        "truncated": executor_cut,
        "context_truncated": context_cut,
        "original_row_count": 2 if context_cut else 1,
        "included_row_count": 1,
    }
    snapshot = deepcopy(payload)
    guidance = format_sql_completeness_guidance(analyze_sql_completeness(payload))

    assert payload == snapshot
    assert "SQL에서 이미 계산" in guidance
    assert "전체 집계값을 재계산하지" in guidance
    assert any(phrase in guidance for phrase in ("조회 조건", "WHERE", "필터"))


@pytest.mark.parametrize("first_row_fits", [True, False])
def test_sql_context_preserves_sql_aggregate_or_reports_no_payload(monkeypatch, first_row_fits):
    query = (
        "SELECT result, AVG(power_ratio) AS avg_ratio FROM ops.v_stage_attempt_details "
        "WHERE stage_id = 3 GROUP BY result"
    )
    rows = [
        {"result": "win", "avg_ratio": Decimal("1.5000")},
        {"result": "loss", "avg_ratio": Decimal("0.5000")},
    ]
    columns = ["result", "avg_ratio"]
    full = prepare_sql(SQLExecutionResult(columns, rows, False, executed_sql=query))
    empty = prepare_sql(SQLExecutionResult(columns, [], False, executed_sql=query))
    budget = len(full.context) - 1 if first_row_fits else len(empty.context) + 1
    monkeypatch.setattr("src.agent.answer_context.MAX_SQL_EVIDENCE_CHARS", budget)
    evidence = prepare_sql(SQLExecutionResult(columns, rows, False, executed_sql=query))

    if first_row_fits:
        assert evidence.status == "success"
        assert evidence.query == query
        assert evidence.payload is not None
        assert evidence.payload["rows"] == rows[:1]
        serialized = json.loads(evidence.context.split("\nResult:\n", 1)[1])
        assert serialized["rows"] == [{"result": "win", "avg_ratio": "1.5000"}]
        assert analyze_sql_completeness(evidence.payload).context_truncated is True
    else:
        assert evidence.status == "context_limit_exceeded"
        assert evidence.payload is None


def make_document(source_id, content):
    return RAGDocument(
        source_type="knowledge_document", source_id=source_id, title="운영 공지",
        content=content, created_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        metadata={
            "document_type": "operation_notice", "effective_at": None,
            "game_version_id": None, "platform": None, "stage_id": None,
        },
        source_key=f"notice-{source_id}",
    )


@pytest.mark.parametrize("context_cut", [False, True], ids=["all-retrieved", "partial"])
def test_rag_completeness_tracks_retrieved_and_included_documents(context_cut):
    documents = [
        make_document(1, "제공할 문서"),
        make_document(2, "두 번째 문서" * (MAX_RAG_EVIDENCE_CHARS if context_cut else 1)),
    ]
    documents_snapshot = deepcopy(documents)
    evidence = prepare_rag_evidence({"route": "both", "rag_documents": documents})
    evidence_snapshot = deepcopy(evidence)
    assert evidence.status == "success"

    completeness = analyze_rag_completeness(evidence)
    included = 1 if context_cut else 2
    limitations = ["context_truncated", "incomplete_retrieved_documents"] if context_cut else []
    assert completeness == RAGCompleteness(2, included, context_cut, not context_cut, limitations)
    assert evidence.documents == documents[:included]
    guidance = format_rag_completeness_guidance(completeness)
    if context_cut:
        assert "검색된 2개 문서 중 1개 문서" in guidance
        assert "제공되지 않은 문서의 내용을 추측하지" in guidance
        assert "확인할 수 없는 사항" in guidance
        assert "notice-2" not in evidence.context
    else:
        assert "검색된 2개 문서가 모두 제공" in guidance
        assert "질문에 필요한 모든 근거를 포함한다는 의미는 아닙니다" in guidance
        assert "제공된 근거의 범위 내" in guidance
    assert documents == documents_snapshot
    assert evidence == evidence_snapshot


@pytest.mark.parametrize(
    ("route", "content", "status", "retrieved"),
    [
        ("rag", None, "no_documents", 0),
        ("both", "x" * MAX_RAG_EVIDENCE_CHARS, "context_limit_exceeded", 1),
        ("sql", "사용하지 않는 문서", "not_requested", None),
    ],
    ids=["no-documents", "no-document-fits", "not-requested"],
)
def test_rag_non_success_states_are_preserved_before_completeness_analysis(
    route, content, status, retrieved,
):
    documents = [] if content is None else [make_document(1, content)]
    evidence = prepare_rag_evidence({"route": route, "rag_documents": documents})
    snapshot = deepcopy(evidence)

    assert evidence.status == status
    assert evidence.retrieved_document_count == retrieved
    assert evidence.documents == []
    if route == "sql":
        assert evidence.context == ""
    else:
        assert f"Status: {status}" in evidence.context
    with pytest.raises(ValueError, match="status must be success"):
        analyze_rag_completeness(evidence)
    assert evidence == snapshot


def test_rag_unknown_status_is_rejected():
    with pytest.raises(ValueError, match="status must be success"):
        analyze_rag_completeness(PreparedRAGEvidence("failed", [], None, ""))


@pytest.mark.parametrize(
    "missing", ["truncated", "context_truncated", "original_row_count", "included_row_count"],
)
def test_sql_out_of_contract_missing_completeness_field_raises_key_error(missing):
    payload = {
        "columns": ["marker"], "rows": [{"marker": 1}], "truncated": False,
        "context_truncated": False, "original_row_count": 1, "included_row_count": 1,
    }
    del payload[missing]
    with pytest.raises(KeyError) as error:
        analyze_sql_completeness(payload)
    assert error.value.args == (missing,)


@pytest.mark.parametrize(
    ("overrides", "expected_complete", "guidance_fragment"),
    [
        ({"truncated": "false"}, False, "Executor의 반환 제한"),
        ({"original_row_count": "여러"}, True, "1행"),
        ({"included_row_count": "여러"}, True, "여러행"),
        ({"original_row_count": -1, "included_row_count": -1}, True, "-1행"),
        ({"included_row_count": 2}, True, "2행"),
        ({"included_row_count": 0}, True, "0행"),
        ({"context_truncated": True}, False, "전체 쿼리 결과 1행 중 1행"),
    ],
    ids=["string-flag", "string-returned-count", "string-included-count", "negative-counts",
         "included-exceeds-returned", "false-flag-with-omission", "true-flag-with-equal-counts"],
)
def test_sql_out_of_contract_values_can_produce_misleading_guidance(
    overrides, expected_complete, guidance_fragment,
):
    payload = {
        "columns": ["marker"], "rows": [{"marker": 1}], "truncated": False,
        "context_truncated": False, "original_row_count": 1, "included_row_count": 1,
    }
    payload.update(overrides)
    completeness = analyze_sql_completeness(payload)
    assert completeness.all_query_result_rows_included is expected_complete
    assert completeness.executor_returned_row_count == payload["original_row_count"]
    assert completeness.included_row_count == payload["included_row_count"]
    assert guidance_fragment in format_sql_completeness_guidance(completeness)


@pytest.mark.parametrize("retrieved", [None, 0, -1])
def test_rag_out_of_contract_nonpositive_success_count_raises_value_error(retrieved):
    with pytest.raises(ValueError, match="must be positive"):
        analyze_rag_completeness(PreparedRAGEvidence("success", [], retrieved, ""))


def test_rag_out_of_contract_string_success_count_raises_type_error():
    with pytest.raises(TypeError):
        analyze_rag_completeness(PreparedRAGEvidence("success", [], "2", ""))


@pytest.mark.parametrize(
    ("retrieved", "included", "cut", "guidance_fragment"),
    [(1, 2, False, "검색된 1개"), (2.5, 1, True, "검색된 2.5개"),
     (True, 1, False, "검색된 True개"), (1, 0, True, "0개 문서만 제공")],
    ids=["included-exceeds-retrieved", "fractional-count", "boolean-count", "success-with-no-selection"],
)
def test_rag_out_of_contract_counts_can_produce_inconsistent_guidance(
    retrieved, included, cut, guidance_fragment,
):
    documents = [make_document(i, "본문") for i in range(included)]
    completeness = analyze_rag_completeness(PreparedRAGEvidence("success", documents, retrieved, ""))
    assert completeness.included_document_count == included
    assert completeness.context_truncated is cut
    assert completeness.all_retrieved_documents_included is not cut
    assert guidance_fragment in format_rag_completeness_guidance(completeness)
