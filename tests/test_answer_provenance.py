"""Contract tests for the four offline Answer Provenance functions."""

from dataclasses import replace

import pytest
from markdown_it import MarkdownIt

from src.agent.answer_context import prepare_answer_context
from src.agent.answer_provenance import (
    build_sql_limitations,
    build_sql_provenance,
    extract_sql_view_names,
    render_answer_with_provenance,
)
from src.agent.evidence_processor import ProcessedAnswerEvidence, analyze_sql_completeness
from src.sql_tool.sql_executor import SQLExecutionResult
from src.sql_tool.sql_validator import SQLValidationError


SESSION = "ops.v_session_details"
COMMERCE = "ops.v_commerce_events"
QUERY = f"SELECT session_id FROM {SESSION}"
VIEWS = (
    "ops.v_user_payment_summary",
    "ops.v_stage_attempt_details",
    SESSION,
    "ops.v_user_cohort_base",
    "ops.v_crash_event_details",
    COMMERCE,
)
NON_SUCCESS = (
    "not_requested", "failed", "rejected", "validation_failed",
    "execution_failed", "context_limit_exceeded",
)
SYSTEM = "## 시스템 확인 정보"
SOURCES = "**SQL 조회 출처**"
SCOPE = "**근거 제공 범위**"
EXECUTOR_NOTICE = "SQL Executor의 반환 제한으로 일부 조회 결과가 제외되었습니다."
MARKDOWN = MarkdownIt("commonmark")


def evidence_for(*, query=QUERY, returned=1, included=None, executor_truncated=False):
    result = SQLExecutionResult(
        columns=["session_id"],
        rows=[{"session_id": index} for index in range(returned)],
        truncated=executor_truncated,
        executed_sql=query,
    )
    prepared = prepare_answer_context(
        {
            "question": "어떤 세션이 조회됐나요?",
            "route": "sql",
            "sql_generation_status": "success",
            "sql_execution_status": "success",
            "sql_query": f"SELECT payment_id FROM {COMMERCE}",
            "sql_result": result,
        },
        included_row_count=returned if included is None else included,
    )
    return ProcessedAnswerEvidence(
        prepared=prepared,
        sql_completeness=analyze_sql_completeness(prepared.sql_evidence.payload),
        sql_metadata=[],
        grouped_computations={"row_index_base": 0, "groups": []},
        rag_completeness=None,
        rag_metadata=[],
    )


def with_sql_status(evidence, status, query):
    sql = replace(evidence.prepared.sql_evidence, status=status, query=query, payload=None)
    return replace(evidence, prepared=replace(evidence.prepared, sql_evidence=sql), sql_completeness=None)


@pytest.mark.parametrize("view", VIEWS)
def test_extract_single_allowed_view(view):
    assert extract_sql_view_names(f'SELECT * FROM "ops"."{view.split(".")[1]}"') == [view]


def test_extract_nested_views_in_ast_order_without_duplicates():
    query = (
        f"SELECT (SELECT COUNT(*) FROM {COMMERCE}) FROM {SESSION} "
        f"WHERE EXISTS (SELECT 1 FROM {SESSION} WHERE EXISTS "
        "(SELECT 1 FROM ops.v_stage_attempt_details))"
    )
    assert extract_sql_view_names(query) == [SESSION, COMMERCE, "ops.v_stage_attempt_details"]


def test_extract_duplicate_view_once():
    query = f"{QUERY} WHERE EXISTS (SELECT 1 FROM {SESSION})"
    assert extract_sql_view_names(query) == [SESSION]


@pytest.mark.parametrize(
    "query",
    [
        pytest.param("SELECT * FROM ops.sessions", id="base-table"),
        pytest.param("SELECT * FROM v_session_details", id="no-schema"),
        pytest.param("SELECT * FROM gameops.ops.v_session_details", id="database-qualified"),
        pytest.param("", id="empty"),
        pytest.param(" \n\t", id="whitespace"),
        pytest.param(f"SELECT * FROM {SESSION} WHERE (", id="invalid"),
        pytest.param(f"{QUERY}; {QUERY}", id="two-statements"),
        pytest.param(f"EXPLAIN {QUERY}", id="non-select"),
        pytest.param("SELECT 1", id="no-view"),
        pytest.param(f"WITH unused AS ({QUERY}) {QUERY}", id="cte"),
        pytest.param(f"SELECT * FROM {SESSION} CROSS JOIN {COMMERCE}", id="join"),
        pytest.param(f"SELECT * FROM {SESSION}, {COMMERCE}", id="comma-join"),
        pytest.param(f"{QUERY} WHERE EXISTS (SELECT 1 FROM ops.sessions)", id="nested-base-table"),
        pytest.param(f"{QUERY} FOR UPDATE", id="lock"),
        pytest.param(f"SELECT session_id INTO copied FROM {SESSION}", id="select-into"),
        pytest.param(f"SELECT session_id::text FROM {SESSION}", id="cast"),
    ],
)
def test_invalid_or_forbidden_sql_is_rejected(query):
    with pytest.raises(SQLValidationError):
        extract_sql_view_names(query)


@pytest.mark.parametrize("returned", [0, 1, 3], ids=["empty-result", "single-row", "multi-row"])
def test_success_provenance_uses_executed_query_including_zero_rows(returned):
    evidence = evidence_for(returned=returned)
    assert evidence.prepared.sql_evidence.query == QUERY
    assert build_sql_provenance(evidence) == [SESSION]


def test_success_provenance_requires_executed_query():
    evidence = with_sql_status(evidence_for(), "success", None)
    with pytest.raises(ValueError, match="executed query"):
        build_sql_provenance(evidence)


@pytest.mark.parametrize("status", NON_SUCCESS)
def test_non_success_ignores_even_a_query_referencing_an_allowed_view(status):
    evidence = with_sql_status(evidence_for(), status, QUERY)
    assert build_sql_provenance(evidence) == []
    assert render_answer_with_provenance("조회 근거를 제공할 수 없습니다.", evidence) == (
        "조회 근거를 제공할 수 없습니다."
    )


def test_limitations_absent_without_completeness():
    evidence = replace(evidence_for(), sql_completeness=None)
    assert build_sql_limitations(evidence) == []


@pytest.mark.parametrize("returned", [0, 1, 17])
def test_limitations_absent_without_truncation(returned):
    assert build_sql_limitations(evidence_for(returned=returned)) == []


@pytest.mark.parametrize("returned", [0, 1, 3, 500])
def test_executor_only_attributes_count_to_executor_return(returned):
    evidence = evidence_for(returned=returned, executor_truncated=True)
    assert build_sql_limitations(evidence) == [
        EXECUTOR_NOTICE,
        f"Executor가 반환한 {returned}개 행이 모두 답변 생성에 제공되었습니다.",
    ]


@pytest.mark.parametrize(("returned", "included"), [(2, 1), (45, 25), (500, 37)])
@pytest.mark.parametrize("executor_truncated", [False, True], ids=["context-only", "both-stages"])
def test_context_limitations_use_returned_and_included_counts_independently(
    returned, included, executor_truncated
):
    evidence = evidence_for(returned=returned, included=included, executor_truncated=executor_truncated)
    scope = (
        f"답변 Context의 크기 제한으로 반환된 {returned}개 행 중 "
        f"{included}개 행만 제공되었습니다."
    )
    assert build_sql_limitations(evidence) == ([EXECUTOR_NOTICE, scope] if executor_truncated else [scope])


def test_render_sources_preserves_utf8_original_and_markdown_boundary():
    answer = "  한글과 🎮, e\u0301 및 CRLF\r\n\r\n```txt\r\n요약\r\n```"
    result = render_answer_with_provenance(answer, evidence_for())
    assert result.encode("utf-8")[:len(answer.encode("utf-8"))] == answer.encode("utf-8")
    assert result == f"{answer}\n\n{SYSTEM}\n\n{SOURCES}\n\n- `{SESSION}`"
    assert SCOPE not in result


def test_render_limitations_without_sources_has_no_empty_subheading():
    # The renderer handles independently present sections. Production normally
    # derives completeness only after successful SQL evidence preparation.
    success = evidence_for(returned=3, executor_truncated=True)
    evidence = with_sql_status(success, "not_requested", None)
    evidence = replace(evidence, sql_completeness=success.sql_completeness)
    result = render_answer_with_provenance("답변", evidence)
    assert result == (
        f"답변\n\n{SYSTEM}\n\n{SCOPE}\n\n- {EXECUTOR_NOTICE}\n"
        "- Executor가 반환한 3개 행이 모두 답변 생성에 제공되었습니다."
    )
    assert SOURCES not in result


def test_render_multiple_sources_and_limits_keeps_identifiers_in_original_answer():
    query = f"{QUERY} WHERE EXISTS (SELECT 1 FROM {COMMERCE})"
    answer = f"원본 출처는 `{SESSION}`입니다.\n"
    result = render_answer_with_provenance(
        answer, evidence_for(query=query, returned=4, included=2, executor_truncated=True)
    )
    assert result == (
        f"{answer}\n\n{SYSTEM}\n\n{SOURCES}\n\n- `{SESSION}`\n- `{COMMERCE}`\n\n"
        f"{SCOPE}\n\n- {EXECUTOR_NOTICE}\n"
        "- 답변 Context의 크기 제한으로 반환된 4개 행 중 2개 행만 제공되었습니다."
    )


def test_render_without_system_information_returns_original_string():
    answer = "  문서 기반 답변입니다. 🎮 \r\n"
    evidence = with_sql_status(evidence_for(), "not_requested", None)
    assert render_answer_with_provenance(answer, evidence) is answer


def assert_system_heading(markdown):
    tokens = MARKDOWN.parse(markdown)
    assert any(
        token.type == "heading_open" and token.tag == "h2" and token.level == 0
        and tokens[index + 1].content == SYSTEM.removeprefix("## ")
        for index, token in enumerate(tokens)
    )


@pytest.mark.parametrize(("answer", "closing_fence"), [
    pytest.param("```\n요약", "```", id="backticks"),
    pytest.param("~~~\n요약\n", "~~~", id="tildes-with-final-newline"),
    pytest.param("`````sql\nSELECT 1\n```\n요약", "`````", id="shorter-fence-in-code"),
    pytest.param("~~~~text\n요약\n````", "~~~~", id="different-marker-in-code"),
    pytest.param("```sql\nSELECT 1\n```sql", "```", id="closing-fence-with-info-is-code"),
    pytest.param("~~~text\n요약\n    ~~~", "~~~", id="closing-fence-indented-four-spaces"),
    pytest.param("```sql", "```", id="opening-fence-at-end-of-answer"),
    pytest.param("  ```sql\n  SELECT 1", "```", id="indented-top-level-fence"),
    pytest.param("```\n코드\n```\n\n~~~sql\nSELECT 1", "~~~", id="last-of-multiple-fences"),
    pytest.param("한글과 🎮, e\u0301\r\n\r\n```text\r\n요약  \r\n", "```", id="utf8-crlf"),
    pytest.param("~~~~\r요약\r", "~~~~", id="bare-cr"),
    pytest.param(f"```text\n{SYSTEM}", "```", id="system-title-already-inside-code"),
])
def test_render_closes_fence_that_would_absorb_system_heading(answer, closing_fence):
    assert not any(token.type == "heading_open" for token in MARKDOWN.parse(f"{answer}\n\n{SYSTEM}"))

    result = render_answer_with_provenance(answer, evidence_for())
    original_bytes = answer.encode("utf-8")
    assert result.encode("utf-8")[:len(original_bytes)] == original_bytes
    newline = "" if answer.endswith(("\n", "\r")) else "\n"
    assert result[len(answer):] == f"{newline}{closing_fence}\n\n{SYSTEM}\n\n{SOURCES}\n\n- `{SESSION}`"
    assert_system_heading(result)


@pytest.mark.parametrize("answer", [
    pytest.param("조회 결과입니다.", id="plain-text"),
    pytest.param("조회 결과는 `SELECT 1`이며 예시는 ```SELECT 1```입니다.", id="inline-backticks"),
    pytest.param("```sql\nSELECT 1\n```", id="closed-backticks"),
    pytest.param("~~~~text\n요약\n   ~~~~~\t ", id="longer-closer-with-indent-and-whitespace"),
    pytest.param("```\n첫 결과\n```\n\n~~~text\n둘째 결과\n~~~", id="multiple-closed-fences"),
    pytest.param("> ```text\n> 요약", id="open-fence-in-block-quote"),
    pytest.param("- ~~~~text\n  요약", id="open-fence-in-list"),
    pytest.param("- 항목\n\n  > ```text\n  > 요약", id="open-fence-in-block-quote-in-list"),
    pytest.param("- 항목\n\n  ```text\n  요약\n  ```", id="closed-fence-in-list"),
    pytest.param("```bad`info\n요약", id="backtick-in-opening-info-invalidates-fence"),
    pytest.param("    ```text\n    요약", id="indented-code-block-with-fence-literal"),
])
def test_render_keeps_standard_separator_when_fence_cannot_absorb_heading(answer):
    result = render_answer_with_provenance(answer, evidence_for())
    assert result == f"{answer}\n\n{SYSTEM}\n\n{SOURCES}\n\n- `{SESSION}`"
    assert_system_heading(result)


def test_render_leaves_open_fence_when_no_system_information_is_available():
    answer = "```text\n한글 🎮\r\n"
    evidence = with_sql_status(evidence_for(), "not_requested", None)
    assert render_answer_with_provenance(answer, evidence) is answer


def test_render_open_fence_keeps_executor_and_context_notices_outside_code():
    answer = "~~~text\n일부 결과"
    result = render_answer_with_provenance(answer, evidence_for(returned=4, included=2, executor_truncated=True))
    assert result == (
        f"{answer}\n~~~\n\n{SYSTEM}\n\n{SOURCES}\n\n- `{SESSION}`\n\n"
        f"{SCOPE}\n\n- {EXECUTOR_NOTICE}\n"
        "- 답변 Context의 크기 제한으로 반환된 4개 행 중 2개 행만 제공되었습니다."
    )
    assert_system_heading(result)
