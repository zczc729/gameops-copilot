"""Compare the production Executor's SQL with the SELECT received by PostgreSQL."""

import os
from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock

import psycopg
import pytest
from psycopg import pq, sql
from sqlalchemy import event
from sqlalchemy.engine import Engine

from src.agent.answer_context import prepare_answer_context
from src.agent.semantic_metadata import extract_sql_projection_metadata
from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import MAX_RESULT_BYTES, SQLExecutionError, execute_read_query, measure_result_bytes
from src.sql_tool.sql_validator import SQLValidationError, validate_sql


SESSION = "ops.v_session_details"


@pytest.fixture
def isolated_reader():
    """Use disposable PostgreSQL seeded with tests/sql/executed_sql_provenance_seed.sql."""
    port = os.environ.get("GAMEOPS_EXECUTED_SQL_ISOLATED_PORT")
    if port is None:
        pytest.skip("requires the disposable PostgreSQL SQL provenance fixture")
    assert port.isdecimal() and int(port) not in (5432, 5433)
    assert os.environ["SQL_READER_HOST"] == "127.0.0.1"
    assert os.environ["SQL_READER_PORT"] == port
    assert os.environ["SQL_READER_DB"] == "gameops"
    assert os.environ["SQL_READER_USER"] == "gameops_sql_reader"
    assert not any(
        name in os.environ for name in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")
    )
    engine = create_sql_reader_engine()
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def select_trace(isolated_reader):
    """Observe the actual parameterless DBAPI dispatch and inspect its declared server cursor."""
    url = isolated_reader.url
    driver_calls = []
    server_selects = []
    with psycopg.connect(
        host=url.host, port=url.port, user=url.username, password=url.password, dbname=url.database,
        autocommit=True,
    ) as observer:
        assert observer.execute("SHOW standard_conforming_strings").fetchone() == ("on",)

        def record_parameterless_dispatch(cursor, statement, context):
            if isinstance(cursor, psycopg.ServerCursor):
                assert context.execution_options["yield_per"] == 100
                driver_calls.append(statement)

        def record_server_select(connection, cursor, statement, parameters, context, executemany):
            if not isinstance(cursor, psycopg.ServerCursor):
                return
            server_command, = observer.execute(
                "SELECT query FROM pg_stat_activity WHERE pid = %s",
                (cursor.connection.info.backend_pid,),
            ).fetchone()
            declaration = sql.SQL("DECLARE {} CURSOR FOR ").format(sql.Identifier(cursor.name))
            prefix = declaration.as_string(observer)
            assert server_command.startswith(prefix)
            server_selects.append(server_command.removeprefix(prefix))

        event.listen(isolated_reader, "do_execute_no_params", record_parameterless_dispatch)
        event.listen(isolated_reader, "after_cursor_execute", record_server_select)
        try:
            yield driver_calls, server_selects
        finally:
            event.remove(isolated_reader, "after_cursor_execute", record_server_select)
            event.remove(isolated_reader, "do_execute_no_params", record_parameterless_dispatch)


@pytest.mark.parametrize(
    ("generated", "expected_row", "expected_sources", "normalized_expressions"),
    [
        pytest.param(
            f"select session_id from {SESSION} order by session_id limit 1;",
            {"session_id": 1},
            [("session_id", "session_id")],
            ("SELECT session_id",),
            id="canonical-select",
        ),
        pytest.param(
            f'select duration_seconds as "체류", session_id as "세션", '
            f'MIN(session_id, user_id) as lo, MAX(session_id, user_id) as hi '
            f'from {SESSION} where session_id = 2;',
            {"체류": Decimal("7200.000000"), "세션": 2, "lo": 1, "hi": 2},
            [("체류", "duration_seconds"), ("세션", "session_id")],
            ("LEAST(session_id, user_id)", "GREATEST(session_id, user_id)"),
            id="canonical-scalar-extrema",
        ),
        pytest.param(
            f"SELECT '50%' AS marker FROM {SESSION} LIMIT 1",
            {"marker": "50%"},
            [],
            (),
            id="percent",
        ),
        pytest.param(
            rf"SELECT '\:probe' AS marker FROM {SESSION} LIMIT 1",
            {"marker": r"\:probe"},
            [],
            (),
            id="escaped-colon-literal",
        ),
        pytest.param(
            rf'SELECT duration_seconds AS "\:elapsed" FROM {SESSION} WHERE session_id = 2',
            {r"\:elapsed": Decimal("7200.000000")},
            [(r"\:elapsed", "duration_seconds")],
            (),
            id="escaped-colon-alias",
        ),
        pytest.param(
            f"SELECT ':probe' AS marker FROM {SESSION} LIMIT 1",
            {"marker": ":probe"},
            [],
            (),
            id="unescaped-colon-literal",
        ),
        pytest.param(
            rf"SELECT 'i%_\%' AS marker FROM {SESSION} LIMIT 1",
            {"marker": r"i%_\%"},
            [],
            (),
            id="like-pattern-literal",
        ),
        pytest.param(
            f"SELECT '%s' AS positional, '%(probe)s' AS named, '$1' AS numbered, '?' AS qmark "
            f"FROM {SESSION} LIMIT 1",
            {"positional": "%s", "named": "%(probe)s", "numbered": "$1", "qmark": "?"},
            [],
            (),
            id="placeholder-like-literals",
        ),
        pytest.param(
            rf"""SELECT duration_seconds AS "체류 :%_ ""초""\경로",
                 '게임 ''운영'' :💡 %_\경로' AS "한글 %_값" FROM {SESSION} WHERE session_id = 2""",
            {
                r'체류 :%_ "초"\경로': Decimal("7200.000000"),
                "한글 %_값": r"게임 '운영' :💡 %_\경로",
            },
            [(r'체류 :%_ "초"\경로', "duration_seconds")],
            (),
            id="unicode-and-special-characters",
        ),
    ],
)
def test_production_executor_preserves_server_select_and_evidence(
    isolated_reader, select_trace, generated, expected_row, expected_sources, normalized_expressions,
):
    validated = validate_sql(generated)
    result = execute_read_query(isolated_reader, generated)
    driver_calls, server_selects = select_trace

    assert driver_calls == server_selects == [validated]
    assert result.executed_sql == validated
    if normalized_expressions:
        assert generated != validated
        assert all(expression in validated for expression in normalized_expressions)
    assert result.columns == list(expected_row)
    assert result.rows == [expected_row]
    assert result.truncated is False

    prepared = prepare_answer_context({
        "question": "SQL 결과를 확인해 주세요.",
        "route": "sql",
        "sql_query": generated,
        "sql_generation_status": "success",
        "sql_execution_status": "success",
        "sql_result": result,
    })
    evidence = prepared.sql_evidence
    assert evidence.status == "success"
    assert evidence.query == validated
    assert prepared.context == evidence.context
    assert evidence.context.split("\nQuery:\n", 1)[1].split("\n\nResult:\n", 1)[0] == validated
    assert evidence.payload["columns"] == list(expected_row)
    assert evidence.payload["rows"] == [expected_row]
    metadata = extract_sql_projection_metadata(evidence.query, evidence.payload["columns"])
    assert metadata == extract_sql_projection_metadata(server_selects[0], result.columns)
    assert [(column.output_name, column.source_column) for column in metadata] == expected_sources
    assert all(column.source_view == SESSION and column.aggregation is None for column in metadata)


@pytest.mark.parametrize(
    ("query", "node"),
    [
        pytest.param(f"SELECT session_id FROM {SESSION} WHERE platform LIKE 'i%_'", "Like", id="like-operator"),
        pytest.param(f"SELECT session_id FROM {SESSION} WHERE platform ILIKE 'i%_'", "ILike", id="ilike-operator"),
        pytest.param(f"SELECT $1 AS marker FROM {SESSION}", "Parameter", id="bare-numbered-parameter"),
        pytest.param(f"SELECT :probe AS marker FROM {SESSION}", "Placeholder", id="bare-colon-parameter"),
        pytest.param(f"SELECT ? AS marker FROM {SESSION}", "Placeholder", id="bare-qmark-parameter"),
        pytest.param(f"SELECT %s AS marker FROM {SESSION}", "Placeholder", id="bare-positional-parameter"),
        pytest.param(f"SELECT %(probe)s AS marker FROM {SESSION}", "Placeholder", id="bare-named-parameter"),
    ],
)
def test_executor_rejects_unsupported_operators_and_parameters_before_connecting(query, node):
    engine = Mock(spec=Engine)
    with pytest.raises(SQLValidationError, match=f"AST 노드입니다: {node}$"):
        execute_read_query(engine, query)
    engine.connect.assert_not_called()


@pytest.mark.parametrize("fails", [False, True], ids=["success", "db-error"])
def test_executor_transaction_settings_and_cursor_cleanup(isolated_reader, fails):
    checked_cursors = []

    def check_transaction(connection, cursor, statement, parameters, context, executemany):
        if not isinstance(cursor, psycopg.ServerCursor):
            return
        with cursor.connection.cursor() as control:
            settings = control.execute(
                "SELECT current_user, current_setting('transaction_read_only'), "
                "current_setting('statement_timeout'), current_setting('lock_timeout')"
            ).fetchone()
        assert settings == ("gameops_sql_reader", "on", "5s", "2s")
        checked_cursors.append((cursor.connection, cursor.name))

    column = "__nonexistent_column_for_test__" if fails else "session_id"
    query = f"SELECT {column} FROM {SESSION} LIMIT 1"
    event.listen(isolated_reader, "before_cursor_execute", check_transaction)
    try:
        if fails:
            with pytest.raises(SQLExecutionError) as error:
                execute_read_query(isolated_reader, query)
            assert error.value.__cause__.orig.sqlstate == "42703"
        else:
            result = execute_read_query(isolated_reader, query)
            assert result.executed_sql == validate_sql(query)
    finally:
        event.remove(isolated_reader, "before_cursor_execute", check_transaction)

    (dbapi_connection, cursor_name), = checked_cursors
    assert dbapi_connection.info.transaction_status == pq.TransactionStatus.IDLE
    assert isolated_reader.pool.checkedout() == 0
    with isolated_reader.connect() as connection:
        assert connection.connection.driver_connection is dbapi_connection
        assert connection.exec_driver_sql(
            "SELECT COUNT(*) FROM pg_cursors WHERE name = %s", (cursor_name,),
        ).scalar_one() == 0


def test_executor_preserves_provenance_after_actual_byte_truncation(isolated_reader):
    marker = "한" * 750
    query = (
        f"select stage_attempt_id, '{marker}' as marker from ops.v_stage_attempt_details "
        "order by stage_attempt_id limit 500;"
    )

    result = execute_read_query(isolated_reader, query)

    assert result.truncated is True
    assert result.executed_sql == validate_sql(query)
    assert result.columns == ["stage_attempt_id", "marker"]
    assert len(result.rows) == 457
    assert result.rows == [{"stage_attempt_id": i, "marker": marker} for i in range(1, 458)]
    one_more = replace(result, rows=[*result.rows, {"stage_attempt_id": 458, "marker": marker}])
    assert measure_result_bytes(result) == 1_046_951 <= MAX_RESULT_BYTES
    assert measure_result_bytes(one_more) == 1_049_242 > MAX_RESULT_BYTES
