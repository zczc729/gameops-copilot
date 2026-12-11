"""Seed a fresh local Compose database with the 17G synthetic scenario."""

import argparse
from datetime import date, datetime, time, timedelta
import getpass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from sqlalchemy import event

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Reuse the schema checks without invoking the temporary database lifecycle.
from pytest_db_safety import (
    MASTER_TABLES,
    SAMPLE_TABLES,
    UnsafeTestDatabase,
    verify_refund_reason_constraint,
)


HOST = "127.0.0.1"
DATABASE = "gameops"
ADMIN = "gameops_admin"
PROTECTED_PORTS = {5432, 5433}
TIMEZONE = "Asia/Seoul"
START_DATE = date(2026, 9, 25)
END_DATE = date(2026, 10, 1)
BOOTSTRAP_SEED = 42
BATCH_SEED = 42
REQUIRED_INCIDENTS = [
    "stage_1_4_difficulty_spike",
    "ios_stage_1_3_crash",
    "adena_balance_issue",
]
BASELINE_17G = {
    "users": 100,
    "profiles": 100,
    "sessions_total": 2102,
    "sessions_observed": 838,
    "stage_attempts_total": 3089,
    "stage_attempts_observed": 1839,
    "payments_total": 30,
    "payments_historical": 11,
    "payments_observed": 19,
    "refunds": 2,
    "crash_events": 23,
    "cs_tickets": 14,
}
IDENTITY_SQL = """
    SELECT control.system_identifier::text, db.oid, current_database(),
           session_user, current_user, pg_get_userbyid(db.datdba),
           current_setting('server_version_num')::int, pg_is_in_recovery(),
           current_setting('TimeZone')
    FROM pg_database db CROSS JOIN pg_control_system() control
    WHERE db.datname = current_database()
"""
SUMMARY_SQL = """
    SELECT (SELECT count(*) FROM ops.users) AS users,
           (SELECT count(*) FROM simulation.user_profiles) AS profiles,
           (SELECT count(*) FROM ops.sessions) AS sessions_total,
           (SELECT count(*) FROM ops.sessions
            WHERE started_at >= %(start)s AND started_at < %(end)s) AS sessions_observed,
           (SELECT count(*) FROM ops.stage_attempts) AS stage_attempts_total,
           (SELECT count(*) FROM ops.stage_attempts
            WHERE attempted_at >= %(start)s AND attempted_at < %(end)s) AS stage_attempts_observed,
           (SELECT count(*) FROM ops.payments) AS payments_total,
           (SELECT count(*) FROM ops.payments p
            JOIN ops.historical_payment_grant_snapshots h USING (payment_id)
            WHERE p.paid_at < %(start)s AND h.analysis_start_at = %(start)s) AS payments_historical,
           (SELECT count(*) FROM ops.payments
            WHERE paid_at >= %(start)s AND paid_at < %(end)s) AS payments_observed,
           (SELECT count(*) FROM ops.refunds) AS refunds,
           (SELECT count(*) FROM ops.crash_events) AS crash_events,
           (SELECT count(*) FROM ops.cs_tickets) AS cs_tickets
"""


class EvaluationBuildError(Exception):
    """A fixed diagnostic that is safe to print without connection details."""


def reject_libpq_overrides() -> None:
    if any(key.startswith("PG") and key != "PGPASSFILE" for key in os.environ):
        raise EvaluationBuildError("PGPASSFILE 외의 PG* 환경변수를 해제하세요.")


def verify_compose_target(project: str, port: int) -> None:
    compose_file = Path(__file__).resolve().parents[1] / "compose.yaml"
    service = subprocess.run(
        ["docker", "compose", "-f", str(compose_file), "-p", project, "ps", "-q", "postgres"],
        cwd=compose_file.parent, capture_output=True, text=True, timeout=10, check=True,
    ).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{12,64}", service):
        raise EvaluationBuildError("지정한 Compose 프로젝트에서 실행 중인 postgres 서비스 하나가 필요합니다.")
    binding = subprocess.run(
        ["docker", "port", service, "5432/tcp"],
        capture_output=True, text=True, timeout=10, check=True,
    ).stdout.strip()
    if binding != f"{HOST}:{port}":
        raise EvaluationBuildError("Compose 서비스의 루프백 포트가 지정한 값과 다릅니다.")


def preflight(connection, expected_identifier: str) -> tuple:
    identity = connection.execute(IDENTITY_SQL).fetchone()
    if identity is None or identity[0] is None:
        raise EvaluationBuildError("기존 로컬 클러스터 또는 확인할 수 없는 대상입니다.")
    identifier, _, database, session_role, role, owner, version, recovery, timezone = identity
    if (identifier != expected_identifier or database != DATABASE
            or (session_role, role, owner) != (ADMIN, ADMIN, ADMIN)
            or not 160000 <= version < 170000 or recovery or timezone != TIMEZONE):
        raise EvaluationBuildError("평가 클러스터, DB, 관리자, PostgreSQL 16 또는 시간대가 일치하지 않습니다.")

    # Hold the session lock through both generation phases and the final summary.
    if not connection.execute(
        "SELECT pg_try_advisory_lock(hashtext('gameops_evaluation_build'))"
    ).fetchone()[0]:
        raise EvaluationBuildError("다른 평가 데이터 구축이 진행 중입니다.")

    with connection.cursor() as cursor:
        try:
            verify_refund_reason_constraint(cursor)
        except UnsafeTestDatabase:
            raise EvaluationBuildError("대상 DB의 환불 CHECK가 현재 schema.sql과 다릅니다.") from None

    for table in SAMPLE_TABLES + MASTER_TABLES:
        if connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None:
            raise EvaluationBuildError(f"필수 테이블이 없습니다. {table}")
        # Table names come from the fixed catalog lists above.
        populated = connection.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0]
        if table in SAMPLE_TABLES and populated:
            raise EvaluationBuildError(f"기존 생성 데이터가 있어 중단합니다. {table}")
        if table in MASTER_TABLES and not populated:
            raise EvaluationBuildError(f"필수 시드가 비어 있습니다. {table}")

    for table in ("simulation.incident_rules", "evaluation.incident_ground_truth"):
        count = connection.execute(
            f"SELECT count(*) FROM {table} WHERE incident_code = ANY(%s)",
            (REQUIRED_INCIDENTS,),
        ).fetchone()[0]
        if count != len(REQUIRED_INCIDENTS):
            raise EvaluationBuildError(f"필수 사건 시드 3종을 확인할 수 없습니다. {table}")
    return identity


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-project", required=True, help="새 로컬 Compose 프로젝트 이름")
    parser.add_argument("--port", type=int, required=True, help="별도 로컬 평가 DB의 공개 포트")
    parser.add_argument("--expected-system-identifier", required=True, help="평가 PostgreSQL 클러스터 ID")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or args.port in PROTECTED_PORTS:
        parser.error("5432와 5433을 제외한 시연 포트(1~65535)를 지정하세요.")
    identifier = args.expected_system_identifier
    if not re.fullmatch(r"[1-9][0-9]{0,19}", identifier):
        parser.error("기존 DB와 다른 평가 클러스터의 system identifier를 지정하세요.")

    phase = "사전 검사"
    writes_started = False
    try:
        if any(name in sys.modules for name in ("src.config", "src.database", "src.db_tables")):
            raise EvaluationBuildError("새 Python 프로세스에서 실행하세요. 앱 DB 모듈이 이미 로드됐습니다.")
        reject_libpq_overrides()
        verify_compose_target(args.compose_project, args.port)
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("평가 DB 관리자 비밀번호: ")
        if not password:
            raise EvaluationBuildError("평가 DB 관리자 비밀번호가 필요합니다.")

        with psycopg.connect(
            host=HOST, port=args.port, dbname=DATABASE, user=ADMIN, password=password,
            require_auth="scram-sha-256", connect_timeout=5, autocommit=True,
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
        ) as control:
            identity = preflight(control, identifier)
            os.environ.update(
                POSTGRES_HOST=HOST, POSTGRES_PORT=str(args.port), POSTGRES_DB=DATABASE,
                POSTGRES_USER=ADMIN, POSTGRES_PASSWORD=password,
            )
            from src.database import engine

            # src.config can load .env during import. Reject newly loaded PG* overrides too.
            reject_libpq_overrides()

            @event.listens_for(engine, "checkout")
            def check_connection(dbapi_connection, _record, _proxy):
                try:
                    with dbapi_connection.cursor() as cursor:
                        cursor.execute(IDENTITY_SQL)
                        if cursor.fetchone() != identity:
                            raise EvaluationBuildError("앱 연결의 평가 DB 식별값이 바뀌었습니다.")
                finally:
                    dbapi_connection.rollback()

            phase = "생성기 로드"
            from src.services.data_generation_service import (
                generate_and_save_analysis_batch,
                generate_initial_data,
            )

            phase = "Bootstrap"
            writes_started = True
            users = generate_initial_data(seed=BOOTSTRAP_SEED)
            phase = "Batch"
            generate_and_save_analysis_batch(
                users, batch_seed=BATCH_SEED, start_date=START_DATE, end_date=END_DATE,
            )

            phase = "결과 집계"
            tz = ZoneInfo(TIMEZONE)
            start = datetime.combine(START_DATE, time.min, tzinfo=tz)
            end = datetime.combine(END_DATE + timedelta(days=1), time.min, tzinfo=tz)
            with control.cursor(row_factory=dict_row) as cursor:
                cursor.execute(SUMMARY_SQL, {"start": start, "end": end})
                actual = cursor.fetchone()
            print(json.dumps({
                "target": {"host": HOST, "port": args.port, "database": DATABASE, "system_identifier": identifier},
                "runtime": {"python": sys.version.split()[0], "postgresql_version_num": identity[6], "timezone": TIMEZONE},
                "observation": {"start_inclusive": start.isoformat(), "end_exclusive": end.isoformat()},
                "actual": actual,
                "baseline_17g": BASELINE_17G,
                "matches_17g_counts": actual == BASELINE_17G,
                "baseline_note": "17G 검증 환경은 Python 3.9.12 / PostgreSQL 16.14였습니다. 실행 환경에 따라 결과가 달라질 수 있습니다.",
            }, ensure_ascii=False, indent=2))
    except KeyboardInterrupt:
        print(f"중단됨 ({phase}).", file=sys.stderr)
        if writes_started:
            print("기존 커밋이 남아 있을 수 있습니다. DB 상태를 먼저 확인하세요.", file=sys.stderr)
        return 130
    except Exception as error:
        # DB/SQLAlchemy exceptions can include SQL parameters or connection information.
        detail = str(error) if isinstance(error, EvaluationBuildError) else type(error).__name__
        print(f"실패 ({phase}) {detail}", file=sys.stderr)
        if writes_started:
            print("기존 커밋이 남아 있을 수 있습니다. DB 상태를 먼저 확인하세요.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
