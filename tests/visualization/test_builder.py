from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from src.agent.answer_context import prepare_answer_context
from src.agent.evidence_processor import process_answer_evidence
from src.sql_tool.sql_executor import SQLExecutionResult
from src.sql_tool.sql_validator import SQLValidationError, validate_sql
from src.visualization.builder import OmissionReason, build_visualization
from src.visualization.models import MAX_METRICS, MAX_ROWS, MAX_SAFE_INTEGER


STAGE = "ops.v_stage_attempt_details"
SESSION = "ops.v_session_details"
CRASH = "ops.v_crash_event_details"
COMMERCE = "ops.v_commerce_events"
PAYMENT = "event_type = 'payment' AND status = 'succeeded'"


def evidence_for(
    sql, rows, *, columns=None, truncated=False, included=None, route="sql", validated=True,
):
    columns = list(rows[0]) if columns is None else columns
    state = {
        "route": route,
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": SQLExecutionResult(columns, rows, truncated, validate_sql(sql) if validated else sql),
        "rag_documents": [],
    }
    return process_answer_evidence(prepare_answer_context(state, included, None))


@pytest.mark.parametrize("value", [0, 14, MAX_SAFE_INTEGER])
def test_count_kpi_including_valid_zero(value):
    chart = build_visualization(evidence_for(f"SELECT COUNT(*) AS result FROM {STAGE}", [{"result": value}]))
    assert chart.type == "kpi"
    assert chart.scope.row_count == 1
    assert chart.source_views == (STAGE,)
    item, = chart.data
    assert item.value == value
    assert item.metric.model_dump() == {
        "label": "도전 수", "source_column": None, "aggregation": "count", "distinct": False, "unit": "count"
    }


@pytest.mark.parametrize(
    ("function", "column", "view", "value", "unit", "label"),
    [
        ("SUM", "stamina_spent", STAGE, 220, "stamina", "소비 스태미나 합계"),
        ("AVG", "duration_seconds", SESSION, Decimal("1892.8833333333333333"), "seconds",
         "종료된 세션의 지속 시간 평균"),
        ("MIN", "reconnect_seconds", CRASH, Decimal("0.125"), "seconds", "재접속까지 걸린 시간 최솟값"),
        ("MAX", "duration_seconds", SESSION, 3600.25, "seconds", "종료된 세션의 지속 시간 최댓값"),
    ],
)
def test_kpi_uses_aggregate_meaning_and_keeps_original_units(function, column, view, value, unit, label):
    chart = build_visualization(evidence_for(f"SELECT {function}({column}) FROM {view}", [{function.lower(): value}]))
    item, = chart.data
    assert item.value == (str(value) if isinstance(value, Decimal) else value)
    assert item.metric.source_column == column
    assert item.metric.aggregation == function.lower()
    assert item.metric.unit == unit
    assert item.metric.label == label


def test_multiple_kpis_follow_projection_order_and_keep_distinct_scope():
    chart = build_visualization(evidence_for(
        f"SELECT COUNT(DISTINCT user_id) AS n, MAX(duration_seconds) AS t FROM {SESSION}",
        [{"n": 3, "t": Decimal("864.00")}],
    ))
    assert [item.value for item in chart.data] == [3, "864.00"]
    assert [item.metric.distinct for item in chart.data] == [True, False]


def test_top_n_commerce_bar_preserves_sql_order_values_and_limits():
    rows = [{"category_alias": "DIAMOND_MEDIUM", "amount_alias": 23800},
            {"category_alias": "ADENA_GACHA_PACK", "amount_alias": 66000}]
    evidence = evidence_for(
        f"SELECT product_code AS category_alias, SUM(amount_krw) AS amount_alias FROM {COMMERCE} "
        f"WHERE {PAYMENT} GROUP BY product_code ORDER BY amount_alias, product_code LIMIT 2", rows, route="both",
    )
    before = deepcopy(evidence)
    first = build_visualization(evidence)
    assert first.type == "bar"
    assert first.scope.model_dump() == {"row_count": 2, "has_filters": True, "sql_limit": 2}
    assert first.dimension.source_column == "product_code"
    assert first.metric.label == "성공 결제 금액 합계"
    assert first.metric.unit == "KRW"
    assert first.source_views == (COMMERCE,)
    assert [(p.category, p.value) for p in first.data] == [(r["category_alias"], r["amount_alias"]) for r in rows]
    assert first.model_dump_json() == build_visualization(evidence).model_dump_json()
    assert evidence == before


@pytest.mark.parametrize(
    ("query", "rows", "expected_aggregation"),
    [
        (f"SELECT platform, COUNT(*) AS n FROM {CRASH} GROUP BY platform",
         [{"platform": "ios", "n": 9}, {"platform": "android", "n": 0}], "count"),
        (f"SELECT stage_code, COUNT(*) AS n FROM {STAGE} GROUP BY stage_code ORDER BY COUNT(*) DESC",
         [{"stage_code": "1-7", "n": 5}, {"stage_code": "1-1", "n": 0}], "count"),
        (f"SELECT platform, AVG(duration_seconds) AS n FROM {SESSION} GROUP BY platform",
         [{"platform": "ios", "n": Decimal("1.25")}, {"platform": "android", "n": Decimal("2.50")}], "avg"),
        (f"SELECT platform, COUNT(DISTINCT user_id) AS n FROM {SESSION} GROUP BY platform",
         [{"platform": "ios", "n": 9}], "count"),
        (f"SELECT product_code, SUM(amount_krw) AS n FROM {COMMERCE} "
         "WHERE 'refund' = event_type AND (status = 'completed') GROUP BY product_code",
         [{"product_code": "DIAMOND_MEDIUM", "n": 3500}], "sum"),
    ],
)
def test_bar_does_not_imply_a_whole_even_for_positive_additive_values(query, rows, expected_aggregation):
    chart = build_visualization(evidence_for(query, rows))
    assert chart.type == "bar"
    assert chart.metric.aggregation == expected_aggregation
    assert [point.value for point in chart.data] == [row["n"] for row in rows]


@pytest.mark.parametrize(
    "where",
    [
        "",
        "WHERE event_type = 'payment'",
        "WHERE status = 'succeeded'",
        "WHERE event_type = 'payment' OR status = 'succeeded'",
        "WHERE (event_type = 'payment' AND status = 'succeeded') OR event_type = 'refund'",
        "WHERE event_type = 'payment' AND status = 'succeeded' AND status = 'failed'",
    ],
)
def test_commerce_scope_must_prove_an_unmixed_amount(where):
    query = f"SELECT product_code, SUM(amount_krw) AS n FROM {COMMERCE} {where} GROUP BY product_code"
    assert build_visualization(evidence_for(query, [{"product_code": "DIAMOND_MEDIUM", "n": 100}])) is (
        OmissionReason.UNSUPPORTED_METRIC
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_daily_line_preserves_kst_dates_sorts_and_marks_missing_days(reverse):
    rows = [{"day": date(2026, 9, 30), "n": 2}, {"day": date(2026, 10, 1), "n": 5},
            {"day": date(2026, 10, 3), "n": 7}]
    chart = build_visualization(evidence_for(
        f"SELECT started_day_kst AS day, COUNT(*) AS n FROM {SESSION} GROUP BY started_day_kst "
        f"ORDER BY day {'DESC' if reverse else 'ASC'}", rows[::-1] if reverse else rows,
    ))
    assert chart.type == "line"
    assert chart.dimension.timezone == "Asia/Seoul"
    assert [point.day for point in chart.data] == [row["day"].isoformat() for row in rows]
    assert [point.value for point in chart.data] == [2, 5, 7]
    assert [point.segment_start for point in chart.data] == [True, False, True]


def test_hourly_time_bucket_cannot_be_reached_through_current_validator():
    bucket = "DATE_TRUNC('hour', started_at AT TIME ZONE 'Asia/Seoul')"
    query = f"SELECT {bucket} AS hour, COUNT(*) AS n FROM {SESSION} GROUP BY {bucket}"
    with pytest.raises(SQLValidationError):
        validate_sql(query)
    raw = f"SELECT started_at, COUNT(*) AS n FROM {SESSION} GROUP BY started_at"
    ev = evidence_for(raw, [{"started_at": datetime(2026, 9, 30, 11, tzinfo=timezone.utc), "n": 1}])
    assert build_visualization(ev) is OmissionReason.UNSUPPORTED_GROUP


@pytest.mark.parametrize("invalid", [
    "2026-09-30", "2026-02-30", "2026-9-3", datetime(2026, 9, 30, tzinfo=timezone.utc), None,
])
def test_dates_must_be_actual_postgresql_dates(invalid):
    sql = f"SELECT started_day_kst, COUNT(*) AS n FROM {SESSION} GROUP BY started_day_kst"
    assert build_visualization(evidence_for(sql, [{"started_day_kst": invalid, "n": 4}])) is (
        OmissionReason.INVALID_DIMENSION
    )


@pytest.mark.parametrize(
    ("column", "value", "view"),
    [("platform", "ios", CRASH), ("started_day_kst", date(2026, 9, 30), SESSION)],
)
def test_duplicate_dimensions_are_omitted_even_with_equal_values(column, value, view):
    sql = f"SELECT {column}, COUNT(*) AS n FROM {view} GROUP BY {column}"
    assert build_visualization(evidence_for(sql, [{column: value, "n": 1}] * 2)) is (
        OmissionReason.DUPLICATE_DIMENSION
    )


def test_mixed_metrics_use_table_with_lossless_sql_values():
    chart = build_visualization(evidence_for(
        f"SELECT COUNT(*) AS n, started_day_kst, AVG(duration_seconds) AS t "
        f"FROM {SESSION} GROUP BY started_day_kst ORDER BY started_day_kst DESC",
        [{"n": 2, "started_day_kst": date(2026, 10, 1), "t": Decimal("1892.8833333333333333")},
         {"n": 1, "started_day_kst": date(2026, 9, 30), "t": Decimal("0.125")}],
    ))
    assert chart.type == "table"
    assert [metric.unit for metric in chart.metrics] == ["count", "seconds"]
    assert [(r.key, r.values) for r in chart.data] == [
        ("2026-09-30", (1, "0.125")), ("2026-10-01", (2, "1892.8833333333333333")),
    ]


@pytest.mark.parametrize(
    ("group", "key", "value"),
    [("platform", "ios", Decimal("0.1")), ("started_day_kst", date(2026, 9, 30), Decimal("0.125"))],
)
def test_table_for_decimal_without_exact_coordinate_or_one_time_point(group, key, value):
    chart = build_visualization(evidence_for(
        f"SELECT {group}, AVG(duration_seconds) AS n FROM {SESSION} GROUP BY {group}",
        [{group: key, "n": value}],
    ))
    assert chart.type == "table"
    assert chart.data[0].values == (str(value),)


@pytest.mark.parametrize(
    "value",
    [None, True, False, "4.2", float("nan"), float("inf"), -float("inf"), Decimal("NaN"),
     Decimal("Infinity"), Decimal("sNaN"), MAX_SAFE_INTEGER + 1, -MAX_SAFE_INTEGER - 1,
     Decimal("9007199254740991.1"), float(MAX_SAFE_INTEGER + 1), Decimal("1E-1000"),
     Decimal("0." + "1" * 80)],
)
def test_invalid_metric_values_are_omitted(value):
    query = f"SELECT AVG(duration_seconds) AS n FROM {SESSION}"
    ev = evidence_for(query, [{"n": Decimal("1")}])
    # Include malformed evidence without passing it through the context JSON formatter.
    ev.prepared.sql_evidence.payload["rows"][0]["n"] = value
    assert build_visualization(ev) is OmissionReason.INVALID_VALUE


@pytest.mark.parametrize("value", [-1, Decimal("1"), 1.0])
def test_count_must_be_a_nonnegative_integer(value):
    assert build_visualization(evidence_for(
        f"SELECT COUNT(*) AS n FROM {SESSION}", [{"n": value}],
    )) is OmissionReason.INVALID_VALUE


@pytest.mark.parametrize(
    ("projection", "suffix", "view", "row", "reason"),
    [
        ("user_id, duration_seconds", "", SESSION, {"user_id": 19, "duration_seconds": 8},
         OmissionReason.UNSUPPORTED_QUERY),
        ("platform, version_name, COUNT(*) AS n", "GROUP BY platform, version_name", SESSION,
         {"platform": "ios", "version_name": "1.0.0", "n": 2}, OmissionReason.UNSUPPORTED_GROUP),
        ("user_id, COUNT(*) AS n", "GROUP BY user_id", SESSION, {"user_id": 10, "n": 2},
         OmissionReason.UNSUPPORTED_GROUP),
        ("version_name, COUNT(*) AS n", "GROUP BY version_name", SESSION, {"version_name": "2026-09-30", "n": 2},
         OmissionReason.UNSUPPORTED_GROUP),
        ("platform, COUNT(*) AS n", "GROUP BY platform", SESSION, {"platform": "<unsafe>", "n": 2},
         OmissionReason.INVALID_DIMENSION),
        ("COUNT(*) AS public_count", "WHERE user_id = 42", SESSION, {"public_count": 1},
         OmissionReason.UNSUPPORTED_QUERY),
        ("COUNT(*) AS n", "WHERE EXISTS (SELECT user_id FROM ops.v_session_details)", SESSION,
         {"n": 2}, OmissionReason.UNSUPPORTED_QUERY),
        ("platform, COUNT(*) AS n", "GROUP BY platform ORDER BY SUM(user_id) DESC LIMIT 2", SESSION,
         {"platform": "ios", "n": 2}, OmissionReason.UNSUPPORTED_QUERY),
        ("SUM(attempt_number) AS n", "", STAGE, {"n": 2}, OmissionReason.UNSUPPORTED_METRIC),
        ("SUM(power_ratio) AS n", "", STAGE, {"n": 2}, OmissionReason.UNSUPPORTED_METRIC),
        ("SUM(stamina_spent) + 1 AS n", "", STAGE, {"n": 2}, OmissionReason.UNSUPPORTED_METRIC),
        ("COUNT(*) AS n, COUNT(*) AS m", "", STAGE, {"n": 1, "m": 1}, OmissionReason.UNSUPPORTED_METRIC),
    ],
)
def test_unsupported_query_shapes_omit_visualization(projection, suffix, view, row, reason):
    query = f"SELECT {projection} FROM {view} {suffix}"
    assert build_visualization(evidence_for(query, [row], validated=False)) is reason


@pytest.mark.parametrize(
    ("route", "generation", "execution", "reason"),
    [
        ("rag", None, None, OmissionReason.NOT_REQUESTED),
        ("both", "rejected", None, OmissionReason.REJECTED),
        ("sql", "failed", None, OmissionReason.FAILED),
        ("both", "success", "validation_failed", OmissionReason.VALIDATION_FAILED),
        ("sql", "success", "execution_failed", OmissionReason.EXECUTION_FAILED),
    ],
)
def test_sql_evidence_statuses(route, generation, execution, reason):
    ev = process_answer_evidence(prepare_answer_context({
        "route": route, "rag_documents": [], "sql_generation_status": generation, "sql_execution_status": execution,
    }))
    assert build_visualization(ev) is reason


def test_missing_evidence():
    assert build_visualization(None) is OmissionReason.NO_EVIDENCE


def test_unsent_context_status():
    ev = evidence_for(f"SELECT COUNT(*) AS n FROM {SESSION}", [{"n": 1}])
    ev.prepared.sql_evidence.status = "context_limit_exceeded"
    assert build_visualization(ev) is OmissionReason.CONTEXT_LIMIT_EXCEEDED


def test_successful_zero_row_query_is_distinct_from_zero_count():
    sql = f"SELECT stage_code, COUNT(*) AS n FROM {STAGE} GROUP BY stage_code"
    assert build_visualization(evidence_for(sql, [], columns=["stage_code", "n"])) is OmissionReason.NO_ROWS


@pytest.mark.parametrize(
    ("truncated", "included", "reason"),
    [(True, 2, OmissionReason.EXECUTOR_TRUNCATED), (False, 1, OmissionReason.CONTEXT_TRUNCATED),
     (True, 1, OmissionReason.BOTH_TRUNCATED)],
)
def test_truncation_does_not_look_like_sql_limit(truncated, included, reason):
    sql = f"SELECT stage_code, COUNT(*) AS n FROM {STAGE} GROUP BY stage_code LIMIT 2"
    rows = [{"stage_code": "1-1", "n": 1}, {"stage_code": "1-2", "n": 9}]
    assert build_visualization(evidence_for(sql, rows, truncated=truncated, included=included)) is reason


@pytest.mark.parametrize("n", [MAX_ROWS, MAX_ROWS + 1])
def test_safe_chart_row_cap(n):
    sql = f"SELECT stage_code, COUNT(*) AS n FROM {STAGE} GROUP BY stage_code"
    rows = [{"stage_code": f"1-{index}", "n": 1} for index in range(1, n + 1)]
    result = build_visualization(evidence_for(sql, rows, included=n))
    if n == MAX_ROWS:
        assert len(result.data) == MAX_ROWS
    else:
        assert result is OmissionReason.SIZE_LIMIT


def test_metric_cap():
    sql = f"SELECT {', '.join(f'COUNT(*) AS n{i}' for i in range(MAX_METRICS + 1))} FROM {STAGE}"
    assert build_visualization(evidence_for(sql, [{f"n{i}": i for i in range(MAX_METRICS + 1)}])) is (
        OmissionReason.SIZE_LIMIT
    )


@pytest.mark.parametrize("field", ["included_row_count", "original_row_count", "columns", "rows", "truncated"])
def test_malformed_payload_is_omitted(field):
    ev = evidence_for(f"SELECT COUNT(*) AS n FROM {STAGE}", [{"n": 1}])
    del ev.prepared.sql_evidence.payload[field]
    assert build_visualization(ev) is OmissionReason.INVALID_EVIDENCE


def test_mismatched_metadata_cannot_override_executed_sql():
    ev = evidence_for(f"SELECT SUM(stamina_spent) AS n FROM {STAGE}", [{"n": 3}])
    ev.sql_metadata[0].unit = "KRW"
    assert build_visualization(ev) is OmissionReason.INVALID_EVIDENCE
