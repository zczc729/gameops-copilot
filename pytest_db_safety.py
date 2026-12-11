"""Pytest-only bootstrap. Never import this module from application code."""
from contextlib import ExitStack
import os
from pathlib import Path
import re
import sys
from typing import Mapping, Optional

from dotenv import dotenv_values, load_dotenv


PROJECT_ENV = Path(__file__).resolve().parent / ".env"
PROJECT_SCHEMA = PROJECT_ENV.parent / "db" / "schema.sql"
TEST_DB_NAME = re.compile(r"gameops_(?:test|verify)_[a-z0-9_]+", re.ASCII)
SAMPLE_TABLES = (
    "ops.users", "ops.sessions", "ops.user_characters", "ops.user_resources",
    "ops.resource_transactions", "ops.growth_events", "ops.gacha_pulls",
    "ops.daily_mission_events", "ops.stage_attempts", "ops.stage_party_members",
    "ops.crash_events", "ops.cs_tickets", "ops.payments", "ops.refunds",
    "ops.historical_payment_grant_snapshots",
    "simulation.user_profiles",
)
MASTER_TABLES = (
    "ops.account_levels", "ops.characters", "ops.game_versions", "ops.stages",
    "ops.products", "simulation.incident_rules",
)
IDENTITY_SQL = """
    SELECT current_database(), oid::bigint, current_user,
           inet_server_addr()::text, inet_server_port()
    FROM pg_database WHERE datname = current_database()
"""


class UnsafeTestDatabase(RuntimeError):
    """Stop collection before any application or fixture SQL can run."""


def validate_database_name(database: str) -> str:
    """허용된 격리 DB 이름만 반환한다. 잘못된 이름은 접속 없이 거부한다."""
    if len(database) > 63 or TEST_DB_NAME.fullmatch(database) is None:
        raise UnsafeTestDatabase(
            "POSTGRES_DB must be an isolated gameops_test_* or gameops_verify_* "
            "database (lowercase letters, digits and underscores; max 63 characters). "
            "Explicit invalid values are never replaced."
        )
    return database


def select_database(environ: Mapping[str, str], dotenv: Mapping[str, str]) -> Optional[str]:
    """Return an explicit isolated DB, or None to request a new disposable DB."""
    # OS presence matters: even an explicitly empty value must fail closed.
    if "POSTGRES_DB" in environ:
        return validate_database_name(environ["POSTGRES_DB"])
    configured = dotenv.get("POSTGRES_DB")
    # A previously verified database can become stale as schema.sql evolves.
    # Never silently reuse a historical database when no test DB was selected.
    if "POSTGRES_DB" not in dotenv or configured == "gameops":
        return None
    return validate_database_name(configured or "")


def expected_refund_reason_constraint() -> str:
    """Return PostgreSQL 16's canonical CHECK from the official simple IN list.

    Fail closed if the source expression changes shape; do not approximate an
    unfamiliar CHECK or merely search for reason names in a broader expression.
    """
    source = PROJECT_SCHEMA.read_text(encoding="utf-8")
    match = re.search(
        r"\bCONSTRAINT\s+ck_refunds_reason\s+CHECK\s*\(reason\s+IN\s*\(([^)]+)\)\)",
        source,
    )
    if match is None or re.fullmatch(
        r"\s*'[a-z_]+'(?:\s*,\s*'[a-z_]+')*\s*", match.group(1)
    ) is None:
        raise UnsafeTestDatabase("Cannot verify ck_refunds_reason against db/schema.sql.")
    reasons = re.findall(r"'[a-z_]+'", match.group(1))
    elements = ", ".join(reason + "::character varying" for reason in reasons)
    return "CHECK (((reason)::text = ANY ((ARRAY[" + elements + "])::text[])))"


def verify_refund_reason_constraint(cursor) -> None:
    cursor.execute("""
        SELECT contype, convalidated, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE conrelid = to_regclass('ops.refunds') AND conname = 'ck_refunds_reason'
    """)
    if cursor.fetchone() != ("c", True, expected_refund_reason_constraint()):
        raise UnsafeTestDatabase(
            "ck_refunds_reason differs from db/schema.sql or is not validated. "
            "Prepare a new isolated DB with the official schema and seeds; "
            "pytest will not repair an existing DB."
        )


def validate_endpoint(url, environ: Mapping[str, str]) -> None:
    """감사한 로컬 endpoint와 libpq 옵션인지 검사한다. DB 접속/설정 변경은 없다."""
    validate_database_name(url.database or "")
    # This is the local endpoint audited for this project. A remote/alternate
    # endpoint requires a separate audit, even when its database has a test prefix.
    if (url.drivername != "postgresql+psycopg"
            or url.host not in ("localhost", "127.0.0.1", "::1")
            or url.port != 5432 or url.username != "gameops_admin" or url.query):
        raise UnsafeTestDatabase(
            "Pytest permits only the audited local PostgreSQL endpoint: "
            "localhost/127.0.0.1/::1:5432, user gameops_admin."
        )
    if any(environ.get(key) for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")):
        raise UnsafeTestDatabase("Remove libpq endpoint/options overrides before running pytest.")


def verify_database(url):
    """Read-only audit; never create, seed, clear or repair a database."""
    try:
        import psycopg
    except ImportError:
        raise UnsafeTestDatabase(
            "The active Python environment has no psycopg driver. "
            "Activate the project's gameops virtualenv before running python -m pytest."
        ) from None

    try:
        with psycopg.connect(
            host=url.host, port=url.port, user=url.username, password=url.password,
            dbname=url.database, connect_timeout=5,
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(IDENTITY_SQL)
                identity = cursor.fetchone()
                if (identity is None or identity[0] != url.database
                        or identity[2] != url.username or identity[4] != url.port):
                    raise UnsafeTestDatabase("Actual PostgreSQL database/user/port differs from the selected target.")
                cursor.execute("SELECT pg_is_in_recovery(), current_setting('server_version_num')::int")
                recovery, version = cursor.fetchone()
                if recovery or not 160000 <= version < 170000:
                    raise UnsafeTestDatabase("Tests require the audited writable PostgreSQL 16 server.")
                verify_refund_reason_constraint(cursor)
                for table in SAMPLE_TABLES + MASTER_TABLES:
                    cursor.execute("SELECT to_regclass(%s)", (table,))
                    if cursor.fetchone()[0] is None:
                        raise UnsafeTestDatabase("Required test schema is missing: " + table)
                    # Table identifiers are fixed constants, never user input.
                    cursor.execute("SELECT EXISTS (SELECT 1 FROM " + table + ")")
                    populated = cursor.fetchone()[0]
                    if table in SAMPLE_TABLES and populated:
                        raise UnsafeTestDatabase(
                            "Test DB contains existing player/sample data in " + table
                            + "; refusing to modify it. Inspect it manually; pytest will not clean it."
                        )
                    if table in MASTER_TABLES and not populated:
                        raise UnsafeTestDatabase("Required test seed data is missing: " + table)
                return identity
    except psycopg.Error as error:
        # Connection exceptions may contain credentials/DSNs; report only their type.
        raise UnsafeTestDatabase(
            "Read-only test DB verification failed for " + url.database
            + " (" + type(error).__name__ + "). Check existence, credentials, schema "
            "and local PostgreSQL access. No fallback, creation or cleanup was attempted."
        ) from None


def check_identity(actual, expected) -> None:
    """서버에서 읽은 DB 식별값이 사전 검증값과 다르면 UnsafeTestDatabase로 중단한다."""
    if actual != expected:
        raise UnsafeTestDatabase("PostgreSQL connection identity changed; refusing test SQL.")


def bootstrap_database(cleanup=None):
    """앱 import 전에 격리 DB를 선택·검증하고 모든 engine checkout에 식별 검사를 건다.

    OS의 POSTGRES_DB와 dotenv를 설정한 뒤 읽기 전용 사전 검증을 수행한다.
    앱 DB 모듈이 이미 import됐거나 endpoint/데이터가 부적합하면 중단한다.
    미선택 시 cleanup ExitStack 소유의 새 DB만 생성한다. 명시적 DB는 읽기 전용으로
    검증하고 자동 생성/수리/삭제하지 않는다. 테스트 프로세스를 재실행하지 않는다.
    """
    # A plugin may import application settings even before initial conftest loading.
    # Do not reload modules or replace an engine that repositories may already hold.
    if any(name in sys.modules for name in ("src.config", "src.database", "src.db_tables")):
        raise UnsafeTestDatabase(
            "Application DB modules were imported before pytest DB bootstrap. "
            "Disable the importing plugin/startup code and restart pytest."
        )
    database = select_database(os.environ, dotenv_values(PROJECT_ENV))
    automatic = database is None
    if database is None:
        if cleanup is None:
            raise UnsafeTestDatabase("Automatic database bootstrap requires a managed cleanup stack.")
        try:
            from isolated_test_database import TemporaryDatabase
        except ImportError:
            raise UnsafeTestDatabase("Activate the project's gameops virtualenv; PostgreSQL test dependencies are missing.") from None
        database = cleanup.enter_context(TemporaryDatabase()).database
    previous_database = os.environ.get("POSTGRES_DB")

    def restore_database_environment():
        if previous_database is None:
            os.environ.pop("POSTGRES_DB", None)
        else:
            os.environ["POSTGRES_DB"] = previous_database

    if cleanup is not None:
        cleanup.callback(restore_database_environment)
    os.environ["POSTGRES_DB"] = database
    load_dotenv(PROJECT_ENV, override=False)

    from src.config import settings

    url = settings.database_url
    validate_endpoint(url, os.environ)
    identity = verify_database(url)

    # Only now create the application engine. db_tables reflection comes later,
    # during collection. Guard every checkout, including newly opened connections.
    from sqlalchemy import event
    from src.database import engine

    if cleanup is not None:
        cleanup.callback(engine.dispose)

    owned_connections = {}

    def close_owned_connections():
        # dispose() alone only closes idle pool entries. Collection failures can
        # leave an engine connection checked out in a module global. Close those
        # too, but only for this invocation's automatically created database.
        with ExitStack() as connections:
            for dbapi_connection in owned_connections.values():
                connections.callback(dbapi_connection.close)

    @event.listens_for(engine, "checkout")
    def guard_connection(dbapi_connection, connection_record, connection_proxy):
        if automatic:
            owned_connections[id(dbapi_connection)] = dbapi_connection
        try:
            with dbapi_connection.cursor() as cursor:
                cursor.execute(IDENTITY_SQL)
                check_identity(cursor.fetchone(), identity)
        finally:
            dbapi_connection.rollback()

    if cleanup is not None:
        cleanup.callback(close_owned_connections)
        cleanup.callback(event.remove, engine, "checkout", guard_connection)

    with engine.connect() as connection:
        actual = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        if actual != database:
            raise UnsafeTestDatabase("Application engine selected a different database.")
    return database
