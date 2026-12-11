"""결과 제한 단위 테스트와 SQL Reader 읽기 전용 통합 테스트."""

import json
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
import pytest

from unittest.mock import MagicMock, Mock

from sqlalchemy import text, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from src.sql_tool.reader_engine import create_sql_reader_engine

from src.sql_tool.sql_executor import (
    SQLExecutionResult,
    measure_result_bytes,
    limit_result_bytes,
    execute_read_query,
    SQLExecutionError,
    MAX_RESULT_BYTES,
)

from src.sql_tool.sql_validator import SQLValidationError, validate_sql


def test_measure_result_bytes_counts_utf8_bytes():
    result = SQLExecutionResult(
        columns=["message"],
        rows=[{"message": "게임 운영 분석"}],
        truncated=False,
    )

    result_dump = len(
        json.dumps(
            {"columns": result.columns, "rows": result.rows, "truncated": result.truncated},
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    )

    assert measure_result_bytes(result) == result_dump


def test_limit_result_bytes_preserves_small_result():

    result = SQLExecutionResult(
        columns=["message"],
        rows=[
            {
                "message": "test1",
            },
            {
                "message": "test2",
            },
        ],
        truncated=False,
    )

    limit_result = limit_result_bytes(result, max_bytes=1024)

    assert result.columns == limit_result.columns
    assert result.rows == limit_result.rows
    assert limit_result.truncated is False


def test_limit_result_bytes_truncates_large_result():
    result = SQLExecutionResult(
        columns=["message"],
        rows=[
            {
                "message": "testtesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttest1",
            },
            {
                "message": "testtesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttest2",
            },
            {
                "message": "testtesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttesttest3",
            },
        ],
        truncated=False,
    )
    result_copy = deepcopy(result)

    limit_result = limit_result_bytes(result, max_bytes=200)

    assert measure_result_bytes(limit_result) <= 200
    assert measure_result_bytes(result) > 200
    assert len(limit_result.rows) < len(result.rows)
    assert limit_result.truncated is True
    assert result.rows == result_copy.rows
    assert limit_result.rows == result.rows[: len(limit_result.rows)]


def test_limit_result_bytes_rejects_unreducible_result():

    result = SQLExecutionResult(
        columns=["A" * 200],
        rows=[],
        truncated=False,
    )

    with pytest.raises(ValueError):
        limit_result_bytes(result, max_bytes=100)


@pytest.fixture
def reader_engine():
    """루트 격리 DB 설정과 별개인 전용 Reader Engine을 만들고 풀을 정리한다."""
    engine = create_sql_reader_engine()

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.mark.parametrize("view", [
    "ops.v_user_payment_summary",
    "ops.v_stage_attempt_details",
    "ops.v_session_details",
    "ops.v_user_cohort_base",
    "ops.v_crash_event_details",
    "ops.v_commerce_events",
])
def test_execute_read_query_returns_aggregate(reader_engine, view):
    result = execute_read_query(reader_engine, f"SELECT COUNT(*) AS total FROM {view}")

    assert result.columns == ["total"]
    assert len(result.rows) == 1
    assert isinstance(result.rows[0]["total"], int)
    assert result.truncated is False


def test_execute_read_query_returns_session_columns(reader_engine):
    result = execute_read_query(reader_engine, """
        SELECT session_id, platform, version_name
        FROM ops.v_session_details
        ORDER BY session_id
        LIMIT 1
    """)

    assert result.columns == ["session_id", "platform", "version_name"]
    assert len(result.rows) <= 1
    assert result.truncated is False


def test_execute_read_query_returns_cohort_columns(reader_engine):
    result = execute_read_query(reader_engine, """
        SELECT user_id, platform, signup_day_kst, d1_day_kst
        FROM ops.v_user_cohort_base
        ORDER BY user_id
        LIMIT 1
    """)

    assert result.columns == ["user_id", "platform", "signup_day_kst", "d1_day_kst"]
    assert len(result.rows) == 1
    row = result.rows[0]
    assert isinstance(row["user_id"], int)
    assert row["platform"] in ("ios", "android")
    assert isinstance(row["signup_day_kst"], date)
    assert row["d1_day_kst"] == row["signup_day_kst"] + timedelta(days=1)
    assert result.truncated is False


def test_execute_read_query_returns_crash_columns(reader_engine):
    result = execute_read_query(reader_engine, """
        SELECT crash_event_id, platform, version_name, stage_code, reconnect_seconds
        FROM ops.v_crash_event_details
        ORDER BY crash_event_id
        LIMIT 1
    """)

    assert result.columns == ["crash_event_id", "platform", "version_name", "stage_code", "reconnect_seconds"]
    assert len(result.rows) <= 1
    assert result.truncated is False
    for row in result.rows:
        assert isinstance(row["crash_event_id"], int)
        assert row["platform"] in ("ios", "android")
        assert isinstance(row["version_name"], str)
        assert row["stage_code"] is None or isinstance(row["stage_code"], str)
        assert row["reconnect_seconds"] is None or isinstance(row["reconnect_seconds"], Decimal)


def test_execute_read_query_returns_empty_rows(reader_engine):
    sql = """
        SELECT *
        FROM ops.v_user_payment_summary
        WHERE 1 = 0;
    """

    result = execute_read_query(reader_engine, sql)

    assert result.columns != []
    assert result.rows == []
    assert result.truncated is False


def test_execute_read_query_raises_execution_error(reader_engine):
    sql = """
        SELECT __nonexistent_column_for_test__
        FROM ops.v_user_payment_summary;
    """

    with pytest.raises(SQLExecutionError):
        execute_read_query(reader_engine, sql)


def test_execute_read_query_preserves_validation_error(reader_engine):
    sql = """
        SELECT *
        FROM ops.users;
    """

    with pytest.raises(SQLValidationError):
        execute_read_query(reader_engine, sql)


def test_execute_read_query_truncates_at_max_rows(reader_engine):
    sql = """
        SELECT 1 AS marker
        FROM ops.v_stage_attempt_details;
    """

    result = execute_read_query(reader_engine, sql)

    assert result.columns == ["marker"]
    assert len(result.rows) == 500
    assert result.truncated is True
    assert measure_result_bytes(result) <= MAX_RESULT_BYTES
    assert result.executed_sql == validate_sql(sql)

def test_execute_read_query_handles_connection_failure():
    engine = Mock(spec=Engine)
    engine.connect.side_effect = SQLAlchemyError("DB 연결 실패")

    sql = """
        SELECT COUNT(*) AS total
        FROM ops.v_user_payment_summary;
    """

    with pytest.raises(SQLExecutionError):
        execute_read_query(engine, sql)


@pytest.mark.parametrize("relation", ["ops.users", "ops.crash_events", "ops.v_rag_knowledge_documents"])
def test_execute_read_query_does_not_connect_on_validation_error(relation):
    engine = Mock(spec=Engine)

    sql = f"SELECT * FROM {relation}"

    with pytest.raises(SQLValidationError):
        execute_read_query(engine, sql)

    engine.connect.assert_not_called()


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SELECT * FROM ops.v_user_payment_summary JOIN ops.v_stage_attempt_details ON TRUE",
            id="explicit",
        ),
        pytest.param(
            "SELECT * FROM ops.v_user_payment_summary, ops.v_stage_attempt_details",
            id="implicit",
        ),
        pytest.param(
            "SELECT * FROM ops.v_session_details WHERE EXISTS ("
            "SELECT 1 FROM ops.v_user_payment_summary JOIN ops.v_stage_attempt_details ON TRUE)",
            id="nested",
        ),
    ],
)
def test_execute_read_query_does_not_connect_on_join(sql):
    engine = Mock(spec=Engine)

    with pytest.raises(SQLValidationError, match=r"^허용되지 않은 SQL 구문입니다: Join$"):
        execute_read_query(engine, sql)

    engine.connect.assert_not_called()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) AS total FROM ops.v_user_payment_summary",
        "SELECT COUNT(*) AS total FROM ops.v_crash_event_details "
        "WHERE (platform = 'ios' OR platform = 'android') AND crash_event_id >= 10",
        "SELECT COUNT(*) AS total FROM ops.v_crash_event_details GROUP BY platform, version_name",
        "SELECT COUNT(DISTINCT user_id) AS total FROM ops.v_crash_event_details",
    ],
)
def test_execute_read_query_executes_validated_single_view(sql):
    engine = MagicMock(spec=Engine)
    connection = engine.connect.return_value.__enter__.return_value
    query = connection.execution_options.return_value.exec_driver_sql
    query.return_value.keys.return_value = ["total"]
    query.return_value.mappings.return_value.fetchmany.return_value = [{"total": 3}]

    result = execute_read_query(engine, f"  {sql};")

    engine.connect.assert_called_once_with()
    connection.execution_options.assert_called_once_with(yield_per=100, no_parameters=True)
    query.assert_called_once_with(sql)
    assert result == SQLExecutionResult(
        columns=["total"], rows=[{"total": 3}], truncated=False, executed_sql=sql,
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT crash_event_id FROM ops.v_crash_event_details WHERE (NOT user_id > 0)",
        "SELECT user_id > 0 FROM ops.v_crash_event_details",
        "SELECT crash_event_id FROM ops.v_crash_event_details "
        "WHERE user_id > 0 AND (pg_sleep(1) = 0)",
        "SELECT platform, COUNT(*) FROM ops.v_crash_event_details GROUP BY 1",
    ],
)
def test_execute_read_query_rejects_disallowed_conditions_before_connecting(sql):
    engine = Mock(spec=Engine)

    with pytest.raises(SQLValidationError):
        execute_read_query(engine, sql)

    engine.connect.assert_not_called()


def test_reader_engine_uses_restricted_role(reader_engine):
    with reader_engine.connect() as connection:
        result = connection.execute(text("SELECT current_user;")).scalar_one()

    assert result == "gameops_sql_reader"


def test_reader_engine_defaults_to_read_only(reader_engine):
    with reader_engine.connect() as connection:
        result = connection.execute(text("SHOW transaction_read_only")).scalar_one()

    assert result == "on"


def test_execute_read_query_recovers_after_db_error(reader_engine):
    non_exist_sql = """
        SELECT __nonexistent_column_for_test__
        FROM ops.v_user_payment_summary;
    """

    normal_sql = """
        SELECT COUNT(*) AS total
        FROM ops.v_user_payment_summary;
    """
    
    with pytest.raises(SQLExecutionError):
        execute_read_query(reader_engine, non_exist_sql)


    result = execute_read_query(reader_engine, normal_sql)

    assert result.columns == ["total"]
    assert len(result.rows) == 1
    assert result.truncated is False


def test_execute_read_query_does_not_truncate_exact_max_rows(reader_engine):
    sql = """
        SELECT 1 AS marker
        FROM ops.v_stage_attempt_details
        LIMIT 500;
    """

    result = execute_read_query(reader_engine, sql)

    assert len(result.rows) == 500
    assert result.truncated is False
    assert result.executed_sql == validate_sql(sql)


def test_execute_read_query_applies_transaction_settings(reader_engine):
    # 실제 커서 실행을 기록해 보안 설정이 SELECT보다 먼저 적용되는지 검증한다.

    executed_sql = []

    sql = """
        SELECT COUNT(*) AS total
        FROM ops.v_user_payment_summary;
    """

    def record_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    event.listen(
        reader_engine,
        "before_cursor_execute",
        record_sql,
    )

    try:
        result = execute_read_query(reader_engine, sql)
    finally:
        event.remove(reader_engine, "before_cursor_execute", record_sql,)

    assert executed_sql[:3] == [
        "SET TRANSACTION READ ONLY",
        "SET LOCAL statement_timeout = '5s'",
        "SET LOCAL lock_timeout = '2s'",
    ]

    assert len(executed_sql) == 4
    assert result.executed_sql == executed_sql[3] == validate_sql(sql)
    assert result.executed_sql != sql


def test_reader_transaction_local_settings_do_not_leak(reader_engine):
    """정상 종료 시 SET LOCAL 값이 역할 기본값으로 복원되는지 검증한다."""
    with reader_engine.connect() as connection:
        with connection.begin():
            connection.execute(text("SET LOCAL statement_timeout = '4s'"))
            result1 = connection.execute(text("SHOW statement_timeout")).scalar_one()

            assert result1 == "4s"

        result2 = connection.execute(text("SHOW statement_timeout")).scalar_one()

        assert result2 == "5s"


@pytest.mark.parametrize("relation", [
    "ops.users",
    "ops.crash_events",
    "ops.v_rag_knowledge_documents",
    "simulation.incident_rules",
    "evaluation.incident_ground_truth",
])
def test_reader_role_cannot_access_ungranted_relation(reader_engine, relation):
    """Validator를 거치지 않는 조회에도 DB 권한을 적용한다."""
    sql = f"SELECT 1 FROM {relation} LIMIT 1;"

    with reader_engine.connect() as connection:
        with pytest.raises(SQLAlchemyError) as exc_info:
            connection.execute(text(sql))

    assert exc_info.value.orig.sqlstate == "42501"



def test_execute_read_query_rejects_duplicate_columns(reader_engine):
    sql = """
        SELECT 1 AS marker, 2 AS marker
        FROM ops.v_user_payment_summary
        LIMIT 1;
    """

    with pytest.raises(SQLExecutionError):
        execute_read_query(reader_engine, sql)
