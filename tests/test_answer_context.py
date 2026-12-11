import json
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from src.agent import answer_context
from src.rag.document import RAGDocument
from src.rag.evidence_formatter import format_rag_evidence as format_rag_documents
from src.sql_tool.sql_executor import SQLExecutionResult


@pytest.fixture
def state():
    documents = [
        RAGDocument(
            source_type="operation_policy",
            source_id=source_id,
            source_key=f"policy-{source_id}",
            title=title,
            content=content,
            created_at=datetime(2026, 11, 26, tzinfo=timezone.utc),
            metadata={"section": ["운영"]},
        )
        for source_id, title, content in [
            (30, "환불 정책", "환불 안내"),
            (10, "결제 정책", "결제 안내" * 300),
            (20, "계정 정책", "계정 안내"),
        ]
    ]
    return {
        "question": "결제 금액과 환불 정책을 알려줘.",
        "route": "both",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_query": 'select total_payment_krw as "결제액" from ops.v_user_payment_summary;',
        "sql_result": SQLExecutionResult(
            columns=["결제액"],
            rows=[{"결제액": 300}, {"결제액": 100}],
            truncated=False,
            executed_sql='SELECT total_payment_krw AS "결제액" FROM ops.v_user_payment_summary',
        ),
        "rag_documents": documents,
    }


def test_format_sql_result_serialization():
    amount = Decimal("12345678901234567890.123456789012345678900")
    timestamp = datetime(2026, 11, 26, 3, 4, 5, tzinfo=timezone.utc)
    result = SQLExecutionResult(
        columns=["금액", "일시", "메모", "분류"],
        rows=[{"금액": amount, "일시": timestamp, "메모": None, "분류": "한글"}],
        truncated=False,
    )

    formatted = answer_context.format_sql_result(result, max_chars=6000)
    payload = answer_context.select_sql_result_payload(result, max_chars=6000)

    assert formatted is not None
    assert '"분류": "한글"' in formatted
    assert payload is not None
    assert payload["rows"] == result.rows
    assert isinstance(payload["rows"][0]["금액"], Decimal)
    assert isinstance(payload["rows"][0]["일시"], datetime)
    assert formatted == json.dumps(payload, ensure_ascii=False, default=str, indent=2)
    assert json.loads(formatted) == {
        "columns": ["금액", "일시", "메모", "분류"],
        "rows": [
            {
                "금액": "12345678901234567890.123456789012345678900",
                "일시": "2026-11-26 03:04:05+00:00",
                "메모": None,
                "분류": "한글",
            }
        ],
        "truncated": False,
        "context_truncated": False,
        "original_row_count": 1,
        "included_row_count": 1,
    }


@pytest.mark.parametrize("executor_truncated", [False, True])
@pytest.mark.parametrize(
    ("boundary", "included_count"),
    [
        ("exact_full", 3),
        ("below_full", 2),
        ("no_row_fits", None),
        ("no_structure_fits", None),
        ("exact_empty", 0),
        ("below_empty", None),
    ],
)
def test_format_sql_result_context_limit(boundary, included_count, executor_truncated):
    empty = SQLExecutionResult(["항목"], [], executor_truncated)
    result = SQLExecutionResult(
        ["항목"], [{"항목": "세 번째"}, {"항목": "첫 번째"}, {"항목": "초과" * 100}],
        executor_truncated,
    )
    full_json = answer_context.format_sql_result(result, max_chars=6000)
    empty_json = answer_context.format_sql_result(empty, max_chars=6000)
    assert full_json is not None
    assert empty_json is not None
    limit = {
        "exact_full": len(full_json),
        "below_full": len(full_json) - 1,
        "no_row_fits": len(empty_json),
        "no_structure_fits": 0,
        "exact_empty": len(empty_json),
        "below_empty": len(empty_json) - 1,
    }[boundary]
    if boundary in ("exact_empty", "below_empty"):
        result = empty
    original = deepcopy(result)

    formatted = answer_context.format_sql_result(result, max_chars=limit)
    payload = answer_context.select_sql_result_payload(result, max_chars=limit)

    assert result == original
    if included_count is None:
        assert formatted is None
        assert payload is None
        return
    assert formatted is not None
    assert len(formatted) <= limit
    if boundary in ("exact_full", "exact_empty"):
        assert len(formatted) == limit
    assert json.loads(formatted) == payload == {
        "columns": original.columns,
        "rows": original.rows[:included_count],
        "truncated": executor_truncated,
        "context_truncated": included_count < len(original.rows),
        "original_row_count": len(original.rows),
        "included_row_count": included_count,
    }


@pytest.mark.parametrize(
    ("overrides", "status", "error"),
    [
        ({"route": "rag"}, "not_requested", None),
        ({"route": "sql"}, "success", None),
        ({"route": "both"}, "success", None),
        ({"sql_generation_status": "rejected"}, "rejected", None),
        ({"sql_generation_status": "failed"}, "failed", None),
        ({"sql_execution_status": "validation_failed"}, "validation_failed", None),
        ({"sql_execution_status": "execution_failed"}, "execution_failed", None),
        ({"route": "unknown"}, None, "Invalid route"),
        ({"route": None}, None, "Invalid route"),
        ({"sql_generation_status": "unknown"}, None, "Invalid SQL generation status"),
        ({"sql_generation_status": []}, None, "Invalid SQL generation status"),
        ({"sql_execution_status": "unknown"}, None, "Invalid SQL execution status"),
        ({"sql_execution_status": {}}, None, "Invalid SQL execution status"),
        ({"sql_query": None}, "success", None),
        ({"sql_query": " \t"}, "success", None),
        ({"sql_query": 1}, "success", None),
        ({"sql_result": None}, None, "SQL result"),
        ({"sql_result": {}}, None, "SQL result"),
    ],
)
def test_format_sql_evidence_status(state, overrides, status, error):
    state.update(overrides)
    if status not in ("success", None):
        state.pop("sql_result")
    if error:
        with pytest.raises(ValueError, match=error):
            answer_context.format_sql_evidence(state)
        with pytest.raises(ValueError, match=error):
            answer_context.prepare_sql_evidence(state)
        return

    evidence = answer_context.format_sql_evidence(state)
    prepared = answer_context.prepare_sql_evidence(state)

    assert isinstance(prepared, answer_context.PreparedSQLEvidence)
    assert prepared.status == status
    assert prepared.context == evidence
    if status != "success":
        assert prepared.query is None
        assert prepared.payload is None
    if status == "not_requested":
        assert prepared.context == ""
        return
    assert evidence.splitlines()[:2] == ["[SQL Evidence]", f"Status: {status}"]
    if status == "success":
        assert f"\nQuery:\n{state['sql_result'].executed_sql}\n\n" in evidence
        payload = json.loads(evidence.split("\nResult:\n", 1)[1])
        assert prepared.query == state["sql_result"].executed_sql
        assert prepared.payload == payload
        assert payload["rows"] == state["sql_result"].rows
        assert payload["included_row_count"] == payload["original_row_count"] == 2
    else:
        assert "\nQuery:\n" not in evidence
        assert "\nResult:\n" not in evidence


@pytest.mark.parametrize(
    "boundary", ["exact_full", "partial", "no_row_fits", "header_too_long", "empty"]
)
def test_format_sql_evidence_context_limit(state, monkeypatch, boundary):
    result = state["sql_result"]
    result.truncated = True
    if boundary == "empty":
        result.rows.clear()
    elif boundary == "header_too_long":
        result.executed_sql += " /* " + "조건" * answer_context.MAX_SQL_EVIDENCE_CHARS + " */"
    original = deepcopy(state)

    formatter = answer_context.format_sql_result
    full_json = formatter(result, max_chars=6000)
    empty_json = formatter(SQLExecutionResult(result.columns, [], True), max_chars=6000)
    assert full_json is not None
    assert empty_json is not None
    header = (
        f"[SQL Evidence]\nStatus: success\n\nQuery:\n{state['sql_result'].executed_sql}\n\nResult:\n"
    )
    limit = {
        "exact_full": len(header) + len(full_json),
        "partial": len(header) + len(full_json) - 1,
        "no_row_fits": len(header) + len(empty_json),
        "header_too_long": answer_context.MAX_SQL_EVIDENCE_CHARS,
        "empty": len(header) + len(full_json),
    }[boundary]
    spy = Mock(wraps=answer_context.select_sql_result_payload)
    monkeypatch.setattr(answer_context, "MAX_SQL_EVIDENCE_CHARS", limit)
    monkeypatch.setattr(answer_context, "select_sql_result_payload", spy)

    evidence = answer_context.format_sql_evidence(state)

    spy.assert_called_once_with(result=result, max_chars=limit - len(header))
    prepared = answer_context.prepare_sql_evidence(state)
    assert prepared.context == evidence
    assert state == original
    assert len(evidence) <= answer_context.MAX_SQL_EVIDENCE_CHARS
    if boundary in ("no_row_fits", "header_too_long"):
        assert prepared.status == "context_limit_exceeded"
        assert prepared.query is None
        assert prepared.payload is None
        assert evidence.splitlines()[:2] == [
            "[SQL Evidence]", "Status: context_limit_exceeded"
        ]
        assert "SQL 조회에는 성공" in evidence
        assert "\nQuery:\n" not in evidence
        return
    assert evidence.startswith(header)
    if boundary != "partial":
        assert len(evidence) == limit
    payload = json.loads(evidence.removeprefix(header))
    assert prepared.status == "success"
    assert prepared.query == state["sql_result"].executed_sql
    assert prepared.payload == payload
    expected_rows = original["sql_result"].rows
    assert payload["rows"] == (expected_rows[:1] if boundary == "partial" else expected_rows)
    assert payload["truncated"] is True
    assert payload["context_truncated"] is (boundary == "partial")
    assert payload["original_row_count"] == len(expected_rows)
    assert payload["included_row_count"] == len(payload["rows"])


@pytest.mark.parametrize(
    ("overrides", "status", "error"),
    [
        ({"route": "sql"}, "not_requested", None),
        ({"route": "rag"}, "success", None),
        ({"route": "both"}, "success", None),
        ({"rag_documents": []}, "no_documents", None),
        ({"route": "unknown"}, None, "Invalid route"),
        ({"route": None}, None, "Invalid route"),
        ({"rag_documents": ()}, None, "RAG documents must be a list"),
        ({"rag_documents": None}, None, "RAG documents must be a list"),
    ],
)
def test_format_rag_evidence_status(state, overrides, status, error):
    state.update(overrides)
    if error:
        with pytest.raises(ValueError, match=error):
            answer_context.format_rag_evidence(state)
        with pytest.raises(ValueError, match=error):
            answer_context.prepare_rag_evidence(state)
        return

    evidence = answer_context.format_rag_evidence(state)
    prepared = answer_context.prepare_rag_evidence(state)

    assert isinstance(prepared, answer_context.PreparedRAGEvidence)
    assert prepared.status == status
    assert prepared.context == evidence
    if status == "not_requested":
        assert evidence == ""
        assert prepared.documents == []
        assert prepared.retrieved_document_count is None
        return
    assert evidence.splitlines()[:2] == ["[RAG Evidence]", f"Status: {status}"]
    if status == "success":
        assert prepared.documents == state["rag_documents"]
        assert prepared.retrieved_document_count == len(state["rag_documents"])
        assert evidence.split("\n\n", 1)[1] == format_rag_documents(state["rag_documents"])
    else:
        assert prepared.documents == []
        assert prepared.retrieved_document_count == 0
        assert answer_context.select_rag_documents([], max_chars=10000) == []
        assert "검색된 운영 문서가 없습니다." in evidence


@pytest.mark.parametrize("boundary", ["exact_full", "second_too_long", "first_too_long"])
def test_format_rag_evidence_context_limit(state, monkeypatch, boundary):
    documents = state["rag_documents"]
    original = deepcopy(state)
    full_evidence = answer_context.format_rag_evidence(state)
    full_header, full_body = full_evidence.split("\n\n", 1)
    assert full_body == format_rag_documents(documents)
    first, second, third = documents
    partial_header = full_header.replace(
        "Included document count: 3", "Included document count: 2"
    ).replace("Context truncated: false", "Context truncated: true")
    single_header = partial_header.replace(
        "Included document count: 2", "Included document count: 1"
    )
    smaller_pair = partial_header + "\n\n" + format_rag_documents([first, third])
    first_only = single_header + "\n\n" + format_rag_documents([first])
    limit = {
        "exact_full": len(full_evidence),
        "second_too_long": len(smaller_pair),
        "first_too_long": len(first_only) - 1,
    }[boundary]
    monkeypatch.setattr(answer_context, "MAX_RAG_EVIDENCE_CHARS", limit)

    evidence = answer_context.format_rag_evidence(state)
    prepared = answer_context.prepare_rag_evidence(state)
    selected = answer_context.select_rag_documents(documents, max_chars=limit)

    assert state == original
    assert len(evidence) <= answer_context.MAX_RAG_EVIDENCE_CHARS
    assert prepared.context == evidence
    assert prepared.retrieved_document_count == 3
    if boundary == "first_too_long":
        assert prepared.status == "context_limit_exceeded"
        assert prepared.documents == selected == []
        assert evidence.splitlines()[:2] == [
            "[RAG Evidence]", "Status: context_limit_exceeded"
        ]
        assert "[근거 1]" not in evidence
        return
    if boundary == "second_too_long":
        assert len(partial_header + "\n\n" + format_rag_documents([first, second])) > limit
        assert answer_context.format_rag_evidence(
            {**state, "rag_documents": [first, third, second]}
        ) == smaller_pair
    else:
        assert len(evidence) == limit
    included_count = 1 if boundary == "second_too_long" else 3
    assert prepared.status == "success"
    assert prepared.documents == selected == documents[:included_count]
    assert answer_context.format_selected_rag_evidence(selected, 3) == evidence
    header, body = evidence.split("\n\n", 1)
    assert header.splitlines() == [
        "[RAG Evidence]",
        "Status: success",
        "Retrieved document count: 3",
        f"Included document count: {included_count}",
        f"Context truncated: {str(included_count < 3).lower()}",
    ]
    assert body == format_rag_documents(documents[:included_count])
    assert f"출처 : {first.source_key}" in body


@pytest.mark.parametrize(
    ("route", "sql_status", "rag_status"),
    [
        ("sql", "success", ""),
        ("rag", "", "success"),
        ("both", "success", "success"),
        ("both", "execution_failed", "success"),
        ("both", "context_limit_exceeded", "success"),
        ("both", "success", "context_limit_exceeded"),
    ],
)
def test_build_answer_context(state, monkeypatch, route, sql_status, rag_status):
    state["route"] = route
    if sql_status == "execution_failed":
        state["sql_execution_status"] = sql_status
        state.pop("sql_result")
    if sql_status == "context_limit_exceeded":
        limit = len(answer_context.format_sql_evidence(state)) - 1
        state["sql_result"].rows = [{"결제액": "결제" * limit}]
        monkeypatch.setattr(answer_context, "MAX_SQL_EVIDENCE_CHARS", limit)
    if rag_status == "context_limit_exceeded":
        limit = len(answer_context.format_rag_evidence(state)) - 1
        state["rag_documents"][0].content = "운영" * limit
        monkeypatch.setattr(answer_context, "MAX_RAG_EVIDENCE_CHARS", limit)
    original = deepcopy(state)

    context = answer_context.build_answer_context(state)
    prepared = answer_context.prepare_answer_context(state)

    assert state == original
    assert isinstance(prepared, answer_context.PreparedAnswerContext)
    assert prepared.context == context
    assert prepared.sql_evidence.status == (sql_status or "not_requested")
    assert prepared.rag_evidence.status == (rag_status or "not_requested")
    expected = []
    if sql_status:
        sql_evidence = answer_context.format_sql_evidence(state)
        assert sql_evidence.splitlines()[:2] == ["[SQL Evidence]", f"Status: {sql_status}"]
        expected.append(sql_evidence)
    if rag_status:
        rag_evidence = answer_context.format_rag_evidence(state)
        assert rag_evidence.splitlines()[:2] == ["[RAG Evidence]", f"Status: {rag_status}"]
        expected.append(rag_evidence)
    assert context == "\n\n".join(expected)
    assert context == "\n\n".join(
        evidence.context for evidence in (prepared.sql_evidence, prepared.rag_evidence)
        if evidence.context
    )


@pytest.mark.parametrize("context_size", [5999, 6000, 6001])
def test_prepare_sql_evidence_uses_default_limit_including_query_and_header(state, context_size):
    result = state["sql_result"]
    result.rows = [{"결제액": ""}]
    payload = {
        "columns": ["결제액"],
        "rows": result.rows,
        "truncated": False,
        "context_truncated": False,
        "original_row_count": 1,
        "included_row_count": 1,
    }
    header = f"[SQL Evidence]\nStatus: success\n\nQuery:\n{state['sql_result'].executed_sql}\n\nResult:\n"
    base_size = len(header) + len(json.dumps(payload, ensure_ascii=False, indent=2))
    result.rows[0]["결제액"] = "한" * (context_size - base_size)
    expected = header + json.dumps(payload, ensure_ascii=False, indent=2)
    assert len(expected) == context_size

    prepared = answer_context.prepare_sql_evidence(state)

    if context_size <= 6000:
        assert prepared.status == "success"
        assert prepared.context == expected
        assert prepared.payload == payload
    else:
        assert prepared.status == "context_limit_exceeded"
        assert prepared.payload is None


@pytest.mark.parametrize("context_size", [9999, 10000, 10001])
def test_prepare_rag_evidence_uses_default_limit_including_headers_and_source(state, context_size):
    document = state["rag_documents"][0]
    state["rag_documents"] = [document]
    header = (
        "[RAG Evidence]\n"
        "Status: success\n"
        "Retrieved document count: 1\n"
        "Included document count: 1\n"
        "Context truncated: false\n\n"
        f"[근거 1]\n제목 : {document.title}\n출처 : {document.source_key}\n내용 : "
    )
    document.content = "한" * (context_size - len(header))
    expected = header + document.content
    assert len(expected) == context_size

    prepared = answer_context.prepare_rag_evidence(state)

    assert prepared.retrieved_document_count == 1
    if context_size <= 10000:
        assert prepared.status == "success"
        assert prepared.context == expected
        assert prepared.documents == [document]
    else:
        assert prepared.status == "context_limit_exceeded"
        assert prepared.documents == []
