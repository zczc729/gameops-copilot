"""Selection failures must happen before opening any database connection."""
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock

import pytest
from sqlalchemy.engine import URL

from pytest_db_safety import (
    UnsafeTestDatabase,
    bootstrap_database,
    check_identity,
    select_database,
    validate_endpoint,
    verify_database,
    expected_refund_reason_constraint,
    verify_refund_reason_constraint,
)

TEST_DATABASE = "gameops_test_explicit"


@pytest.mark.parametrize("dotenv", [{}, {"POSTGRES_DB": "gameops"}])
def test_unset_os_database_requests_new_disposable_database(dotenv):
    assert select_database({}, dotenv) is None


@pytest.mark.parametrize("database", ["gameops_test_crash_cs_c8f51a138b", "gameops_verify_explicit", TEST_DATABASE])
def test_explicit_test_database_takes_precedence(database):
    assert select_database({"POSTGRES_DB": database}, {"POSTGRES_DB": "gameops"}) == database
    assert select_database({}, {"POSTGRES_DB": database}) == database


@pytest.mark.parametrize("database", [
    "gameops", "postgres", "production", "", " gameops_test_x", "gameops_test_x ",
    "gameops_test_", "gameops_verify_", "gameops_test_x/other", "gameops_test_x?dbname=gameops",
    "gameops_test_한글", "gameops_test_" + "x" * 52,
])
def test_invalid_explicit_database_is_never_replaced(database):
    with pytest.raises(UnsafeTestDatabase):
        select_database({"POSTGRES_DB": database}, {"POSTGRES_DB": TEST_DATABASE})


@pytest.mark.parametrize("database", ["production", "", None])
def test_unexpected_dotenv_database_is_not_silently_replaced(database):
    with pytest.raises(UnsafeTestDatabase):
        select_database({}, {"POSTGRES_DB": database})


def _url(**overrides):
    values = dict(drivername="postgresql+psycopg", host="localhost", port=5432,
                  username="gameops_admin", database=TEST_DATABASE)
    values.update(overrides)
    return URL.create(**values)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1"])
def test_audited_local_endpoints_are_accepted(host):
    validate_endpoint(_url(host=host), {})


@pytest.mark.parametrize("overrides", [
    {"host": "production.example.com"}, {"host": "/tmp"}, {"port": 5433},
    {"username": "postgres"}, {"database": "gameops"},
    {"drivername": "postgresql+psycopg2"}, {"query": {"host": "remote"}},
])
def test_unverified_endpoint_is_rejected(overrides):
    with pytest.raises(UnsafeTestDatabase):
        validate_endpoint(_url(**overrides), {})


@pytest.mark.parametrize("key", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"])
def test_libpq_overrides_are_rejected(key):
    with pytest.raises(UnsafeTestDatabase):
        validate_endpoint(_url(), {key: "override"})


@pytest.mark.parametrize("actual", [
    None, ("gameops", 49701, "gameops_admin", "172.19.0.2/32", 5432),
    (TEST_DATABASE, 99999, "gameops_admin", "172.19.0.2/32", 5432),
    (TEST_DATABASE, 49701, "other", "172.19.0.2/32", 5432),
    (TEST_DATABASE, 49701, "gameops_admin", "remote", 5432),
])
def test_changed_connection_identity_is_blocked(actual):
    expected = (TEST_DATABASE, 49701, "gameops_admin", "172.19.0.2/32", 5432)
    with pytest.raises(UnsafeTestDatabase):
        check_identity(actual, expected)
    check_identity(expected, expected)


def test_preimported_application_modules_are_not_reloaded():
    # The outer pytest bootstrap has already loaded these modules safely.
    with pytest.raises(UnsafeTestDatabase, match="imported before"):
        bootstrap_database()


@pytest.mark.parametrize("database", ["gameops", "bad_name", ""])
def test_invalid_pytest_startup_stops_before_collecting_modules(tmp_path, database):
    marker = tmp_path / "collected"
    test_file = tmp_path / "test_never_collected.py"
    test_file.write_text("from pathlib import Path\nPath(" + repr(str(marker)) + ").touch()\n")
    project = Path(__file__).resolve().parents[1]
    env = dict(os.environ, POSTGRES_DB=database, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--confcutdir=" + str(project),
         "-c", "/dev/null", "--rootdir=" + str(project), "-p", "conftest", str(test_file)],
        cwd=str(project), env=env, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode != 0
    assert "Explicit invalid values are never replaced" in result.stderr
    assert not marker.exists()


def test_application_engine_and_server_use_selected_database():
    from src.config import settings
    from src.database import engine

    assert settings.postgres_db == os.environ["POSTGRES_DB"] == engine.url.database
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT current_database()").scalar_one() == engine.url.database


@pytest.mark.parametrize("failure, message", [
    ("wrong_database", "differs"), ("missing_schema", "schema is missing"),
    ("existing_players", "existing player/sample data"), ("missing_seed", "seed data is missing"),
    ("recovery", "PostgreSQL 16"),
])
def test_readonly_preflight_rejects_unsafe_existing_database(monkeypatch, failure, message):
    import psycopg
    from pytest_db_safety import IDENTITY_SQL

    connect = MagicMock()
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value

    def execute(sql, params=None):
        if sql == IDENTITY_SQL:
            cursor.fetchone.return_value = (
                "gameops" if failure == "wrong_database" else TEST_DATABASE,
                49701, "gameops_admin", "172.19.0.2/32", 5432,
            )
        elif "pg_is_in_recovery" in sql:
            cursor.fetchone.return_value = (failure == "recovery", 160014)
        elif "pg_get_constraintdef" in sql:
            cursor.fetchone.return_value = ("c", True, expected_refund_reason_constraint())
        elif "to_regclass" in sql:
            cursor.fetchone.return_value = (None if failure == "missing_schema" else params[0],)
        elif "SELECT EXISTS" in sql:
            master = "ops.account_levels" in sql
            cursor.fetchone.return_value = (
                (failure != "missing_seed") if master else (failure == "existing_players"),
            )
        else:
            pytest.fail("Unexpected preflight SQL: " + sql)

    cursor.execute.side_effect = execute
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(UnsafeTestDatabase, match=message):
        verify_database(_url())
    assert "default_transaction_read_only=on" in connect.call_args.kwargs["options"]
    assert all(call.args[0].lstrip().startswith("SELECT") for call in cursor.execute.call_args_list)


def test_connection_failure_never_falls_back_or_discloses_dsn(monkeypatch):
    import psycopg

    connect = MagicMock(side_effect=psycopg.OperationalError("secret DSN and password"))
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(UnsafeTestDatabase, match="No fallback") as error:
        verify_database(_url())
    connect.assert_called_once()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("definition,validated", [
    (None, True),
    ("CHECK (((reason)::text = ANY ((ARRAY['payment_error'::character varying, 'balance_complaint'::character varying])::text[])))", True),
    ("CHECK (reason IN ('payment_error', 'balance_complaint', 'purchase_regret') OR true)", True),
    ("CHECK (true)", True),
    ("current", False),
])
def test_refund_schema_drift_is_rejected_readonly(definition, validated):
    cursor = MagicMock()
    if definition == "current":
        definition = expected_refund_reason_constraint()
    cursor.fetchone.return_value = None if definition is None else ("c", validated, definition)
    with pytest.raises(UnsafeTestDatabase, match="ck_refunds_reason differs"):
        verify_refund_reason_constraint(cursor)
    assert all(call.args[0].lstrip().startswith("SELECT") for call in cursor.execute.call_args_list)


def test_refund_preflight_accepts_exact_official_constraint():
    cursor = MagicMock()
    cursor.fetchone.return_value = ("c", True, expected_refund_reason_constraint())
    verify_refund_reason_constraint(cursor)


def test_unfamiliar_official_refund_expression_fails_closed(tmp_path, monkeypatch):
    import pytest_db_safety

    schema = tmp_path / "schema.sql"
    schema.write_text("CONSTRAINT ck_refunds_reason CHECK (true)", encoding="utf-8")
    monkeypatch.setattr(pytest_db_safety, "PROJECT_SCHEMA", schema)
    with pytest.raises(UnsafeTestDatabase, match="Cannot verify"):
        expected_refund_reason_constraint()
