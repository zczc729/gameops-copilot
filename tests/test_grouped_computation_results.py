"""Grouped Records compatibility and preservation checks without database access."""

import json
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal

import pytest

from scripts.answer_context_format_fixtures import DATASET, build_fixtures
from src.agent.answer_context_format import compact, render_context, reshape
from src.agent.deterministic_compute import (
    ComputationResult,
    extract_computation_results,
    format_grouped_computation_results,
    group_computation_results,
)
from src.agent.semantic_metadata import extract_sql_projection_metadata

HEADER = "[Deterministic Computation]\n"
MINUTES = "seconds_to_minutes"
HOURS = "seconds_to_hours"
RUN_RESULTS = (
    DATASET.parent / "answer_context_format_evaluation" / "20261201_155307_504102" / "results.json"
)


@pytest.fixture(scope="module")
def evaluation_cases():
    fixtures = {entry["question_id"]: evidence for entry, evidence in build_fixtures()}
    stored = {entry["question_id"]: entry["contexts"]["format_b"]
              for entry in json.loads(DATASET.read_bytes())}
    executed = {entry["question_id"]: entry["context"]
                for entry in json.loads(RUN_RESULTS.read_bytes()) if entry["context_format"] == "format_b"}
    assert len(fixtures) == 12
    assert fixtures.keys() == stored.keys() == executed.keys()
    return fixtures, stored, executed


def value(row_index, computed_value):
    return {"row_index": row_index, "computed_value": computed_value}


def duration(row_index=0, name="seconds", operation=MINUTES, computed="1.00"):
    return ComputationResult(
        operation, row_index, name, Decimal("60"), "seconds", Decimal(computed),
        "minutes" if operation == MINUTES else "hours",
    )


def context_with_grouped_formatter(evidence):
    sql, remaining = evidence.fixed_sections()
    payload = evidence.sql_payload
    grouped = group_computation_results(evidence.calculations, payload["columns"])
    section = format_grouped_computation_results(grouped)
    if section:
        sql.append(section)
    return "\n\n".join([evidence.sql_header + compact(payload), *sql, *remaining])


@pytest.mark.parametrize("question_id", [f"ACF1_{n:03d}" for n in range(1, 13)])
def test_matches_evaluation_b_and_archived_context(evaluation_cases, question_id):
    fixtures, stored, executed = evaluation_cases
    evidence = fixtures[question_id]
    snapshot = deepcopy(evidence)
    payload, expected = reshape(evidence, "format_b")
    grouped = group_computation_results(evidence.calculations, payload["columns"])

    assert grouped == (expected if expected is not None else {"row_index_base": 0, "groups": []})
    formatted = format_grouped_computation_results(grouped)
    assert formatted == (HEADER + compact(expected) if expected is not None else "")
    context = context_with_grouped_formatter(evidence).encode("utf-8")
    assert context == render_context(evidence, "format_b").encode("utf-8")
    assert context == stored[question_id].encode("utf-8") == executed[question_id].encode("utf-8")
    assert evidence == snapshot

    original_records = {
        (record.column_name, record.operation, record.row_index): record
        for record in evidence.calculations
    }
    assert sum(len(group["values"]) for group in grouped["groups"]) == len(evidence.calculations)
    for group in grouped["groups"]:
        column = group["column_name"]
        assert payload["columns"][group["source_column_index"]] == column
        for item in group["values"]:
            index = item["row_index"]
            record = original_records.pop((column, group["operation"], index))
            assert Decimal(payload["rows"][index][column]) == record.original_value
            assert item["computed_value"] == str(record.computed_value)
    assert not original_records


def test_empty_results_omit_section_in_both_contexts(evaluation_cases):
    fixtures, _, _ = evaluation_cases
    evidence = replace(fixtures["ACF1_001"], calculations=[])
    payload, expected = reshape(evidence, "format_b")
    assert expected is None
    grouped = group_computation_results([], payload["columns"])
    assert grouped == group_computation_results([], []) == {"row_index_base": 0, "groups": []}
    assert format_grouped_computation_results(grouped) == ""
    context = context_with_grouped_formatter(evidence)
    assert context == render_context(evidence, "format_b")
    assert HEADER not in context
    assert evidence.sql_header + compact(payload) in context


def test_single_computation_has_exact_compact_unicode_output():
    name = '경과 "초" \\ 🎮'
    grouped = group_computation_results([duration(name=name)], ["session_id", name])
    assert grouped == {"row_index_base": 0, "groups": [{
        "id": "d0", "source_column_index": 1, "column_name": name, "operation": MINUTES,
        "original_unit": "seconds", "computed_unit": "minutes", "values": [value(0, "1.00")],
    }]}
    expected = (
        r'{"row_index_base":0,"groups":[{"id":"d0","source_column_index":1,'
        r'"column_name":"경과 \"초\" \\ 🎮","operation":"seconds_to_minutes",'
        r'"original_unit":"seconds","computed_unit":"minutes","values":[{"row_index":0,'
        r'"computed_value":"1.00"}]}]}'
    )
    assert format_grouped_computation_results(grouped).encode("utf-8") == (HEADER + expected).encode("utf-8")


def test_extraction_preserves_null_gaps_zero_and_alias_links():
    query = (
        'SELECT session_id AS original, duration_seconds AS derived, duration_seconds AS d0 '
        'FROM ops.v_session_details'
    )
    columns = ["original", "derived", "d0"]
    payload = {"columns": columns, "rows": [
        {"original": 10, "derived": 60, "d0": 60},
        {"original": 11, "derived": None, "d0": None},
        {"original": 12, "derived": 0, "d0": 0},
        {"original": 13, "derived": 60, "d0": 60},
    ]}
    snapshot = deepcopy(payload)
    records = extract_computation_results(payload, extract_sql_projection_metadata(query, columns))
    groups = group_computation_results(records, columns)["groups"]

    assert [(g["id"], g["source_column_index"], g["column_name"], g["operation"]) for g in groups] == [
        ("d0", 1, "derived", MINUTES), ("d1", 1, "derived", HOURS),
        ("d2", 2, "d0", MINUTES), ("d3", 2, "d0", HOURS),
    ]
    for group in groups:
        first = next(record for record in records
                     if (record.column_name, record.operation) == (group["column_name"], group["operation"]))
        assert group["values"] == [value(0, str(first.computed_value)), value(2, "0"),
                                   value(3, str(first.computed_value))]
        assert group["original_unit"] == "seconds"
        assert group["computed_unit"] == ("minutes" if group["operation"] == MINUTES else "hours")
    assert groups[0]["values"][0]["computed_value"] == "1"
    assert payload == snapshot


@pytest.mark.parametrize(
    ("raw", "percent"),
    [
        ("0.7500", "75.0000"),
        ("0.00000000000000000000000000000000123400", "1.2340000E-31"),
        ("9" * 5000 + ".00012300", "9" * 5000 + "00.01230000"),
    ],
    ids=["ratio", "small_decimal", "large_decimal"],
)
def test_ratio_conversion_keeps_decimal_spelling(raw, percent):
    columns = ["d0"]
    query = "SELECT power_ratio AS d0 FROM ops.v_stage_attempt_details"
    payload = {"columns": columns, "rows": [{"d0": Decimal(raw)}]}
    records = extract_computation_results(payload, extract_sql_projection_metadata(query, columns))
    grouped = group_computation_results(records, columns)
    assert grouped["groups"] == [{
        "id": "d0", "source_column_index": 0, "column_name": "d0",
        "operation": "ratio_to_percentage", "original_unit": "ratio", "computed_unit": "%",
        "values": [value(0, percent)],
    }]
    assert json.loads(format_grouped_computation_results(grouped).removeprefix(HEADER)) == grouped


def test_first_seen_order_no_sorting_deduplication_or_mutation():
    columns = ["a", "b"]
    repeated = duration(8, "b")
    records = [repeated, duration(6, "a"), duration(1, "b"), repeated]
    original_objects = tuple(records)
    snapshot = deepcopy(records)

    grouped = group_computation_results(records, columns)
    for _ in range(2):
        assert group_computation_results(records, columns) == grouped
        assert format_grouped_computation_results(group_computation_results(records, columns)) == (
            format_grouped_computation_results(grouped)
        )
    first, second = grouped["groups"]
    assert (first["id"], first["source_column_index"], first["values"]) == (
        "d0", 1, [value(8, "1.00"), value(1, "1.00"), value(8, "1.00")],
    )
    assert (second["id"], second["source_column_index"], second["values"]) == (
        "d1", 0, [value(6, "1.00")],
    )
    assert records == snapshot
    assert all(current is original for current, original in zip(records, original_objects, strict=True))
    assert columns == ["a", "b"]


def test_format_keeps_group_ids_after_values_and_group_are_removed():
    grouped = group_computation_results(
        [duration(1, "a"), duration(1, "b"), duration(5, "b"), duration(5, "b", HOURS)],
        ["a", "b"],
    )
    grouped["groups"].pop(0)
    grouped["groups"][0]["values"].pop(0)
    snapshot = deepcopy(grouped)
    wire = json.loads(format_grouped_computation_results(grouped).removeprefix(HEADER))
    assert [group["id"] for group in wire["groups"]] == ["d1", "d2"]
    assert wire["groups"][0]["values"] == [value(5, "1.00")]
    assert wire == snapshot == grouped


def test_missing_column_raises_key_error_without_changing_inputs():
    columns = ["seconds"]
    records = [duration(), duration(name="missing")]
    snapshot = deepcopy(records)
    with pytest.raises(KeyError, match="missing"):
        group_computation_results(records, columns)
    assert records == snapshot
    assert columns == ["seconds"]


def test_grouping_retains_unvalidated_indices_duplicates_and_first_units():
    first = duration(-3)
    second = replace(first, original_unit="invalid", computed_unit="invalid", computed_value=Decimal("NaN"))
    group, = group_computation_results([first, second], ["seconds"])["groups"]
    assert (group["original_unit"], group["computed_unit"]) == ("seconds", "minutes")
    assert group["values"] == [value(-3, "1.00"), value(-3, "NaN")]
    assert '"computed_value":"NaN"' in format_grouped_computation_results({"groups": [group]})


def test_formatter_uses_string_fallback_and_rejects_native_nonfinite_float():
    grouped = group_computation_results([duration()], ["seconds"])
    item = grouped["groups"][0]["values"][0]
    item["computed_value"] = Decimal("1.00")
    assert '"computed_value":"1.00"' in format_grouped_computation_results(grouped)
    item["computed_value"] = float("nan")
    with pytest.raises(ValueError, match="Out of range float"):
        format_grouped_computation_results(grouped)
