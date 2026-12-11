"""Focused regressions for the executed SQL carried into answer evidence."""

import json
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from src.agent.answer_context import MAX_SQL_EVIDENCE_CHARS, prepare_sql_evidence
from src.agent.sql_node import sql_node
from src.sql_tool.sql_executor import (
    MAX_RESULT_BYTES,
    SQLExecutionResult,
    limit_result_bytes,
    measure_result_bytes,
)
from src.sql_tool.sql_validator import validate_sql


GENERATED_SQL = 'select session_id as "세션", duration_seconds as "체류" from ops.v_session_details;'
EXECUTED_SQL = validate_sql(GENERATED_SQL)


@pytest.fixture
def sql_state():
    return {
        "route": "sql",
        "sql_query": GENERATED_SQL,
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": SQLExecutionResult(
            ["세션", "체류"], [{"세션": 2, "체류": Decimal("7200.00")}, {"세션": 1, "체류": None}],
            False, executed_sql=EXECUTED_SQL,
        ),
    }


@pytest.mark.parametrize("executed_sql", [None, "", " \t\n", 17, b"SELECT 1"])
def test_successful_sql_evidence_requires_a_nonblank_executed_sql(sql_state, executed_sql):
    sql_state["sql_result"].executed_sql = executed_sql

    with pytest.raises(ValueError, match="Executed SQL is missing or invalid"):
        prepare_sql_evidence(sql_state)


def test_sql_evidence_preserves_executed_projection_and_row_order(sql_state):
    before = deepcopy(sql_state)
    result = sql_state["sql_result"]

    evidence = prepare_sql_evidence(sql_state)

    assert evidence.status == "success"
    assert evidence.query == result.executed_sql == EXECUTED_SQL
    assert f"Query:\n{EXECUTED_SQL}\n\nResult:\n" in evidence.context
    assert GENERATED_SQL not in evidence.context
    assert evidence.payload["columns"] == ["세션", "체류"]
    assert evidence.payload["rows"] == result.rows
    assert [list(row) for row in evidence.payload["rows"]] == [result.columns, result.columns]
    assert evidence.payload["rows"][0]["체류"] == Decimal("7200.00")
    assert sql_state == before


def test_executed_query_uses_the_sql_context_budget(sql_state):
    result = sql_state["sql_result"]
    full = prepare_sql_evidence(sql_state)
    assert full.status == "success"
    assert MAX_SQL_EVIDENCE_CHARS == 6000
    padding = MAX_SQL_EVIDENCE_CHARS - len(full.context)
    result.executed_sql += " /* " + "한" * (padding - len(" /*  */")) + " */"
    exact = prepare_sql_evidence(sql_state)

    assert exact.status == "success"
    assert exact.query == result.executed_sql
    assert len(exact.context) == 6000

    result.executed_sql = result.executed_sql.replace(" /* ", " /* 가", 1)
    over = prepare_sql_evidence(sql_state)

    assert over.status == "success"
    assert over.payload["context_truncated"] is True
    assert over.payload["rows"] == result.rows[:1]
    assert over.query == result.executed_sql
    assert GENERATED_SQL not in over.context


@pytest.mark.parametrize("truncated", [False, True])
def test_result_measurement_matches_the_legacy_payload(truncated):
    @dataclass
    class LegacyResult:
        columns: list
        rows: list
        truncated: bool

    original = LegacyResult(
        ["게임", "금액", "날짜", "메모"],
        [{"게임": "운영", "금액": Decimal("1.2300"), "날짜": date(2026, 12, 1), "메모": None}],
        truncated,
    )
    packed = json.dumps(asdict(original), ensure_ascii=False, default=str)
    assert '"운영"' in packed and '"1.2300"' in packed and '"2026-12-01"' in packed and "null" in packed
    expected_bytes = len(packed.encode("utf-8"))

    result = SQLExecutionResult(**asdict(original))
    assert measure_result_bytes(result) == expected_bytes
    with_sql = replace(result, executed_sql=EXECUTED_SQL + " /* " + "한" * MAX_RESULT_BYTES + " */")
    assert measure_result_bytes(with_sql) == expected_bytes


def test_default_byte_limit_keeps_exact_fit_and_removes_one_overflow_row():
    assert MAX_RESULT_BYTES == 1024 * 1024
    result = SQLExecutionResult(
        ["marker"], [{"marker": "first"}, {"marker": ""}], False, executed_sql=EXECUTED_SQL,
    )
    result.rows[-1]["marker"] = "x" * (MAX_RESULT_BYTES - measure_result_bytes(result))
    assert measure_result_bytes(result) == MAX_RESULT_BYTES
    exact = limit_result_bytes(result)
    assert exact == result
    assert exact is not result
    assert exact.rows is not result.rows

    result.rows[-1]["marker"] += "x"
    snapshot = deepcopy(result)
    assert measure_result_bytes(result) == MAX_RESULT_BYTES + 1
    bounded = limit_result_bytes(result)

    assert bounded == SQLExecutionResult(
        result.columns, result.rows[:1], True, executed_sql=EXECUTED_SQL,
    )
    assert bounded.rows[0] is not result.rows[0]
    assert result == snapshot


@pytest.mark.parametrize(
    ("generated_sql", "execution_status"),
    [
        ("SELECT 1", "validation_failed"),
        (GENERATED_SQL, "execution_failed"),
    ],
)
def test_failed_sql_node_publishes_no_execution_provenance(generated_sql, execution_status):
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    execute = connection.execution_options.return_value.exec_driver_sql
    execute.side_effect = SQLAlchemyError("test query failure")
    state = {"route": "sql", "sql_query": generated_sql, "sql_generation_status": "success"}

    update = sql_node(state, engine)
    prepared = prepare_sql_evidence({**state, **update})

    if execution_status == "validation_failed":
        engine.connect.assert_not_called()
    else:
        execute.assert_called_once_with(EXECUTED_SQL)
    assert update == {"sql_result": None, "sql_execution_status": execution_status}
    assert prepared.status == execution_status
    assert prepared.query is None and prepared.payload is None
    assert "Query:" not in prepared.context
