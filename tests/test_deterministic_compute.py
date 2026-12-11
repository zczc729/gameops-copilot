"""Verify unit conversion independently of the Evidence Processing runtime.

The optional Reader tests use a disposable PostgreSQL 16 database with the
project schema and seeds. Sessions 1–6 have durations 3780, 7200, 0.6, 1,
NULL and 1234567890123.123456 seconds. Stage attempts 1–501 have 100 as
recommended power and 75, 150, then 80 as actual power.
"""

from copy import deepcopy
from dataclasses import replace
from decimal import (
    Context,
    Decimal,
    DefaultContext,
    Inexact,
    Overflow,
    Rounded,
    ROUND_DOWN,
    ROUND_UP,
    localcontext,
)
from fractions import Fraction
import json
import os
import sys

import pytest
from sqlalchemy import event

from src.agent import deterministic_compute as compute
from src.agent.answer_context import MAX_SQL_EVIDENCE_CHARS, prepare_sql_evidence
from src.agent.evidence_processor import analyze_sql_completeness
from src.agent.semantic_metadata import extract_sql_projection_metadata
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import (
    MAX_ROWS,
    SQLExecutionResult,
    execute_read_query,
    limit_result_bytes,
    measure_result_bytes,
)


SESSION = "ops.v_session_details"
CRASH = "ops.v_crash_event_details"
STAGE = "ops.v_stage_attempt_details"
MINUTES = "seconds_to_minutes"
HOURS = "seconds_to_hours"
PERCENT = "ratio_to_percentage"


def prepare_evidence(result, query):
    return prepare_sql_evidence({
        "route": "sql",
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_query": query,
        "sql_result": result,
    })


@pytest.fixture
def session_metadata():
    return extract_sql_projection_metadata(
        f'SELECT duration_seconds AS "체류 시간" FROM {SESSION}', ["체류 시간"],
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3780, "3780"),
        (-3780, "-3780"),
        (0, "0"),
        (2**63 - 1, "9223372036854775807"),
        (10**100, str(10**100)),
        (0.1, "0.1"),
        (-0.125, "-0.125"),
        (-0.0, "-0.0"),
        (0.1 + 0.2, "0.30000000000000004"),
        (1.7976931348623157e308, "1.7976931348623157E+308"),
        (5e-324, "5E-324"),
        (Decimal("1.250000"), "1.250000"),
        (Decimal("-0.000"), "-0.000"),
        (Decimal("1.234567890123456789012345678901234567890"), "1.234567890123456789012345678901234567890"),
        (Decimal("1.25E+131071"), "1.25E+131071"),
        (Decimal("1E-16383"), "1E-16383"),
    ],
)
def test_normalize_preserves_decimal_value_and_scale(value, expected):
    with localcontext(Context(prec=2)):
        actual = compute.normalize_numeric_value(value)

    assert isinstance(actual, Decimal)
    assert actual.as_tuple() == Decimal(expected).as_tuple()


@pytest.mark.parametrize(
    "value",
    [
        True, False, "3780", "0.75", None, b"60", [], {"value": 60},
        complex(60, 0), Fraction(3, 4),
        float("nan"), float("inf"), float("-inf"),
        Decimal("NaN"), Decimal("sNaN"), Decimal("Infinity"), Decimal("-Infinity"),
    ],
    ids=[
        "true", "false", "integer-string", "decimal-string", "null", "bytes",
        "list", "dict", "complex", "fraction", "float-nan", "float-infinity",
        "negative-float-infinity", "decimal-nan", "signaling-nan",
        "decimal-infinity", "negative-decimal-infinity",
    ],
)
def test_normalize_excludes_unsupported_or_nonfinite_values(value):
    assert compute.normalize_numeric_value(value) is None


def test_normalize_large_integer_with_python_integer_string_limit():
    old_limit = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        value = 10**5000
        assert compute.normalize_numeric_value(value) == Decimal(value)
    finally:
        sys.set_int_max_str_digits(old_limit)


@pytest.mark.parametrize(
    ("value", "operation", "expected"),
    [
        ("3780", MINUTES, "63"),
        ("3780", HOURS, "1.05"),
        ("7200", HOURS, "2"),
        ("0.75", PERCENT, "75"),
        ("1.5", PERCENT, "150"),
        ("0", MINUTES, "0"),
        ("0", HOURS, "0"),
        ("0", PERCENT, "0"),
        ("-0.000", MINUTES, "0"),
        ("0.6", MINUTES, "0.01"),
        ("0.0036", HOURS, "0.000001"),
        ("1", MINUTES, "0.01666666666666666666666666667"),
        ("10", HOURS, "0.002777777777777777777777777778"),
        ("6E+131071", MINUTES, "1E+131070"),
        ("6E-16382", MINUTES, "1E-16383"),
    ],
)
def test_convert_supported_values_under_default_decimal_context(value, operation, expected):
    with localcontext(Context()):
        actual = compute.convert_numeric_unit(Decimal(value), operation)

    assert isinstance(actual, Decimal)
    assert actual == Decimal(expected)


@pytest.mark.parametrize("value", ["-1", "-0.000001", "NaN", "sNaN", "Infinity", "-Infinity"])
@pytest.mark.parametrize("operation", [MINUTES, HOURS, PERCENT])
def test_convert_excludes_negative_and_nonfinite_values(value, operation):
    assert compute.convert_numeric_unit(Decimal(value), operation) is None


@pytest.mark.parametrize("operation", ["", "percentage_to_ratio", "SEConds_to_hours"])
def test_convert_excludes_unsupported_operation(operation):
    assert compute.convert_numeric_unit(Decimal("3780"), operation) is None


@pytest.mark.parametrize(
    ("value", "operation", "precision", "rounding"),
    [
        ("3780", HOURS, 2, ROUND_UP),
        ("0.1234", PERCENT, 2, ROUND_DOWN),
        ("1", MINUTES, 6, ROUND_DOWN),
        ("1", MINUTES, 28, ROUND_DOWN),
    ],
    ids=["exact-hours", "exact-ratio", "repeating-precision", "repeating-rounding"],
)
def test_conversion_is_independent_of_caller_precision_and_rounding(
    value, operation, precision, rounding,
):
    with localcontext(Context()):
        expected = compute.convert_numeric_unit(Decimal(value), operation)
    with localcontext(Context(prec=precision, rounding=rounding)):
        actual = compute.convert_numeric_unit(Decimal(value), operation)

    assert actual is not None
    assert actual.as_tuple() == expected.as_tuple()


def test_conversion_does_not_set_caller_decimal_flags():
    with localcontext(Context()) as caller:
        before = caller.flags.copy()
        compute.convert_numeric_unit(Decimal("1"), MINUTES)
        assert caller.flags == before


def test_ordinary_ratio_is_independent_of_caller_exponent_limits():
    with localcontext(Context(Emax=1)):
        actual = compute.convert_numeric_unit(Decimal("1.5"), PERCENT)

    assert actual == Decimal("150")


@pytest.mark.parametrize(
    ("value", "operation", "scale"),
    [
        ("600000000000000000000000000000000000006", MINUTES, Fraction(1, 60)),
        ("1.000000000000000000000000000001", PERCENT, Fraction(100)),
    ],
    ids=["seconds", "ratio"],
)
def test_conversion_preserves_exact_wide_numeric_values(value, operation, scale):
    number = Decimal(value)
    with localcontext(Context()):
        actual = compute.convert_numeric_unit(number, operation)

    assert actual is not None
    assert Fraction(actual) == Fraction(number) * scale


@pytest.mark.parametrize("trap_overflow", [True, False], ids=["trapped", "untrapped"])
def test_extreme_overflow_is_contained(trap_overflow):
    with localcontext(Context()) as caller:
        caller.traps[Overflow] = trap_overflow
        actual = compute.convert_numeric_unit(Decimal("1E+999999"), PERCENT)

    assert actual is None or actual == Decimal("1E+1000001")


def test_extreme_underflow_does_not_emit_zero_for_a_positive_value():
    with localcontext(Context()):
        actual = compute.convert_numeric_unit(Decimal("6E-1000026"), MINUTES)

    assert actual is None or actual == Decimal("1E-1000027")


def test_extraction_with_inexact_trap_handles_ordinary_rows(session_metadata):
    rows = [{"체류 시간": Decimal("1")}, {"체류 시간": Decimal("3780")}]
    query = f'SELECT duration_seconds AS "체류 시간" FROM {SESSION}'
    payload = prepare_evidence(
        SQLExecutionResult(["체류 시간"], rows, False, executed_sql=query), query,
    ).payload
    with localcontext(Context()):
        expected = compute.extract_computation_results(payload, session_metadata)
    with localcontext(Context()) as caller:
        caller.traps[Inexact] = True
        actual = compute.extract_computation_results(payload, session_metadata)

    assert actual == expected
    assert len(actual) == 4


def test_conversion_ignores_modified_default_context_and_preserves_caller(monkeypatch):
    with localcontext(Context(
        prec=2, rounding=ROUND_UP, Emin=-1, Emax=1, clamp=1,
        flags=[Rounded], traps=[Inexact, Overflow],
    )) as caller:
        before = repr(caller)
        monkeypatch.setattr(DefaultContext, "prec", 2)
        monkeypatch.setattr(DefaultContext, "rounding", ROUND_DOWN)
        monkeypatch.setattr(DefaultContext, "Emin", -1)
        monkeypatch.setattr(DefaultContext, "Emax", 1)
        monkeypatch.setattr(DefaultContext, "clamp", 1)
        monkeypatch.setitem(DefaultContext.traps, Inexact, True)
        monkeypatch.setitem(DefaultContext.flags, Overflow, True)
        default_before = repr(DefaultContext)

        assert compute.normalize_numeric_value(0.1).as_tuple() == Decimal("0.1").as_tuple()
        assert compute.convert_numeric_unit(Decimal("3780"), HOURS) == Decimal("1.05")
        assert compute.convert_numeric_unit(Decimal("1.5"), PERCENT) == Decimal("150")
        assert compute.convert_numeric_unit(Decimal("1"), MINUTES) == Decimal(
            "0.01666666666666666666666666667",
        )
        assert repr(caller) == before
        assert repr(DefaultContext) == default_before


def test_wide_repeating_result_is_rounded_once_at_input_based_precision():
    value = Decimal("1000000000000000000000000000000000001")
    expected = Decimal("16666666666666666666666666666666666.6833")
    quantum = Fraction(1, 10_000)
    exact = Fraction(value) / 60
    assert abs(Fraction(expected) - exact) < quantum / 2

    for rounding in (ROUND_UP, ROUND_DOWN):
        with localcontext(Context(prec=2, rounding=rounding)):
            actual = compute.convert_numeric_unit(value, MINUTES)
        assert actual.as_tuple() == expected.as_tuple()


def test_wide_terminating_hours_keep_all_digits():
    value = Decimal("900000000000000000000000000000000000009.0000")
    actual = compute.convert_numeric_unit(value, HOURS)
    assert actual is not None
    assert Fraction(actual) == Fraction(value) / 3600


@pytest.mark.parametrize(
    ("value", "operation", "expected"),
    [
        ("9E+131071", PERCENT, "9.00E+131073"),
        ("6E-16383", MINUTES, "1E-16384"),
        ("1E-16383", HOURS, "2.777777777777777777777777778E-16387"),
        ("-0.000", PERCENT, "-0.000"),
    ],
    ids=["max-magnitude", "min-scale-exact", "min-scale-repeating", "negative-zero"],
)
def test_conversion_accepts_supported_input_boundaries(value, operation, expected):
    actual = compute.convert_numeric_unit(Decimal(value), operation)
    assert actual is not None
    assert actual.as_tuple() == Decimal(expected).as_tuple()


@pytest.mark.parametrize(
    "value",
    ["1E+131072", "1E-16384", "0E-16384", "0E+131072", "1." + "0" * 16_384],
    ids=["too-large", "too-small", "zero-exponent-low", "zero-exponent-high", "scale-too-large"],
)
def test_conversion_omits_inputs_outside_supported_numeric_range(value):
    assert compute.convert_numeric_unit(Decimal(value), MINUTES) is None


def test_conversion_omits_oversized_coefficient_with_ordinary_magnitude():
    value = Decimal("1." + "0" * 147_455 + "1")
    assert compute.convert_numeric_unit(value, PERCENT) is None


def test_normalization_omits_integer_above_supported_bit_length():
    assert compute.normalize_numeric_value(10**131_073) is None


def test_failed_cell_keeps_other_selected_values_and_original_evidence():
    query = f"SELECT duration_seconds AS elapsed, duration_seconds AS other FROM {SESSION}"
    columns = ["elapsed", "other"]
    rows = [
        {"elapsed": Decimal("1E+999999"), "other": Decimal("3780")},
        {"elapsed": Decimal("7200"), "other": None},
    ]
    evidence = prepare_evidence(SQLExecutionResult(columns, rows, False, executed_sql=query), query)
    assert evidence.status == "success"
    metadata = extract_sql_projection_metadata(query, columns)
    before = deepcopy((evidence, metadata))

    actual = compute.extract_computation_results(evidence.payload, metadata)

    assert [(item.row_index, item.column_name, item.operation, item.computed_value) for item in actual] == [
        (0, "other", MINUTES, Decimal("63")),
        (0, "other", HOURS, Decimal("1.05")),
        (1, "elapsed", MINUTES, Decimal("120")),
        (1, "elapsed", HOURS, Decimal("2")),
    ]
    assert (evidence, metadata) == before


def test_extraction_selects_aliases_and_preserves_row_positions_and_inputs():
    query = (
        f'SELECT duration_seconds AS "체류 시간", duration_seconds AS elapsed, session_id '
        f"FROM {SESSION}"
    )
    columns = ["체류 시간", "elapsed", "session_id"]
    rows = [
        {"체류 시간": Decimal("3780.000000"), "elapsed": Decimal("3780.000000"), "session_id": 1},
        {"체류 시간": None, "elapsed": None, "session_id": 2},
        {"체류 시간": Decimal("7200.000000"), "elapsed": Decimal("7200.000000"), "session_id": 3},
    ]
    evidence = prepare_evidence(SQLExecutionResult(columns, rows, False, executed_sql=query), query)
    assert evidence.status == "success"
    metadata = extract_sql_projection_metadata(query, columns)
    payload_before, metadata_before = deepcopy((evidence.payload, metadata))

    actual = compute.extract_computation_results(evidence.payload, metadata)

    assert [(item.output_name, item.source_view, item.source_column) for item in metadata] == [
        ("체류 시간", SESSION, "duration_seconds"),
        ("elapsed", SESSION, "duration_seconds"),
        ("session_id", SESSION, "session_id"),
    ]
    assert len(actual) == 8
    for row_index, expected_values in [
        (0, (Decimal("63"), Decimal("1.05"))), (2, (Decimal("120"), Decimal("2"))),
    ]:
        for alias in ("체류 시간", "elapsed"):
            source = evidence.payload["rows"][row_index][alias]
            matches = [item for item in actual if (item.row_index, item.column_name) == (row_index, alias)]
            assert matches == [
                compute.ComputationResult(
                    MINUTES, row_index, alias, source, "seconds", expected_values[0], "minutes",
                ),
                compute.ComputationResult(
                    HOURS, row_index, alias, source, "seconds", expected_values[1], "hours",
                ),
            ]
            assert all(item.original_value.as_tuple() == source.as_tuple() for item in matches)
    assert evidence.payload == payload_before
    assert metadata == metadata_before


def test_extraction_converts_precomputed_sql_seconds_without_reaggregation():
    query = (
        f"SELECT SUM(reconnect_seconds) AS total_s, AVG(reconnect_seconds) AS mean_s, "
        f"COUNT(reconnect_seconds) AS n FROM {CRASH} GROUP BY platform"
    )
    columns = ["total_s", "mean_s", "n"]
    rows = [{"total_s": Decimal("3780"), "mean_s": Decimal("60"), "n": 63}]
    metadata = extract_sql_projection_metadata(query, columns)
    evidence = prepare_evidence(SQLExecutionResult(columns, rows, False, executed_sql=query), query)

    assert [(item.aggregation, item.unit) for item in metadata] == [
        ("sum", "seconds"), ("avg", "seconds"), ("count", "count"),
    ]
    assert [(item.column_name, item.operation, item.computed_value)
            for item in compute.extract_computation_results(evidence.payload, metadata)] == [
        ("total_s", MINUTES, Decimal("63")),
        ("total_s", HOURS, Decimal("1.05")),
        ("mean_s", MINUTES, Decimal("1")),
        ("mean_s", HOURS, Decimal("0.01666666666666666666666666667")),
    ]


@pytest.mark.parametrize(
    ("projection", "expected_aggregation", "should_convert"),
    [
        ("power_ratio", None, True),
        ("AVG(power_ratio)", "avg", False),
        ("SUM(power_ratio)", "sum", False),
        ("MIN(power_ratio)", "min", False),
        ("MAX(power_ratio)", "max", False),
        ("COUNT(power_ratio)", "count", False),
    ],
)
def test_only_unaggregated_power_ratio_is_converted(projection, expected_aggregation, should_convert):
    columns = ["recommended_power_comparison"]
    query = f"SELECT {projection} AS {columns[0]} FROM {STAGE}"
    rows = [{columns[0]: 2 if expected_aggregation == "count" else Decimal("1.5000")}]
    metadata = extract_sql_projection_metadata(query, columns)
    evidence = prepare_evidence(SQLExecutionResult(columns, rows, False, executed_sql=query), query)

    assert len(metadata) == 1
    assert (metadata[0].source_view, metadata[0].source_column, metadata[0].aggregation) == (
        STAGE, "power_ratio", expected_aggregation,
    )
    actual = compute.extract_computation_results(evidence.payload, metadata)
    if should_convert:
        assert actual == [
            compute.ComputationResult(
                PERCENT, 0, columns[0], Decimal("1.5000"), "ratio", Decimal("150.0000"), "%",
            ),
        ]
    else:
        assert actual == []


@pytest.mark.parametrize(
    "overrides", [
        {"unit": None}, {"unit": "percent"}, {"source_view": SESSION},
        {"source_column": "win_rate"}, {"source_column": None}, {"aggregation": "avg"},
    ],
)
def test_ratio_conversion_requires_every_semantic_gate(overrides):
    query = f"SELECT power_ratio AS metric FROM {STAGE}"
    metadata, = extract_sql_projection_metadata(query, ["metric"])
    payload = prepare_evidence(
        SQLExecutionResult(["metric"], [{"metric": Decimal("0.75")}], False, executed_sql=query), query,
    ).payload

    assert compute.extract_computation_results(payload, [replace(metadata, **overrides)]) == []


@pytest.mark.parametrize("unit", [None, "count", "milliseconds", "minutes", "Seconds"])
def test_time_conversion_requires_the_seconds_unit(session_metadata, unit):
    payload = {"rows": [{"체류 시간": 3780}]}
    assert compute.extract_computation_results(payload, [replace(session_metadata[0], unit=unit)]) == []


@pytest.mark.parametrize(
    "value",
    [None, True, "3780", b"3780", [], Decimal("NaN"), float("inf"), Decimal("-1")],
    ids=["null", "bool", "string", "bytes", "list", "nan", "infinity", "negative"],
)
def test_extraction_skips_unusable_cells_and_continues(session_metadata, value):
    payload = {"rows": [{"체류 시간": value}, {"체류 시간": 0}]}
    actual = compute.extract_computation_results(payload, session_metadata)

    assert [(item.row_index, item.operation, item.computed_value) for item in actual] == [
        (1, MINUTES, Decimal("0")), (1, HOURS, Decimal("0")),
    ]


def test_none_from_a_conversion_does_not_discard_other_results(session_metadata, monkeypatch):
    convert = compute.convert_numeric_unit

    def convert_or_skip(value, operation):
        if value == 3780 and operation == MINUTES:
            return None
        return convert(value, operation)

    monkeypatch.setattr(compute, "convert_numeric_unit", convert_or_skip)
    rows = [{"체류 시간": 3780}, {"체류 시간": 7200}]
    actual = compute.extract_computation_results({"rows": rows}, session_metadata)
    assert [(item.row_index, item.operation, item.computed_value) for item in actual] == [
        (0, HOURS, Decimal("1.05")), (1, MINUTES, Decimal("120")), (1, HOURS, Decimal("2")),
    ]


def test_extraction_empty_rows_or_metadata(session_metadata):
    assert compute.extract_computation_results({"rows": []}, session_metadata) == []
    assert compute.extract_computation_results({"rows": [{"체류 시간": 3780}]}, []) == []


@pytest.mark.parametrize(
    ("executor_cut", "context_cut"),
    [(False, False), (True, False), (False, True), (True, True)],
    ids=["complete", "executor-only", "context-only", "both"],
)
def test_computation_uses_only_included_rows(executor_cut, context_cut, monkeypatch):
    query = f"SELECT duration_seconds AS elapsed, end_reason AS marker FROM {SESSION}"
    columns = ["elapsed", "marker"]
    rows = [
        {"elapsed": Decimal("3780.000000"), "marker": "completed"},
        {"elapsed": Decimal("7200.000000"), "marker": "inactive"},
    ]
    if executor_cut:
        rows.append({"elapsed": Decimal("36000"), "marker": "logout"})
    original = SQLExecutionResult(columns, rows, False, executed_sql=query)
    original_before = deepcopy(original)
    executor_budget = measure_result_bytes(SQLExecutionResult(columns, rows[:2], executor_cut))
    bounded = limit_result_bytes(original, max_bytes=executor_budget)
    if context_cut:
        full_context = prepare_evidence(bounded, query).context
        monkeypatch.setattr("src.agent.answer_context.MAX_SQL_EVIDENCE_CHARS", len(full_context) - 1)
    evidence = prepare_evidence(bounded, query)
    assert evidence.status == "success"
    payload = evidence.payload
    completeness = analyze_sql_completeness(payload)
    included = 1 if context_cut else 2

    assert completeness.executor_truncated is executor_cut
    assert completeness.context_truncated is context_cut
    assert completeness.all_query_result_rows_included is (not (executor_cut or context_cut))
    assert completeness.executor_returned_row_count == payload["original_row_count"] == 2
    assert completeness.included_row_count == included
    assert payload["rows"] == rows[:included]
    metadata = extract_sql_projection_metadata(query, columns)
    actual = compute.extract_computation_results(payload, metadata)

    assert [(item.row_index, item.column_name, item.operation) for item in actual] == [
        (index, "elapsed", operation) for index in range(included) for operation in (MINUTES, HOURS)
    ]
    expected = [Decimal("63"), Decimal("1.05"), Decimal("120"), Decimal("2")]
    assert [item.computed_value for item in actual] == expected[:2 * included]
    assert all(item.original_value == payload["rows"][item.row_index][item.column_name] for item in actual)
    assert original == original_before


def test_no_computation_payload_when_context_cannot_include_the_first_row():
    query = f"SELECT duration_seconds AS elapsed, end_reason AS marker FROM {SESSION}"
    result = SQLExecutionResult(
        ["elapsed", "marker"], [{"elapsed": 3780, "marker": "x" * MAX_SQL_EVIDENCE_CHARS}], False,
        executed_sql=query,
    )
    evidence = prepare_evidence(result, query)
    assert evidence.status == "context_limit_exceeded"
    assert evidence.payload is None


@pytest.mark.parametrize(
    ("payload", "error"),
    [({}, KeyError), ({"rows": None}, TypeError), ({"rows": [60]}, AttributeError)],
    ids=["missing-rows", "null-rows", "non-mapping-row"],
)
def test_out_of_contract_payload_current_behavior(payload, error, session_metadata):
    with pytest.raises(error):
        compute.extract_computation_results(payload, session_metadata)


def test_out_of_contract_columns_are_not_validated(session_metadata):
    payload = {"columns": ["different"], "rows": [{"체류 시간": 3780}, {"different": 7200}]}
    actual = compute.extract_computation_results(payload, session_metadata)
    assert [(item.row_index, item.column_name) for item in actual] == [
        (0, "체류 시간"), (0, "체류 시간"),
    ]


def test_out_of_contract_duplicate_or_wrong_seconds_metadata_is_trusted():
    query = f"SELECT stamina_spent AS metric FROM {STAGE}"
    metadata, = extract_sql_projection_metadata(query, ["metric"])
    payload = {"columns": ["metric"], "rows": [{"metric": 60}]}
    assert compute.extract_computation_results(payload, [metadata]) == []

    forged = replace(metadata, unit="seconds")
    actual = compute.extract_computation_results(payload, [forged, forged])
    assert [item.operation for item in actual] == [MINUTES, HOURS, MINUTES, HOURS]
    assert actual[:2] == actual[2:]


def test_format_empty():
    actual = compute.format_computation_results([])
    assert isinstance(actual, str)
    assert actual == ""


def test_format_is_json_and_preserves_all_fields_and_decimal_scale():
    results = [
        compute.ComputationResult(
            MINUTES, 2, "체류 시간", Decimal("3780.000000"), "seconds", Decimal("63.000000"), "minutes",
        ),
        compute.ComputationResult(
            PERCENT, 3, "공격력 비율", Decimal("1.50E-130"), "ratio", Decimal("1.5000E-128"), "%",
        ),
    ]
    before = deepcopy(results)

    with localcontext(Context(prec=2)):
        actual = compute.format_computation_results(results)
    assert isinstance(actual, str)
    header, body = actual.split("\n", 1)
    assert header == "[Deterministic Computation]"
    assert json.loads(body) == [
        {"operation": MINUTES, "row_index": 2, "column_name": "체류 시간",
         "original_value": "3780.000000", "original_unit": "seconds",
         "computed_value": "63.000000", "computed_unit": "minutes"},
        {"operation": PERCENT, "row_index": 3, "column_name": "공격력 비율",
         "original_value": "1.50E-130", "original_unit": "ratio",
         "computed_value": "1.5000E-128", "computed_unit": "%"},
    ]
    assert results == before


def test_formatter_leaves_value_consistency_to_evidence_validation():
    inconsistent = compute.ComputationResult(
        MINUTES, 0, "elapsed", Decimal("60"), "seconds", Decimal("999"), "minutes",
    )
    data, = json.loads(compute.format_computation_results([inconsistent]).split("\n", 1)[1])
    assert (data["original_value"], data["computed_value"]) == ("60", "999")


@pytest.fixture
def isolated_reader():
    """Opt in only with the loopback port of the disposable audit container."""
    port = os.environ.get("GAMEOPS_DETERMINISTIC_ISOLATED_PORT")
    if port is None:
        pytest.skip("requires disposable PostgreSQL with the deterministic audit fixture")
    assert os.environ["SQL_READER_HOST"] == "127.0.0.1"
    assert os.environ["SQL_READER_PORT"] == port
    assert os.environ["SQL_READER_DB"] == "gameops"
    assert os.environ["SQL_READER_USER"] == "gameops_sql_reader"
    assert not any(name in os.environ for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"))
    engine = create_sql_reader_engine()
    try:
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT current_user, current_setting('transaction_read_only')"
            ).one() == ("gameops_sql_reader", "on")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def read_sql(isolated_reader):
    statements = []

    def record_sql(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(isolated_reader, "before_cursor_execute", record_sql)
    try:
        def read(query):
            result = execute_read_query(isolated_reader, query)
            assert result.executed_sql == statements[-1]
            return result, result.executed_sql

        yield read
    finally:
        event.remove(isolated_reader, "before_cursor_execute", record_sql)


def test_postgres_duration_alias_preserves_numeric_values_and_nulls(read_sql):
    query = (
        f'SELECT duration_seconds AS "체류 시간" FROM {SESSION} '
        "WHERE session_id <= 5 ORDER BY session_id"
    )
    result, executed_query = read_sql(query)
    evidence = prepare_evidence(result, query)
    assert evidence.query == executed_query
    metadata = extract_sql_projection_metadata(evidence.query, evidence.payload["columns"])
    actual = compute.extract_computation_results(evidence.payload, metadata)

    assert result.columns == ["체류 시간"]
    assert [row["체류 시간"] for row in result.rows] == [
        Decimal("3780"), Decimal("7200"), Decimal("0.6"), Decimal("1"), None,
    ]
    assert metadata[0].source_column == "duration_seconds"
    assert [(item.row_index, item.column_name) for item in actual] == [
        (index, "체류 시간") for index in range(4) for _ in (MINUTES, HOURS)
    ]
    assert [item.computed_value for item in actual if item.operation == MINUTES] == [
        Decimal("63"), Decimal("120"), Decimal("0.01"), Decimal("0.01666666666666666666666666667"),
    ]
    assert all(item.original_value.as_tuple() == result.rows[item.row_index][item.column_name].as_tuple()
               for item in actual)


def test_postgres_ratio_computation_follows_executor_and_context_truncation(read_sql):
    query = (
        f"SELECT power_ratio AS power_vs_recommended FROM {STAGE} "
        "WHERE stage_attempt_id <= 501 ORDER BY stage_attempt_id"
    )
    result, executed_query = read_sql(query)
    evidence = prepare_evidence(result, query)
    assert evidence.query == executed_query
    metadata = extract_sql_projection_metadata(evidence.query, evidence.payload["columns"])

    assert len(result.rows) == MAX_ROWS
    assert evidence.status == "success"
    completeness = analyze_sql_completeness(evidence.payload)
    assert completeness.executor_truncated and completeness.context_truncated
    assert 2 <= completeness.included_row_count < MAX_ROWS
    assert (metadata[0].source_view, metadata[0].source_column) == (STAGE, "power_ratio")
    assert [row[result.columns[0]] for row in result.rows[:2]] == [Decimal("0.7500"), Decimal("1.5000")]

    actual = compute.extract_computation_results(evidence.payload, metadata)
    assert [item.row_index for item in actual] == list(range(completeness.included_row_count))
    assert [item.computed_value for item in actual[:2]] == [Decimal("75"), Decimal("150")]
    for item, row in zip(actual, evidence.payload["rows"]):
        assert (item.column_name, item.original_unit, item.operation, item.computed_unit) == (
            "power_vs_recommended", "ratio", PERCENT, "%",
        )
        assert item.original_value.as_tuple() == row[item.column_name].as_tuple()
        assert Fraction(item.computed_value) == Fraction(row[item.column_name]) * 100


def test_postgres_wide_session_average_is_converted_without_losing_value(read_sql):
    query = f"SELECT AVG(duration_seconds) AS mean_s FROM {SESSION} WHERE session_id = 6"
    result, executed_query = read_sql(query)
    evidence = prepare_evidence(result, query)
    assert evidence.query == executed_query
    metadata = extract_sql_projection_metadata(evidence.query, evidence.payload["columns"])

    assert (metadata[0].aggregation, metadata[0].unit) == ("avg", "seconds")
    assert result.rows == [{"mean_s": Decimal("1234567890123.12345600")}]
    actual = compute.extract_computation_results(evidence.payload, metadata)
    assert [item.operation for item in actual] == [MINUTES, HOURS]
    for item, divisor in zip(actual, (60, 3600)):
        assert item.original_value.as_tuple() == result.rows[0]["mean_s"].as_tuple()
        assert Fraction(item.computed_value) == Fraction(item.original_value) / divisor


def test_postgres_numeric_at_full_precision_round_trips_and_converts_exactly(isolated_reader):
    integer = "9" * 131_072
    fraction = "8" * 16_383
    with isolated_reader.connect() as connection:
        value = connection.exec_driver_sql(
            "SELECT CAST(%s AS NUMERIC)", (f"{integer}.{fraction}",),
        ).scalar_one()

    assert value.as_tuple() == Decimal(f"{integer}.{fraction}").as_tuple()
    converted = compute.convert_numeric_unit(value, PERCENT)
    assert converted is not None
    expected = Decimal(f"{integer}{fraction[:2]}.{fraction[2:]}00")
    assert converted.as_tuple() == expected.as_tuple()
