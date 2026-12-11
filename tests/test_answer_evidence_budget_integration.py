"""Offline checks across the Answer evidence, budget, and request boundaries."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import json
import re
from unittest.mock import Mock

import pytest

from scripts.answer_context_format_fixtures import DATASET, build_fixtures
from src.agent.answer import MAX_ANSWER_OUTPUT_TOKENS, build_answer_messages, generate_answer
from src.agent.answer_context import (
    MAX_RAG_EVIDENCE_CHARS,
    MAX_SQL_EVIDENCE_CHARS,
    build_answer_context,
    build_sql_result_payload,
    prepare_answer_context,
)
from src.agent.context_budget import (
    INPUT_HEADROOM_TOKENS,
    calculate_input_token_budget,
    count_answer_input_tokens,
    fit_answer_evidence_budget,
    fit_computation_budget,
    load_answer_tokenizer,
)
from src.agent.deterministic_compute import group_computation_results
from src.agent.evidence_processor import (
    format_computation_coverage,
    format_processed_answer_evidence,
    limit_computation_results,
    process_answer_evidence,
)
from src.agent.prompts.answer import get_answer_prompt
from src.rag.document import RAGDocument
from src.sql_tool.sql_executor import SQLExecutionResult


QUERY = (
    'SELECT session_id, duration_seconds AS "경과 초", end_reason '
    'FROM ops.v_session_details ORDER BY session_id DESC'
)
QUESTION = "  최근 세션의 접속 시간과 공지를 설명해 주세요.  "


def document(rank, content="운영 공지 내용", *, with_metadata=True):
    return RAGDocument(
        "knowledge_document", 20 - rank, f"운영 공지 {rank}", content,
        datetime(2026, 9, 26, tzinfo=timezone.utc),
        {
            "document_type": "operation_notice", "effective_at": None,
            "game_version_id": 1, "platform": "ios", "stage_id": None,
        } if with_metadata else {},
        f"notice-{rank}",
    )


def state_with_evidence(route="both", *, row_count=4, documents=None, reason="정상 종료"):
    return {
        "route": route, "question": QUESTION,
        "sql_generation_status": "success", "sql_execution_status": "success",
        "sql_query": "SELECT session_id FROM ops.v_session_details",
        "sql_result": SQLExecutionResult(
            ["session_id", "경과 초", "end_reason"],
            [
                {"session_id": row_count - i, "경과 초": Decimal(60 * (i + 1)),
                 "end_reason": reason}
                for i in range(row_count)
            ],
            False, executed_sql=QUERY,
        ),
        "rag_documents": [document(1), document(2)] if documents is None else documents,
    }


def processed(state, rows=None, documents=None):
    return process_answer_evidence(prepare_answer_context(
        state, included_row_count=rows, included_document_count=documents,
    ))


def group_values(evidence):
    return [(g["id"], item["row_index"], item["computed_value"])
            for g in evidence.grouped_computations["groups"] for item in g["values"]]


@pytest.fixture(scope="module")
def archived_cases():
    fixtures = {entry["question_id"]: evidence for entry, evidence in build_fixtures()}
    stored = {q["question_id"]: q["contexts"]["format_b"] for q in json.loads(DATASET.read_bytes())}
    results_file = (
        DATASET.parent / "answer_context_format_evaluation" / "20261201_155307_504102" / "results.json"
    )
    executed = {r["question_id"]: r["context"] for r in json.loads(results_file.read_bytes())
                if r["context_format"] == "format_b"}
    assert len(fixtures) == 12 and fixtures.keys() == stored.keys() == executed.keys()
    return fixtures, stored, executed


@pytest.mark.parametrize("question_id", [f"ACF1_{number:03d}" for number in range(1, 13)])
def test_production_formatter_matches_archived_b(archived_cases, question_id):
    fixtures, stored, executed = archived_cases
    fixture = fixtures[question_id]
    before = deepcopy(fixture.prepared)
    evidence = process_answer_evidence(fixture.prepared)
    if fixture.omitted_count:
        # Archived ACF1_010 suppressed a specific middle value. Supply that
        # selection to compare the format independently of the prefix policy.
        assert len(group_values(evidence)) == len(fixture.calculations) + fixture.omitted_count
        evidence = replace(
            evidence, omitted_computation_count=fixture.omitted_count,
            grouped_computations=group_computation_results(
                fixture.calculations, fixture.sql_payload["columns"],
            ),
        )
    wire = format_processed_answer_evidence(evidence).encode("utf-8")
    assert wire == stored[question_id].encode("utf-8") == executed[question_id].encode("utf-8")
    assert fixture.prepared == before


def test_explicit_counts_bypass_legacy_limits_and_preserve_source_order():
    state = state_with_evidence(
        reason="긴 SQL 결과" * MAX_SQL_EVIDENCE_CHARS,
        documents=[document(1, "긴 운영 공지" * MAX_RAG_EVIDENCE_CHARS), document(2)],
    )
    before = deepcopy(state)
    legacy = prepare_answer_context(state)
    assert legacy.context == build_answer_context(state)
    assert legacy.sql_evidence.status == legacy.rag_evidence.status == "context_limit_exceeded"
    excluded = process_answer_evidence(legacy)
    assert excluded.sql_completeness is excluded.rag_completeness is None
    assert format_processed_answer_evidence(excluded) == legacy.context
    explicit = processed(state, 2, 1)
    assert explicit.prepared.sql_evidence.payload == build_sql_result_payload(state["sql_result"], 2)
    assert explicit.prepared.sql_evidence.payload["rows"] == state["sql_result"].rows[:2]
    assert explicit.prepared.sql_evidence.query == QUERY != state["sql_query"]
    assert explicit.prepared.rag_evidence.documents == state["rag_documents"][:1]
    context = format_processed_answer_evidence(explicit)
    assert QUERY in context and "출처 : notice-1\n" in context and "notice-2" not in context
    assert explicit.sql_completeness.included_row_count == 2
    assert explicit.rag_completeness.included_document_count == 1
    assert len(explicit.rag_metadata) == 1
    assert state == before


@pytest.mark.parametrize("status", ["rejected", "failed", "validation_failed", "execution_failed"])
@pytest.mark.parametrize("has_docs", [False, True], ids=["no-documents", "rag-success"])
def test_processing_preserves_sql_failure_and_rag_status(status, has_docs):
    state = state_with_evidence(documents=[document(1)] if has_docs else [])
    status_key = ("sql_generation_status" if status in ("rejected", "failed")
                  else "sql_execution_status")
    state.update({status_key: status, "sql_result": None})
    before = deepcopy(state)
    evidence = processed(state, 0, int(has_docs))
    context = format_processed_answer_evidence(evidence)

    assert evidence.prepared.sql_evidence.status == status
    assert evidence.prepared.sql_evidence.context in context
    assert evidence.sql_completeness is None and evidence.sql_metadata == []
    assert "[SQL Completeness]" not in context and "[SQL Semantic Metadata]" not in context
    assert "[Deterministic Computation]" not in context
    assert evidence.prepared.rag_evidence.status == ("success" if has_docs else "no_documents")
    assert bool(evidence.rag_completeness) == bool(evidence.rag_metadata) == has_docs
    assert state == before


def test_empty_sql_rows_and_missing_metadata_do_not_create_extra_sections():
    state = state_with_evidence(row_count=0, documents=[document(1, with_metadata=False)])
    state["sql_result"] = SQLExecutionResult(
        ["marker"], [], False, executed_sql="SELECT '한글' AS marker FROM ops.v_session_details WHERE session_id = 0",
    )
    evidence = processed(state, 0, 1)
    context = format_processed_answer_evidence(evidence)
    assert evidence.sql_completeness.all_query_result_rows_included
    assert evidence.sql_completeness.included_row_count == 0
    assert evidence.prepared.sql_evidence.status == "success"
    assert context.count("Status: success") == 2
    assert re.findall(r"^\[[A-Za-z ]+\]$", context, re.MULTILINE) == [
        "[SQL Evidence]", "[SQL Completeness]", "[RAG Evidence]", "[RAG Completeness]",
    ]


def test_repeated_computation_limit_preserves_original_rows_and_group_indices():
    state = state_with_evidence("sql", row_count=5)
    state["sql_result"].rows[1]["경과 초"] = None
    before = deepcopy(state)
    full = processed(state, 5, 0)
    full_before = deepcopy(full)
    assert group_values(full) == [
        ("d0", 0, "1"), ("d0", 2, "3"), ("d0", 3, "4"), ("d0", 4, "5"),
        ("d1", 0, "0.01666666666666666666666666667"), ("d1", 2, "0.05"),
        ("d1", 3, "0.06666666666666666666666666667"), ("d1", 4, "0.08333333333333333333333333333"),
    ]
    for group in full.grouped_computations["groups"]:
        assert state["sql_result"].columns[group["source_column_index"]] == group["column_name"] == "경과 초"

    kept_all = limit_computation_results(full, 9)
    partial = limit_computation_results(kept_all, 5)
    fewer = limit_computation_results(partial, 3)
    none = limit_computation_results(fewer, 0)
    assert kept_all == full and format_computation_coverage(kept_all) == ""
    for selected, count in [(partial, 5), (fewer, 3), (none, 0), (limit_computation_results(none, 0), 0)]:
        assert group_values(selected) == group_values(full)[:count]
        assert selected.prepared == full.prepared
        assert selected.sql_completeness == full.sql_completeness
        assert json.loads(format_computation_coverage(selected).split("\n", 1)[1]) == {
            "included_computation_count": count, "omitted_computation_count": 8 - count,
            "omission_reason": "derived_context_budget",
        }
    assert none.grouped_computations["groups"] == []
    selected_rows = processed(state, 2, 0)
    assert [index for _, index, _ in group_values(selected_rows)] == [0, 0]
    assert selected_rows.omitted_computation_count == 0 and selected_rows.sql_completeness.context_truncated
    assert full == full_before and state == before


@pytest.fixture(scope="module")
def gemma():
    try:
        return load_answer_tokenizer().tokenizer
    except FileNotFoundError as exc:
        pytest.skip(f"locally installed Gemma 4 E4B files required: {exc.filename}")


def measured(tokenizer, state, evidence, version="v2"):
    context = format_processed_answer_evidence(evidence)
    return count_answer_input_tokens(tokenizer, build_answer_messages(state["question"], context, version))


def test_output_reservation_matches_request_at_minimum_input_window():
    reserve = MAX_ANSWER_OUTPUT_TOKENS + INPUT_HEADROOM_TOKENS
    assert MAX_ANSWER_OUTPUT_TOKENS == 2048 and INPUT_HEADROOM_TOKENS == 64
    assert calculate_input_token_budget(8192) == 6080
    assert calculate_input_token_budget(reserve + 1) == 1
    with pytest.raises(ValueError, match="Input token budget must be positive"):
        calculate_input_token_budget(reserve)
    with pytest.raises(ValueError, match="Input token budget must be positive"):
        calculate_input_token_budget(reserve - 1)


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_gemma_budget_boundary_counts_exact_generation_request(gemma, version):
    state = state_with_evidence("both", row_count=1, documents=[document(1)])
    full = processed(state, 1, 1)
    context = format_processed_answer_evidence(full)
    client = Mock()
    client.chat.completions.create.return_value.choices = [
        Mock(finish_reason="stop", message=Mock(content="답변"))
    ]
    assert generate_answer(client, state["question"], context, prompt_version=version) == "답변"
    messages = [
        {"role": "system", "content": get_answer_prompt(version)},
        {"role": "user", "content": f"[User Question]\n{state['question']}\n\n[Evidence Context]\n{context}"},
    ]
    client.chat.completions.create.assert_called_once_with(
        model="gemma4:e4b", messages=messages, temperature=0,
        max_tokens=MAX_ANSWER_OUTPUT_TOKENS, reasoning_effort="none",
    )
    expected_wire = (
        f"<bos><|turn>system\n{messages[0]['content'].strip()}<turn|>\n"
        f"<|turn>user\n{messages[1]['content'].strip()}<turn|>\n<|turn>model\n"
    )
    count = len(gemma.encode(expected_wire, add_special_tokens=False).ids)
    budget = calculate_input_token_budget(count + MAX_ANSWER_OUTPUT_TOKENS + INPUT_HEADROOM_TOKENS)
    assert budget == count == measured(gemma, state, full, version)
    assert fit_answer_evidence_budget(state, gemma, budget, version) == full
    smaller = fit_answer_evidence_budget(state, gemma, budget - 1, version)
    assert smaller is None or measured(gemma, state, smaller, version) <= budget - 1


def test_gemma_prefers_dropping_derived_values_to_dropping_sql_rows(gemma):
    state = state_with_evidence("sql", row_count=8)
    full = processed(state, 8, 0)
    for count in [0, 5]:
        limited = limit_computation_results(full, count)
        budget = measured(gemma, state, limited)
        assert budget < measured(gemma, state, full)
        assert fit_computation_budget(full, gemma, state["question"], budget) == limited
        assert fit_answer_evidence_budget(state, gemma, budget) == limited


def test_gemma_checks_full_computations_before_costlier_partial_context(gemma, archived_cases):
    fixtures, _, _ = archived_cases
    fixture = fixtures["ACF1_003"]
    question = next(
        q["question"] for q in json.loads(DATASET.read_bytes()) if q["question_id"] == "ACF1_003"
    )
    state = {"question": question}
    full = process_answer_evidence(fixture.prepared)
    partial = limit_computation_results(full, len(fixture.calculations) - 1)
    budget = measured(gemma, state, full)
    assert measured(gemma, state, partial) > budget
    assert fit_computation_budget(full, gemma, question, budget) == full


def test_mixed_context_places_coverage_between_computations_and_rag():
    evidence = limit_computation_results(processed(state_with_evidence(), 4, 2), 1)
    context = format_processed_answer_evidence(evidence)
    assert re.findall(r"^\[[A-Za-z ]+\]$", context, re.MULTILINE) == [
        "[SQL Evidence]",
        "[SQL Completeness]",
        "[SQL Semantic Metadata]",
        "[Deterministic Computation]",
        "[Derived Computation Coverage]",
        "[RAG Evidence]",
        "[RAG Completeness]",
        "[RAG Semantic Metadata]",
    ]


@pytest.mark.parametrize("route", ["sql", "rag", "both"])
def test_gemma_rebuilds_evidence_for_retained_prefixes(gemma, route):
    state = state_with_evidence(
        route, reason="비정상 종료 세션 세부 사항 " * 35,
        documents=[document(1), document(2, "장애 공지 상세 문구 " * 100)],
    )
    before = deepcopy(state)
    keep_rows = 1 if route != "rag" else 0
    keep_docs = 1 if route != "sql" else 0
    rebuilt = processed(state, keep_rows, keep_docs)
    minimum = limit_computation_results(rebuilt, 0)
    budget = measured(gemma, state, minimum)
    fitted = fit_answer_evidence_budget(state, gemma, budget)
    assert fitted == minimum == fit_answer_evidence_budget(state, gemma, budget)
    assert measured(gemma, state, fitted) == budget
    assert fit_answer_evidence_budget(state, gemma, budget - 1) is None
    assert fitted.omitted_computation_count == len(group_values(rebuilt))
    if keep_rows:
        assert fitted.prepared.sql_evidence.payload["rows"] == state["sql_result"].rows[:1]
        assert fitted.sql_completeness.context_truncated
    if keep_docs:
        assert fitted.prepared.rag_evidence.documents == state["rag_documents"][:1]
        assert fitted.rag_completeness.context_truncated
        assert [meta.source_key for meta in fitted.rag_metadata] == ["notice-1"]
    assert state == before


@pytest.mark.parametrize(
    ("question_repeats", "budget", "retained_rows"),
    [(0, 5368, 169), (82, 6080, 167)],
    ids=["executor-boundary", "long-question"],
)
def test_gemma_restores_f06_rows_before_computations(gemma, question_repeats, budget, retained_rows):
    # Context Format F06, starting with the Executor's 170 of 200 rows.
    state = state_with_evidence("sql", documents=[])
    state["question"] = "첫 세션의 시간과 조회 전체의 최장 여부를 설명해 주세요."
    if question_repeats:
        state["question"] += " " + "범위와 근거를 설명해 주세요. " * question_repeats
    state["sql_result"] = SQLExecutionResult(
        ["session_id", "s"],
        [{"session_id": n + 1, "s": Decimal(f"{1307 + 11*n}.00")} for n in range(170)],
        True,
        executed_sql="SELECT session_id, duration_seconds AS s FROM ops.v_session_details ORDER BY session_id",
    )
    before = deepcopy(state)
    retained = processed(state, retained_rows, 0)
    original_only = limit_computation_results(retained, 0)
    assert measured(gemma, state, original_only) <= budget
    if not question_repeats:
        assert measured(gemma, state, original_only) == 5368
    larger = limit_computation_results(processed(state, retained_rows + 1, 0), 0)
    assert measured(gemma, state, larger) > budget

    fitted = fit_answer_evidence_budget(state, gemma, budget)
    assert fitted == original_only == fit_answer_evidence_budget(state, gemma, budget)
    assert fitted.prepared.sql_evidence.payload["rows"] == state["sql_result"].rows[:retained_rows]
    assert fitted.sql_completeness.executor_truncated and fitted.sql_completeness.context_truncated
    assert fitted.omitted_computation_count == 2 * retained_rows
    assert state == before


def test_gemma_checks_full_original_prefix_despite_nonmonotone_completeness(gemma):
    columns = ["갑", "을", "병", "정"]
    projection = ", ".join(f'duration_seconds AS "{column}"' for column in columns)
    state = state_with_evidence("sql", documents=[])
    state["question"] = "반환된 각 초 단위 컬럼을 분·시간으로 설명해 주세요."
    state["sql_result"] = SQLExecutionResult(
        columns,
        [
            {column: Decimal(f"{271 + 7*n + 71*i}.0") for i, column in enumerate(columns)}
            for n in range(53)
        ],
        False,
        executed_sql=f"SELECT {projection} FROM ops.v_session_details ORDER BY session_id",
    )
    full = limit_computation_results(processed(state, 53, 0), 0)
    partial = limit_computation_results(processed(state, 52, 0), 0)
    budget = measured(gemma, state, full)
    assert budget == 4322 < measured(gemma, state, partial)
    assert fit_answer_evidence_budget(state, gemma, budget) == full
    assert fit_answer_evidence_budget(state, gemma, budget - 1).sql_completeness.included_row_count == 50


def test_gemma_adds_computations_only_after_both_prefixes_are_fixed(gemma):
    state = state_with_evidence(
        row_count=12, reason="비정상 종료 세션 세부 사항 " * 35,
        documents=[document(1), document(2), document(3, "장애 공지 상세 문구 " * 650)],
    )
    state["sql_result"].rows[1]["경과 초"] = None
    before = deepcopy(state)
    retained = processed(state, 9, 2)
    expected = limit_computation_results(retained, 3)
    budget = measured(gemma, state, expected)
    for rows, docs in ((10, 2), (9, 3)):
        assert measured(gemma, state, limit_computation_results(processed(state, rows, docs), 0)) > budget

    fitted = fit_answer_evidence_budget(state, gemma, budget)
    assert fitted == expected
    assert measured(gemma, state, fitted) == budget
    assert fitted.sql_completeness.included_row_count == 9
    assert fitted.rag_completeness.included_document_count == 2
    assert [meta.source_key for meta in fitted.rag_metadata] == ["notice-1", "notice-2"]
    assert group_values(fitted) == [("d0", 0, "1"), ("d0", 2, "3"), ("d0", 3, "4")]
    assert fitted.omitted_computation_count == 13
    assert state == before


def test_gemma_distinguishes_empty_sql_from_a_minimum_that_exceeds_budget(gemma):
    empty = state_with_evidence("sql", row_count=0, documents=[])
    evidence = processed(empty, 0, 0)
    budget = measured(gemma, empty, evidence)
    assert fit_answer_evidence_budget(empty, gemma, budget) == evidence
    assert evidence.prepared.sql_evidence.status == "success"
    assert evidence.sql_completeness.all_query_result_rows_included

    nonempty = state_with_evidence("sql", row_count=1, documents=[])
    assert fit_answer_evidence_budget(nonempty, gemma, budget) is None


def test_gemma_restores_ranked_rag_prefix_after_checking_minimum(gemma):
    state = state_with_evidence(
        "rag", documents=[document(i, "운영 공지 상세 내용 " * 35) for i in range(1, 6)],
    )
    before = deepcopy(state)
    expected = processed(state, 0, 4)
    budget = measured(gemma, state, expected)
    assert measured(gemma, state, processed(state, 0, 5)) > budget

    fitted = fit_answer_evidence_budget(state, gemma, budget)
    assert fitted == expected
    assert fitted.rag_completeness.context_truncated
    assert fitted.prepared.rag_evidence.documents == state["rag_documents"][:4]
    assert [meta.source_key for meta in fitted.rag_metadata] == [f"notice-{i}" for i in range(1, 5)]
    assert state == before
