"""Check valid Agent evidence and reject individually corrupted fields."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.agent.answer import build_answer_messages
from src.agent.answer_context import prepare_answer_context
from src.agent.context_budget import (
    count_answer_input_tokens,
    fit_answer_evidence_budget,
    load_answer_tokenizer,
)
from src.agent.evidence_processor import (
    format_processed_answer_evidence,
    limit_computation_results,
    process_answer_evidence,
)
from src.agent.evidence_validator import (
    validate_answer_evidence,
    validate_computation_results,
    validate_rag_evidence,
    validate_semantic_metadata,
    validate_sql_evidence,
)
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult


@pytest.fixture(scope="module")
def tokenizer():
    return load_answer_tokenizer().tokenizer


@pytest.fixture
def state():
    return {
        "question": "최근 세션의 접속 시간과 해당 운영 공지를 설명해 주세요.",
        "route": "both",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_query": "SELECT session_id FROM ops.v_session_details",
        "sql_result": SQLExecutionResult(
            ["session_id", "duration_seconds"],
            [
                {"session_id": index, "duration_seconds": Decimal(index * 60)}
                for index in range(1, 5)
            ],
            False,
            executed_sql=(
                "SELECT session_id, duration_seconds FROM ops.v_session_details "
                "ORDER BY session_id"
            ),
        ),
        "rag_documents": [
            RAGDocument(
                "knowledge_document", index, f"공지 {index}", f"공지 본문 {index}",
                datetime(2026, 9, 26, tzinfo=timezone.utc),
                {
                    "document_type": "incident_notice", "effective_at": None,
                    "game_version_id": index, "platform": "ios", "stage_id": None,
                },
                f"notice-{index}",
            )
            for index in range(1, 4)
        ],
    }


def validate(state, evidence, tokenizer, *, context=None, budget=6080):
    if context is None:
        context = format_processed_answer_evidence(evidence)
    return validate_answer_evidence(state, evidence, context, tokenizer, budget)


@pytest.mark.parametrize(
    ("route", "condition", "sql_status", "rag_status"),
    [
        ("sql", "full", "success", "not_requested"),
        ("rag", "full", "not_requested", "success"),
        ("both", "full", "success", "success"),
        ("sql", "zero-rows", "success", "not_requested"),
        ("rag", "no-documents", "not_requested", "no_documents"),
        ("both", "no-documents", "success", "no_documents"),
        ("sql", "rejected", "rejected", "not_requested"),
        ("both", "rejected", "rejected", "success"),
        ("sql", "failed", "failed", "not_requested"),
        ("both", "failed", "failed", "success"),
        ("sql", "validation_failed", "validation_failed", "not_requested"),
        ("both", "validation_failed", "validation_failed", "success"),
        ("sql", "execution_failed", "execution_failed", "not_requested"),
        ("both", "execution_failed", "execution_failed", "success"),
        ("sql", "executor-truncated", "success", "not_requested"),
    ],
)
def test_accepts_graph_evidence(state, tokenizer, route, condition, sql_status, rag_status):
    state["route"] = route
    if route == "sql":
        del state["rag_documents"]
    elif route == "rag":
        for key in ("sql_generation_status", "sql_execution_status", "sql_query", "sql_result"):
            del state[key]
    if condition == "zero-rows":
        state["sql_result"].rows = []
    elif condition == "no-documents":
        state["rag_documents"] = []
    elif condition in {"rejected", "failed"}:
        state.update(sql_generation_status=condition, sql_query=None)
        del state["sql_execution_status"]
        del state["sql_result"]
    elif condition in {"validation_failed", "execution_failed"}:
        state.update(sql_execution_status=condition, sql_result=None)
    elif condition == "executor-truncated":
        state["sql_result"].truncated = True

    evidence = fit_answer_evidence_budget(state, tokenizer, input_budget=6080)

    assert evidence is not None
    assert evidence.prepared.sql_evidence.status == sql_status
    assert evidence.prepared.rag_evidence.status == rag_status
    assert validate_sql_evidence(state, evidence) == []
    assert validate_rag_evidence(state, evidence) == []
    assert validate_semantic_metadata(evidence) == []
    assert validate_computation_results(evidence) == []
    result = validate(state, evidence, tokenizer)
    assert result.valid and result.errors == []


@pytest.mark.parametrize(
    ("rows", "documents", "computations", "executor_truncated"),
    [(4, 3, 3, False), (4, 3, 0, False), (2, 3, 0, False),
     (4, 1, 0, False), (2, 1, 1, True)],
)
def test_accepts_legitimate_omissions(
    state, tokenizer, rows, documents, computations, executor_truncated,
):
    state["sql_result"].truncated = executor_truncated
    evidence = process_answer_evidence(prepare_answer_context(state, rows, documents))
    evidence = limit_computation_results(evidence, computations)

    assert evidence.sql_completeness.executor_truncated is executor_truncated
    assert evidence.sql_completeness.context_truncated is (rows < 4)
    assert evidence.rag_completeness.context_truncated is (documents < 3)
    assert evidence.omitted_computation_count == 2 * rows - computations
    context = format_processed_answer_evidence(evidence)
    budget = count_answer_input_tokens(tokenizer, build_answer_messages(state["question"], context))
    result = validate(state, evidence, tokenizer, context=context, budget=budget)
    assert result.valid and result.errors == []


@pytest.fixture
def evidence(state):
    state["sql_result"].truncated = True
    original = process_answer_evidence(prepare_answer_context(state, 3, 2))
    return deepcopy(limit_computation_results(original, 4))


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("columns", ["invented", "duration_seconds"], "SQL payload"),
        ("original_row_count", 5, "SQL payload"),
        ("included_row_count", 4, "SQL payload"),
        ("truncated", False, "SQL payload"),
        ("context_truncated", False, "SQL payload"),
        ("rows", [], "All returned SQL rows"),
    ],
)
def test_rejects_corrupted_sql_payload(state, evidence, tokenizer, field, value, error):
    evidence.prepared.sql_evidence.payload[field] = value
    assert any(error in item for item in validate_sql_evidence(state, evidence))
    result = validate(state, evidence, tokenizer)
    assert not result.valid and any(error in item for item in result.errors)


@pytest.mark.parametrize(
    ("field", "error"),
    [("executed-query", "SQL query"), ("row-value", "SQL payload"),
     ("row-order", "SQL payload"), ("row-excess", "Included SQL row count"),
     ("completeness", "SQL completeness")],
)
def test_rejects_corrupted_sql_result(state, evidence, tokenizer, field, error):
    raw = evidence.prepared.sql_evidence
    if field == "executed-query":
        raw.query = state["sql_query"]
    elif field == "row-value":
        raw.payload["rows"][0]["session_id"] = 99
    elif field == "row-order":
        raw.payload["rows"].reverse()
    elif field == "row-excess":
        raw.payload["rows"] += [raw.payload["rows"][0]] * 2
    else:
        evidence.sql_completeness.executor_returned_row_count = 99

    assert any(error in item for item in validate_sql_evidence(state, evidence))
    result = validate(state, evidence, tokenizer)
    assert not result.valid and any(error in item for item in result.errors)


@pytest.mark.parametrize(
    ("field", "error"),
    [("content", "RAG documents"), ("source_key", "RAG documents"),
     ("source_id", "RAG documents"), ("order", "RAG documents"),
     ("retrieved-count", "Retrieved RAG document count"),
     ("included-count", "Included RAG document count"),
     ("completeness", "RAG completeness"), ("context-truncated", "RAG completeness")],
)
def test_rejects_corrupted_rag_result(state, evidence, tokenizer, field, error):
    raw = evidence.prepared.rag_evidence
    if field in ("content", "source_id", "source_key"):
        setattr(raw.documents[0], field, 99 if field == "source_id" else "invented")
    elif field == "order":
        raw.documents.reverse()
    elif field == "retrieved-count":
        raw.retrieved_document_count += 1
    elif field == "included-count":
        raw.documents.clear()
    elif field == "context-truncated":
        evidence.rag_completeness.context_truncated = False
    else:
        evidence.rag_completeness.included_document_count += 1

    assert any(error in item for item in validate_rag_evidence(state, evidence))
    result = validate(state, evidence, tokenizer)
    assert not result.valid and any(error in item for item in result.errors)


@pytest.mark.parametrize(("source", "field"), [("sql", "description"), ("rag", "document_type")])
def test_rejects_corrupted_semantic_metadata(state, evidence, tokenizer, source, field):
    metadata = getattr(evidence, f"{source}_metadata")
    metadata[0] = replace(metadata[0], **{field: "invented"})
    error = f"{source.upper()} semantic metadata"
    assert any(error in item for item in validate_semantic_metadata(evidence))
    result = validate(state, evidence, tokenizer)
    assert not result.valid and any(error in item for item in result.errors)


@pytest.mark.parametrize(
    ("where", "field", "value"),
    [
        ("root", "row_index_base", 1),
        ("group", "id", "d99"),
        ("group", "column_name", "session_id"),
        ("group", "source_column_index", 0),
        ("group", "computed_unit", "invented"),
        ("value", "row_index", 99),
        ("value", "computed_value", "9999"),
    ],
)
def test_rejects_corrupted_computations(state, evidence, tokenizer, where, field, value):
    root = evidence.grouped_computations
    group = root["groups"][0]
    target = {"root": root, "group": group, "value": group["values"][0]}[where]
    assert field in target
    target[field] = value
    assert any("Computation results" in item for item in validate_computation_results(evidence))
    result = validate(state, evidence, tokenizer)
    assert not result.valid and any("Computation results" in item for item in result.errors)


def test_rejects_corrupted_omission_count(state, evidence, tokenizer):
    evidence.omitted_computation_count += 1
    assert validate_computation_results(evidence) == ["Omitted computation count is incorrect."]
    result = validate(state, evidence, tokenizer)
    assert not result.valid and result.errors == ["Omitted computation count is incorrect."]


@pytest.mark.parametrize(("source", "status"), [("sql", "execution_failed"), ("rag", "no_documents")])
def test_rejects_corrupted_processing_status(state, evidence, tokenizer, source, status):
    original_context = format_processed_answer_evidence(evidence)
    getattr(evidence.prepared, f"{source}_evidence").status = status
    result = validate(state, evidence, tokenizer, context=original_context)
    assert not result.valid and "Prepared evidence" in result.errors[0]


def test_rejects_corrupted_final_context(state, evidence, tokenizer):
    context = format_processed_answer_evidence(evidence) + "\n근거 없는 결론"
    result = validate(state, evidence, tokenizer, context=context)
    assert not result.valid and result.errors == ["Final context does not match the processed evidence."]


def test_rejects_input_one_token_over_budget(state, evidence, tokenizer):
    context = format_processed_answer_evidence(evidence)
    count = count_answer_input_tokens(tokenizer, build_answer_messages(state["question"], context))
    assert validate(state, evidence, tokenizer, context=context, budget=count).valid
    result = validate(state, evidence, tokenizer, context=context, budget=count - 1)
    assert not result.valid and result.errors == ["Final context exceeds the input token budget."]


@pytest.mark.parametrize(
    "field",
    [
        "sql-row-type", "sql-count-type", "executor-flag-type", "context-flag-type",
        "sql-metadata-type", "rag-metadata-type", "computation-row-index-type",
        "omitted-count-type",
    ],
)
def test_rejects_serialization_changes_from_equal_python_values(state, evidence, tokenizer, field):
    original_context = format_processed_answer_evidence(evidence)
    assert validate(state, evidence, tokenizer, context=original_context).valid
    payload = evidence.prepared.sql_evidence.payload
    if field == "sql-row-type":
        payload["rows"][0]["session_id"] = True
    elif field == "sql-count-type":
        payload["included_row_count"] = 3.0
    elif field == "executor-flag-type":
        payload["truncated"] = 1
    elif field == "context-flag-type":
        payload["context_truncated"] = 1
    elif field == "sql-metadata-type":
        evidence.sql_metadata[0].distinct = 0
    elif field == "rag-metadata-type":
        evidence.rag_metadata[0].game_version_id = True
    elif field == "computation-row-index-type":
        evidence.grouped_computations["groups"][0]["values"][0]["row_index"] = False
    else:
        evidence.omitted_computation_count = float(evidence.omitted_computation_count)

    actual_context = format_processed_answer_evidence(evidence)
    assert actual_context != original_context
    result = validate(state, evidence, tokenizer, context=actual_context)
    assert not result.valid, f"Validator accepted modified wire context for {field}"


def test_rejects_decimal_replaced_by_string_even_when_serialization_matches(state, evidence, tokenizer):
    context = format_processed_answer_evidence(evidence)
    assert validate(state, evidence, tokenizer, context=context).valid
    row = evidence.prepared.sql_evidence.payload["rows"][0]
    assert type(row["duration_seconds"]) is Decimal
    row["duration_seconds"] = str(row["duration_seconds"])

    assert format_processed_answer_evidence(evidence) == context
    assert validate_sql_evidence(state, evidence) == ["SQL payload does not match the original result."]
    assert not validate(state, evidence, tokenizer, context=context).valid


@pytest.mark.parametrize("field", ["decimal-scale", "datetime-offset"])
def test_compares_serialization_against_original_state(state, evidence, tokenizer, field):
    original_context = format_processed_answer_evidence(evidence)
    assert validate(state, evidence, tokenizer, context=original_context).valid
    if field == "decimal-scale":
        row = evidence.prepared.sql_evidence.payload["rows"][0]
        original_value = row["duration_seconds"]
        modified_value = original_value.quantize(Decimal("0.00"))
        row["duration_seconds"] = modified_value
        assert validate_sql_evidence(state, evidence) == []
    else:
        metadata = evidence.rag_metadata[0]
        original_value = metadata.created_at
        modified_value = original_value.astimezone(timezone(timedelta(hours=9)))
        metadata.created_at = modified_value
        assert validate_semantic_metadata(evidence) == []
    assert type(modified_value) is type(original_value) and modified_value == original_value

    modified_context = format_processed_answer_evidence(evidence)
    assert modified_context != original_context
    result = validate(state, evidence, tokenizer, context=modified_context)
    assert not result.valid and result.errors == ["Final context does not match the processed evidence."]


@pytest.mark.parametrize("source", ["sql", "rag"])
def test_rejects_numeric_types_in_completeness(state, evidence, tokenizer, source):
    if source == "sql":
        evidence.sql_completeness.included_row_count = 3.0
        assert validate_sql_evidence(state, evidence) == ["SQL completeness does not match the payload."]
    else:
        evidence.rag_completeness.included_document_count = 2.0
        assert validate_rag_evidence(state, evidence) == ["RAG completeness does not match the evidence."]
    assert not validate(state, evidence, tokenizer).valid


@pytest.mark.parametrize(("tampering", "error"), [
    ("context", "Final context does not match"),
    ("full-context", "Final context does not match"),
    ("computation-omission", "Computation results do not match"),
    ("decimal-scale", "Internal evidence serialization does not match"),
    ("metadata-timezone", "Internal evidence serialization does not match"),
])
def test_legacy_checks_internal_evidence_and_delivered_context(state, tokenizer, tampering, error):
    evidence = deepcopy(process_answer_evidence(prepare_answer_context(state, 3, 2)))
    context = evidence.prepared.context
    budget = count_answer_input_tokens(tokenizer, build_answer_messages(state["question"], context))
    assert validate_answer_evidence(state, evidence, context, tokenizer, budget, legacy_context=True).valid

    if tampering == "context":
        context = prepare_answer_context(state, 4, 3).context
    elif tampering == "full-context":
        context = format_processed_answer_evidence(evidence)
    elif tampering == "computation-omission":
        evidence = limit_computation_results(evidence, 0)
    elif tampering == "decimal-scale":
        row = evidence.prepared.sql_evidence.payload["rows"][0]
        row["duration_seconds"] = row["duration_seconds"].quantize(Decimal("0.00"))
    else:
        metadata = evidence.rag_metadata[0]
        metadata.created_at = metadata.created_at.astimezone(timezone(timedelta(hours=9)))

    result = validate_answer_evidence(state, evidence, context, tokenizer, budget, legacy_context=True)
    assert not result.valid
    assert any(message.startswith(error) for message in result.errors)
