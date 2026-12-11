"""Semantic metadata contracts and regressions using the installed SQLGlot."""

import json
import re
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import sqlglot
from sqlalchemy.engine import Engine
from sqlglot import exp

from src.agent import semantic_metadata as metadata
from src.agent.answer_context import prepare_sql_evidence
from src.agent.schema_context import SQL_SCHEMA_CONTEXT
from src.sql_tool.sql_executor import execute_read_query
from src.sql_tool.sql_validator import ALLOWED_VIEWS

SESSION = "ops.v_session_details"
PAYMENT = "ops.v_user_payment_summary"
STAGE = "ops.v_stage_attempt_details"
COHORT = "ops.v_user_cohort_base"
CRASH = "ops.v_crash_event_details"
COMMERCE = "ops.v_commerce_events"

EXPECTED_COUNTS = {
    PAYMENT: 4, STAGE: 17, SESSION: 11, COHORT: 9, CRASH: 14, COMMERCE: 12,
}
EXPECTED_NULLABLE = {
    PAYMENT: set(),
    STAGE: set(),
    SESSION: {"ended_at", "ended_day_kst", "duration_seconds", "end_reason"},
    COHORT: {"last_login_at"},
    CRASH: {
        "stage_attempt_id", "stage_code", "reconnected_session_id",
        "reconnected_at", "reconnect_seconds",
    },
    COMMERCE: {
        "refund_id", "refund_reason", "refund_completed_at", "refund_completed_day_kst",
    },
}
EXPECTED_UNITS = {
    PAYMENT: {"total_payment_krw": "KRW", "successful_payment_count": "count"},
    STAGE: {
        "attempted_at": "timestamp", "ended_at": "timestamp",
        "user_power_snapshot": "power", "recommended_power_snapshot": "power",
        "power_ratio": "ratio", "attempt_number": "count", "stamina_spent": "stamina",
    },
    SESSION: {
        "started_at": "timestamp", "ended_at": "timestamp",
        "started_day_kst": "date", "ended_day_kst": "date", "duration_seconds": "seconds",
    },
    COHORT: {
        "signup_at": "timestamp", "signup_day_kst": "date", "d1_day_kst": "date",
        "account_level": "level", "current_power": "power", "last_login_at": "timestamp",
    },
    CRASH: {
        "occurred_at": "timestamp", "occurred_day_kst": "date",
        "reconnected_at": "timestamp", "reconnect_seconds": "seconds",
    },
    COMMERCE: {
        "amount_krw": "KRW", "event_at": "timestamp", "event_day_kst": "date",
        "refund_completed_at": "timestamp", "refund_completed_day_kst": "date",
    },
}


@pytest.fixture(scope="module")
def view_definitions():
    schema = Path(__file__).resolve().parents[1] / "db" / "schema.sql"
    definitions = re.findall(
        r"^CREATE VIEW (ops\.\w+) AS\s*(SELECT\b.*?);",
        schema.read_text(encoding="utf-8"),
        flags=re.MULTILINE | re.DOTALL,
    )
    return {view: sqlglot.parse_one(query, read="postgres") for view, query in definitions}


def test_registry_view_names_match_validator_and_schema_context(view_definitions):
    allowed = {f"{schema}.{view}" for schema, view in ALLOWED_VIEWS}
    prompt_views = set(re.findall(r"^\[View \d+: (ops\.\w+)\]", SQL_SCHEMA_CONTEXT, re.M))
    assert allowed == prompt_views == set(EXPECTED_COUNTS) == set(metadata.SQL_SEMANTIC_METADATA)
    assert allowed <= set(view_definitions)
    assert sum(map(len, metadata.SQL_SEMANTIC_METADATA.values())) == 67


@pytest.mark.parametrize("view", EXPECTED_COUNTS)
def test_registry_columns_match_ddl_and_have_expected_units_and_nulls(view, view_definitions):
    definition = view_definitions[view]
    if isinstance(definition, exp.Union):
        assert len(definition.left.expressions) == len(definition.right.expressions)
        definition = definition.left  # PostgreSQL takes UNION output names from the left.
    columns = [projection.alias_or_name for projection in definition.expressions]
    registry = metadata.SQL_SEMANTIC_METADATA[view]
    assert len(columns) == EXPECTED_COUNTS[view]
    assert set(columns) == set(registry)
    assert {name for name, item in registry.items() if item.null_semantics} == EXPECTED_NULLABLE[view]
    assert {name: item.unit for name, item in registry.items() if item.unit} == EXPECTED_UNITS[view]
    for name in columns:
        item = metadata.get_sql_column_metadata(view, name)
        assert (item.view_name, item.column_name) == (view, name)
        assert item.description.strip()


@pytest.mark.parametrize(
    ("view", "column", "field", "facts"),
    [
        (PAYMENT, "total_payment_krw", "interpretation_guidance", ("환불 차감 전", "기간 필터")),
        (PAYMENT, "calculated_payment_grade", "description", ("0원", "30,000", "100,000")),
        (STAGE, "power_ratio", "description", ("나눈", "넷째 자리")),
        (STAGE, "stamina_spent", "description", ("중단", "이전 클리어", "재시도 비용")),
        (SESSION, "duration_seconds", "null_semantics", ("종료", "기록")),
        (COHORT, "d1_day_kst", "interpretation_guidance", ("24시간", "세션")),
        (CRASH, "stage_code", "null_semantics", ("전투 시도", "LEFT JOIN")),
        (CRASH, "reconnected_at", "null_semantics", ("재접속", "세션 ID")),
        (COMMERCE, "amount_krw", "interpretation_guidance", ("succeeded", "completed", "뺀다")),
        (COMMERCE, "event_at", "description", ("paid_at", "requested_at")),
        (COMMERCE, "refund_completed_at", "null_semantics", ("결제 행", "requested", "approved", "rejected")),
    ],
)
def test_registry_documents_schema_semantics(view, column, field, facts):
    value = getattr(metadata.get_sql_column_metadata(view, column), field)
    assert all(fact in value for fact in facts)


def projection(sql):
    return sqlglot.parse_one(f"SELECT {sql} FROM {SESSION}", read="postgres").expressions[0]


@pytest.mark.parametrize(
    "query",
    [
        "", "  \n ", "-- comment", f"SELECT user_id FROM {SESSION} WHERE )",
        "SELECT 'unterminated", 'SELECT "unterminated', "SELECT 1 /* unterminated",
        f"SELECT user_id FROM {SESSION}; SELECT 1",
        f"SELECT user_id FROM {SESSION}; -- comment\nSELECT 1",
        f"SELECT user_id FROM {SESSION};;",
        f"SELECT user_id FROM {SESSION} UNION ALL SELECT user_id FROM {SESSION}",
    ],
)
def test_parse_sql_select_declines_unparseable_or_non_single_select(query):
    assert metadata.parse_sql_select(query) is None


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT user_id FROM {SESSION};",
        f"SELECT user_id FROM {SESSION}; -- comment",
        f"SELECT user_id FROM {SESSION}; /* comment containing ; SELECT 2 */",
    ],
)
def test_parse_sql_select_accepts_one_select_with_optional_trailing_comment(query):
    assert isinstance(metadata.parse_sql_select(query), exp.Select)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (SESSION, (SESSION, "v_session_details")),
        (f"{SESSION} AS s", (SESSION, "s")),
        ('"ops"."v_session_details" AS "S"', (SESSION, "S")),
        ("OPS.V_SESSION_DETAILS AS S", (SESSION, "s")),
        ('"OPS"."v_session_details"', None),
        ("v_session_details", None),
        ("ops.users", None),
        (f"{SESSION}()", None),
        (f"other_database.{SESSION}", None),
        (f"gameops.{SESSION}", None),
        (f"{SESSION} AS s(user_id, session_id)", None),
        (f"{SESSION} AS s JOIN {COHORT} AS u ON s.user_id = u.user_id", None),
        (f"{SESSION} AS s, {COHORT} AS u", None),
        (f"(SELECT user_id FROM {SESSION}) AS s", None),
    ],
)
def test_extract_sql_source_view_resolves_only_supported_sources(source, expected):
    select = metadata.parse_sql_select(f"SELECT 1 FROM {source}")
    assert metadata.extract_sql_source_view(select) == expected


@pytest.mark.parametrize(
    "query",
    [
        "SELECT 1",
        f"WITH x AS (SELECT user_id FROM {SESSION}) SELECT user_id FROM x",
        f"WITH x AS (SELECT user_id FROM {SESSION}) SELECT user_id FROM {SESSION}",
    ],
)
def test_extract_sql_source_view_rejects_select_without_supported_outer_binding(query):
    assert metadata.extract_sql_source_view(metadata.parse_sql_select(query)) is None


@pytest.mark.parametrize(
    ("sql", "source_alias", "expected"),
    [
        ("user_id", "s", "user_id"),
        ("USER_ID", "s", "user_id"),
        ('"user_id"', "s", "user_id"),
        ('"USER_ID"', "s", None),
        ("s.user_id", "s", "user_id"),
        ("S.user_id", "s", "user_id"),
        ('"S".user_id', "S", "user_id"),
        ('"S".user_id', "s", None),
        ("other.user_id", "s", None),
        ("s.missing", "s", None),
        ("s.*", "s", None),
        ("ops.v_session_details.user_id", "v_session_details", "user_id"),
        ("incorrect.v_session_details.user_id", "v_session_details", None),
        ("other_database.ops.v_session_details.user_id", "v_session_details", None),
    ],
)
def test_resolve_sql_column_uses_postgresql_identifier_and_qualification_rules(sql, source_alias, expected):
    item = metadata.resolve_sql_column(projection(sql), SESSION, source_alias)
    assert (item.column_name if item else None) == expected


@pytest.mark.parametrize(
    ("sql", "alias", "node"),
    [
        ("user_id", None, exp.Column),
        ('user_id AS "사용자 ID"', "사용자 ID", exp.Column),
        ("COUNT(*) AS total", "total", exp.Count),
    ],
)
def test_unwrap_sql_projection(sql, alias, node):
    expression, explicit_alias = metadata.unwrap_sql_projection(projection(sql))
    assert type(expression) is node
    assert explicit_alias == alias


@pytest.mark.parametrize(
    ("sql", "function", "operand", "distinct"),
    [
        ("COUNT(*)", "count", exp.Star, False),
        ("COUNT(ended_at)", "count", exp.Column, False),
        ("COUNT(ALL ended_at)", "count", exp.Column, False),
        ("COUNT(DISTINCT ended_at)", "count", exp.Column, True),
        *((f"{function}(duration_seconds)", function, exp.Column, False)
          for function in ("sum", "avg", "min", "max")),
        *((f"{function}(DISTINCT duration_seconds)", function, exp.Column, True)
          for function in ("sum", "avg", "min", "max")),
    ],
)
def test_extract_sql_aggregation_for_supported_nodes(sql, function, operand, distinct):
    expression = projection(sql)
    if distinct:
        assert isinstance(expression.this, exp.Distinct)
        assert len(expression.this.expressions) == 1
    aggregation = metadata.extract_sql_aggregation(expression)
    assert (aggregation.function, type(aggregation.operand), aggregation.distinct) == (
        function, operand, distinct,
    )


@pytest.mark.parametrize(
    ("sql", "node", "operand_node"),
    [
        ("COUNT(1)", exp.Count, exp.Literal),
        ("SUM(duration_seconds + 1)", exp.Sum, exp.Add),
        ("AVG(SUM(duration_seconds))", exp.Avg, exp.Sum),
        ("COUNT(DISTINCT user_id, session_id)", exp.Count, exp.Distinct),
        ("COUNT(DISTINCT (user_id, session_id))", exp.Count, exp.Distinct),
        ("COUNT(DISTINCT *)", exp.Count, exp.Distinct),
        ("COUNT(* EXCEPT(user_id))", exp.Count, exp.Star),
        ("COUNT(s.*)", exp.Count, exp.Column),
        ("COUNT((user_id))", exp.Count, exp.Paren),
        ("SUM(CASE WHEN user_id = 1 THEN 1 ELSE 0 END)", exp.Sum, exp.Case),
        ("SUM(CAST(user_id AS INT))", exp.Sum, exp.Cast),
        ("AVG(COALESCE(duration_seconds, 0))", exp.Avg, exp.Coalesce),
        ("COUNT(user_id) OVER ()", exp.Window, exp.Count),
        ("COUNT(user_id) FILTER (WHERE user_id > 1)", exp.Filter, exp.Count),
        ("COUNT(user_id) WITHIN GROUP (ORDER BY session_id)", exp.WithinGroup, exp.Count),
        ("MIN(user_id ORDER BY session_id)", exp.Min, exp.Order),
        ("COUNT(user_id, session_id)", exp.Count, exp.Column),
        ("COUNT(*, user_id)", exp.Count, exp.Star),
        ("MIN(user_id, session_id)", exp.Min, exp.Column),
        ("MAX(user_id, session_id)", exp.Max, exp.Column),
    ],
)
def test_unsupported_aggregate_ast_yields_no_aggregation(sql, node, operand_node):
    expression = projection(sql)
    assert type(expression) is node
    assert type(expression.this) is operand_node
    if sql in {
        "COUNT(user_id, session_id)", "COUNT(*, user_id)",
        "MIN(user_id, session_id)", "MAX(user_id, session_id)",
    }:
        assert len(expression.expressions) == 1
    assert metadata.extract_sql_aggregation(expression) is None


def test_sqlglot_rejects_extra_sum_argument_during_parse():
    assert metadata.parse_sql_select(f"SELECT SUM(user_id, session_id) FROM {SESSION}") is None


@pytest.mark.parametrize(
    ("sql", "unit", "description_words"),
    [
        ("COUNT(*)", "count", ("행", "개수")),
        ("COUNT(duration_seconds)", "count", ("duration_seconds", "NULL", "개수")),
        ("COUNT(DISTINCT duration_seconds)", "count", ("duration_seconds", "중복", "개수")),
        ("SUM(duration_seconds)", "seconds", ("duration_seconds", "합계")),
        ("AVG(duration_seconds)", "seconds", ("duration_seconds", "평균")),
        ("MIN(duration_seconds)", "seconds", ("duration_seconds", "최솟값")),
        ("MAX(duration_seconds)", "seconds", ("duration_seconds", "최댓값")),
        ("AVG(DISTINCT duration_seconds)", "seconds", ("duration_seconds", "중복", "평균")),
    ],
)
def test_aggregate_helpers_describe_result_and_propagate_compatible_units(sql, unit, description_words):
    aggregation = metadata.extract_sql_aggregation(projection(sql))
    source = (
        None if isinstance(aggregation.operand, exp.Star)
        else metadata.get_sql_column_metadata(SESSION, aggregation.operand.name)
    )
    assert metadata.resolve_aggregation_unit(aggregation, source) == unit
    description = metadata.build_aggregation_description(aggregation, source)
    assert all(word in description for word in description_words)
    null_semantics = metadata.resolve_aggregation_null_semantics(aggregation)
    if aggregation.function == "count":
        assert null_semantics is None
    else:
        assert null_semantics != source.null_semantics
        assert all(word in null_semantics for word in ("행이 없거나", "모두 NULL", "0"))
    guidance = metadata.build_aggregation_guidance(aggregation, source)
    assert ("한 번만" in guidance) is aggregation.distinct


@pytest.mark.parametrize("source_present", [False, True])
def test_aggregate_helpers_decline_unknown_function(source_present):
    source = metadata.get_sql_column_metadata(SESSION, "duration_seconds") if source_present else None
    aggregation = metadata.SQLAggregation("median", projection("duration_seconds"), False)
    assert metadata.resolve_aggregation_unit(aggregation, source) is None
    assert metadata.resolve_aggregation_null_semantics(aggregation) is None
    assert metadata.build_aggregation_description(aggregation, source) is None
    assert metadata.build_aggregation_guidance(aggregation, source) is None


@pytest.mark.parametrize(("sql", "unit"), [("COUNT(missing)", "count"), ("SUM(missing)", None)])
def test_missing_source_metadata_prevents_aggregate_projection(sql, unit):
    expression = projection(sql)
    aggregation = metadata.extract_sql_aggregation(expression)
    assert metadata.resolve_aggregation_unit(aggregation, None) == unit
    assert metadata.build_aggregation_description(aggregation, None) is None
    assert metadata.build_aggregation_guidance(aggregation, None)
    assert metadata.build_aggregation_projection_metadata(
        aggregation, "output", expression, SESSION, "v_session_details"
    ) is None


@pytest.mark.parametrize(
    ("sql", "view", "misleading_instruction"),
    [
        ("COUNT(amount_krw)", COMMERCE, "각각 합산한다"),
        ("MAX(duration_seconds)", SESSION, "평균은 종료가 기록된 세션"),
        ("SUM(DISTINCT amount_krw)", COMMERCE, "각각 합산한다"),
    ],
)
def test_aggregate_guidance_does_not_repeat_inapplicable_source_instructions(
    sql, view, misleading_instruction,
):
    aggregation = metadata.extract_sql_aggregation(projection(sql))
    source = metadata.get_sql_column_metadata(view, aggregation.operand.name)
    guidance = metadata.build_aggregation_guidance(aggregation, source)
    assert misleading_instruction not in guidance


@pytest.mark.parametrize(
    ("sql", "view"),
    [
        ("SUM(started_at)", SESSION),
        ("AVG(ended_day_kst)", SESSION),
        ("AVG(platform)", SESSION),
        ("SUM(is_first_attempt)", STAGE),
        ("MIN(is_first_attempt)", STAGE),
        ("MAX(has_adena)", STAGE),
    ],
)
def test_builtin_aggregate_without_postgresql_overload_yields_no_metadata(sql, view):
    assert metadata.extract_sql_projection_metadata(f"SELECT {sql} FROM {view}", ["result"]) == []


def test_sum_of_attempt_ordinals_is_not_presented_in_event_count_units():
    result = metadata.extract_sql_projection_metadata(
        f"SELECT SUM(attempt_number) AS result FROM {STAGE}", ["result"],
    )
    assert not result or result[0].unit != "count"


@pytest.mark.parametrize(
    ("sql", "view", "unit"),
    [
        ("SUM(successful_payment_count)", PAYMENT, "count"),
        ("AVG(total_payment_krw)", PAYMENT, "KRW"),
        ("MIN(started_at)", SESSION, "timestamp"),
        ("MAX(ended_day_kst)", SESSION, "date"),
        ("MAX(platform)", SESSION, None),
        ("AVG(session_id)", SESSION, None),
        ("COUNT(has_adena)", STAGE, "count"),
    ],
)
def test_supported_aggregate_uses_only_known_result_units(sql, view, unit):
    result = metadata.extract_sql_projection_metadata(f"SELECT {sql} FROM {view}", ["value"])
    assert len(result) == 1
    assert result[0].unit == unit


def test_distinct_amount_and_session_average_guidance_respect_aggregate_scope():
    [amount] = metadata.extract_sql_projection_metadata(
        f"SELECT SUM(DISTINCT amount_krw) FROM {COMMERCE}", ["sum"],
    )
    assert amount.unit == "KRW"
    assert "한 번만" in amount.interpretation_guidance

    regular, distinct = metadata.extract_sql_projection_metadata(
        f"SELECT AVG(duration_seconds), AVG(DISTINCT duration_seconds) FROM {SESSION}",
        ["regular_average", "distinct_average"],
    )
    source = metadata.get_sql_column_metadata(SESSION, "duration_seconds")
    assert source.interpretation_guidance in regular.interpretation_guidance
    assert source.interpretation_guidance not in distinct.interpretation_guidance


def test_column_and_aggregate_projection_builders_preserve_source_and_output_name():
    plain = metadata.build_column_projection_metadata(
        projection("s.ended_at"), "종료 시각", SESSION, "s",
    )
    assert (plain.output_name, plain.expression, plain.source_column, plain.aggregation) == (
        "종료 시각", "s.ended_at", "ended_at", None,
    )
    assert plain.null_semantics == metadata.get_sql_column_metadata(SESSION, "ended_at").null_semantics

    aggregate = metadata.build_sql_projection_metadata(
        projection("COUNT(*) AS ignored_alias"), "executor_name", SESSION, "s",
    )
    assert (aggregate.output_name, aggregate.expression, aggregate.source_column) == (
        "executor_name", "COUNT(*)", None,
    )
    assert (aggregate.aggregation, aggregate.distinct, aggregate.unit) == ("count", False, "count")


@pytest.mark.parametrize(
    ("query", "columns", "expected"),
    [
        (f"SELECT user_id AS \"사용자\", duration_seconds FROM {SESSION}",
         ["사용자", "duration_seconds"], [("사용자", "user_id", None), ("duration_seconds", "duration_seconds", None)]),
        (f"SELECT s.user_id, COUNT(*) AS total, AVG(s.duration_seconds) FROM {SESSION} s GROUP BY s.user_id",
         ["user_id", "total", "avg"], [("user_id", "user_id", None), ("total", None, "count"),
                                      ("avg", "duration_seconds", "avg")]),
        (f"SELECT user_id + 1 AS shifted, ended_at, COALESCE(duration_seconds, 0), user_id FROM {SESSION}",
         ["shifted", "ended_at", "coalesce", "user_id"], [("ended_at", "ended_at", None), ("user_id", "user_id", None)]),
        (f"SELECT (SELECT MAX(user_id) FROM {COHORT}), user_id FROM {SESSION}",
         ["max", "user_id"], [("user_id", "user_id", None)]),
        (f"SELECT user_id FROM {SESSION} WHERE EXISTS (SELECT 1 FROM {COHORT})",
         ["user_id"], [("user_id", "user_id", None)]),
        (f"SELECT user_id, COUNT(1) AS ignored FROM {SESSION} GROUP BY user_id",
         ["user_id", "ignored"], [("user_id", "user_id", None)]),
        (f"SELECT missing, bogus.user_id, ended_at FROM {SESSION}",
         ["missing", "user_id", "ended_at"], [("ended_at", "ended_at", None)]),
        (f"SELECT user_id FROM {SESSION}", [], []),
        (f"SELECT user_id FROM {SESSION}", ["user_id", "extra"], []),
        (f"SELECT * FROM {SESSION}", ["one"], []),
        (f"SELECT s.*, 1 AS marker FROM {SESSION} AS s", ["one", "marker"], []),
        (f"SELECT user_id FROM {SESSION} AS s(user_id, session_id)", ["user_id"], []),
        (f"SELECT COUNT(user_id) FROM {SESSION} AS s(user_id, session_id)", ["count"], []),
        (f"SELECT user_id FROM {SESSION} WHERE )", ["user_id"], []),
    ],
)
def test_extract_projection_metadata_uses_output_positions_and_skips_unsupported_expressions(
    query, columns, expected,
):
    result = metadata.extract_sql_projection_metadata(query, columns)
    assert [(item.output_name, item.source_column, item.aggregation) for item in result] == expected
    assert all(item.source_view == SESSION for item in result)


@pytest.mark.parametrize("wildcard", ["*", "s.*"])
def test_real_wildcard_projection_width_prevents_positional_mapping(wildcard, view_definitions):
    columns = [expr.alias_or_name for expr in view_definitions[SESSION].expressions]
    query = f"SELECT {wildcard}, 1 AS marker FROM {SESSION} s"
    assert metadata.extract_sql_projection_metadata(query, [*columns, "marker"]) == []


@pytest.mark.parametrize(
    ("query", "source_column"),
    [
        ("SELECT OPS.V_SESSION_DETAILS.USER_ID FROM OPS.V_SESSION_DETAILS", "user_id"),
        (f'SELECT "S".user_id FROM {SESSION} AS "S"', "user_id"),
        (f'SELECT S.user_id FROM {SESSION} AS "S"', None),
        (f"SELECT ops.v_session_details.user_id FROM {SESSION} AS v_session_details", None),
        (f"SELECT v_session_details.user_id FROM {SESSION} AS v_session_details", "user_id"),
        (f'SELECT "Ä".user_id FROM {SESSION} AS Ä', "user_id"),
        (f'SELECT "ä".user_id FROM {SESSION} AS Ä', None),
        (f'SELECT "{"é" * 31}".user_id FROM {SESSION} AS "{"é" * 32}"', "user_id"),
    ],
)
def test_projection_metadata_respects_postgresql_scope_and_identifier_spelling(query, source_column):
    result = metadata.extract_sql_projection_metadata(query, ["user_id"])
    assert [item.source_column for item in result] == ([source_column] if source_column else [])


@pytest.mark.parametrize(("function", "canonical_name"), [("MIN", "LEAST"), ("MAX", "GREATEST")])
def test_executor_canonicalization_does_not_turn_scalar_extrema_into_metadata_aggregates(
    function, canonical_name,
):
    query = f"SELECT {function}(session_id, user_id) AS value FROM {SESSION}"
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    execute = connection.execution_options.return_value.exec_driver_sql
    execute.return_value.keys.return_value = ["value"]
    execute.return_value.mappings.return_value.fetchmany.return_value = [{"value": 42}]

    result = execute_read_query(engine, query)
    executed_query = f"SELECT {canonical_name}(session_id, user_id) AS value FROM {SESSION}"
    execute.assert_called_once_with(executed_query)

    prepared = prepare_sql_evidence({
        "route": "sql", "sql_generation_status": "success", "sql_execution_status": "success",
        "sql_query": query, "sql_result": result,
    })
    assert prepared.status == "success"
    assert prepared.query == result.executed_sql == executed_query
    assert prepared.query != query
    assert prepared.payload["columns"] == ["value"]
    assert metadata.extract_sql_projection_metadata(prepared.query, prepared.payload["columns"]) == []
    assert metadata.extract_sql_projection_metadata(executed_query, result.columns) == []


def test_formatter_returns_empty_string_for_no_metadata():
    assert metadata.format_sql_projection_metadata([]) == ""


def test_formatter_serializes_json_and_preserves_input():
    items = metadata.extract_sql_projection_metadata(
        f'SELECT COUNT(*) AS "전체", COUNT(DISTINCT ended_at) AS "서로 다른 종료" FROM {SESSION}',
        ["전체", "서로 다른 종료"],
    )
    before = deepcopy(items)
    rendered = metadata.format_sql_projection_metadata(items)
    header, payload = rendered.split("\n", 1)
    decoded = json.loads(payload)

    assert header == "[SQL Semantic Metadata]"
    assert "서로 다른 종료" in payload
    assert "조회 조건을 만족하는 행" in payload
    assert decoded == [asdict(item) for item in before]
    assert decoded[0]["distinct"] is False
    assert decoded[1]["distinct"] is True
    assert decoded[0]["source_column"] is None
    assert decoded[0]["null_semantics"] is None
    assert items == before
