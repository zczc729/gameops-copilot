"""R1 Reader 역할 준비. 기본은 읽기 전용 검사이며 비밀번호/LOGIN/HBA는 변경하지 않는다."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from typing import Optional

import psycopg

PROJECT = Path(__file__).resolve().parents[1]
ROLE_FILES = tuple(PROJECT / 'db' / 'roles' / name for name in (
    '01_create_sql_reader_role.sql', '02_grant_ops_schema_usage.sql',
    '03_grant_analysis_views_select.sql', '04_revoke_public_temp.sql',
    '05_revoke_public_connect.sql', '06_grant_reader_connect.sql',
    '07_configure_reader_session.sql', '08_harden_function_privileges.sql',
))

# PUBLIC CONNECT에 기대어 접속 가능한 상태를 명시적 Reader CONNECT로 오인하지 않는다.
PLAN_SQL = """
WITH r AS (SELECT oid FROM pg_roles WHERE rolname = 'gameops_sql_reader'),
     d AS (SELECT * FROM pg_database WHERE datname = 'gameops'),
     a AS (SELECT oid FROM pg_roles WHERE rolname = 'gameops_admin'),
     settings AS (
         SELECT unnest(setconfig) AS value FROM pg_db_role_setting
         WHERE setrole = (SELECT oid FROM r) AND setdatabase = (SELECT oid FROM d)
     )
SELECT
    NOT EXISTS (SELECT FROM r),
    NOT coalesce(has_schema_privilege((SELECT oid FROM r), 'ops', 'USAGE'), false),
    NOT coalesce(has_table_privilege((SELECT oid FROM r), 'ops.v_user_payment_summary', 'SELECT')
        AND has_table_privilege((SELECT oid FROM r), 'ops.v_stage_attempt_details', 'SELECT')
        AND has_table_privilege((SELECT oid FROM r), 'ops.v_session_details', 'SELECT')
        AND has_table_privilege((SELECT oid FROM r), 'ops.v_user_cohort_base', 'SELECT')
        AND has_table_privilege((SELECT oid FROM r), 'ops.v_crash_event_details', 'SELECT')
        AND has_table_privilege((SELECT oid FROM r), 'ops.v_commerce_events', 'SELECT'), false),
    EXISTS (SELECT FROM d CROSS JOIN LATERAL aclexplode(coalesce(datacl, acldefault('d', datdba))) x
            WHERE x.grantee = 0 AND x.privilege_type = 'TEMPORARY'),
    EXISTS (SELECT FROM d CROSS JOIN LATERAL aclexplode(coalesce(datacl, acldefault('d', datdba))) x
            WHERE x.grantee = 0 AND x.privilege_type = 'CONNECT'),
    NOT EXISTS (SELECT FROM d CROSS JOIN LATERAL aclexplode(datacl) x
                WHERE x.grantee = (SELECT oid FROM r) AND x.privilege_type = 'CONNECT'),
    (SELECT count(*) FROM settings WHERE value IN (
        'default_transaction_read_only=on', 'statement_timeout=5s', 'lock_timeout=2s',
        'idle_in_transaction_session_timeout=15s', 'search_path=ops')) <> 5,
    EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) x
            WHERE n.nspname = 'ops' AND x.grantee = 0 AND x.privilege_type = 'EXECUTE')
    OR EXISTS (
        SELECT FROM a LEFT JOIN pg_default_acl f
          ON f.defaclrole = a.oid AND f.defaclnamespace = 0 AND f.defaclobjtype = 'f'
        CROSS JOIN LATERAL aclexplode(coalesce(f.defaclacl, acldefault('f', a.oid))) x
        WHERE x.grantee = 0 AND x.privilege_type = 'EXECUTE'
    )
"""


class ProvisioningError(RuntimeError):
    """비밀을 포함하지 않는 고정된 오류 코드."""


def validate_target(host: str, port: int, database: str, admin: str) -> None:
    """암묵적 대상 선택이나 앱 .env 재사용을 허용하지 않는다."""
    if host not in ('localhost', '127.0.0.1', '::1') or not 1 <= port <= 65535:
        raise ProvisioningError('invalid_local_endpoint')
    if database != 'gameops' or admin != 'gameops_admin':
        raise ProvisioningError('wrong_database_or_admin')


def server_identity(connection, expected: Optional[str]) -> str:
    """쓰기 전에 DB/세션 역할/소유자/버전/클러스터 식별자를 검증한다."""
    row = connection.execute("""
        SELECT current_database(), session_user, current_user, r.rolsuper,
               pg_get_userbyid(d.datdba), current_setting('server_version_num')::int,
               pg_is_in_recovery(), c.system_identifier::text
        FROM pg_database d JOIN pg_roles r ON r.rolname = session_user
        CROSS JOIN pg_control_system() c WHERE d.datname = current_database()
    """).fetchone()
    if (row is None or row[:5] != ('gameops', 'gameops_admin', 'gameops_admin', True, 'gameops_admin')
            or not 160000 <= row[5] < 170000 or row[6]):
        raise ProvisioningError('server_identity_mismatch')
    if expected is not None and row[7] != expected:
        raise ProvisioningError('cluster_identifier_mismatch')
    return row[7]


def pending_files(connection):
    """부족한 기존 정책만 번호순으로 반환한다. SQL guard가 먼저 이상 상태를 거부한다."""
    return tuple(path for path, needed in zip(ROLE_FILES, connection.execute(PLAN_SQL).fetchone()) if needed)


def check_active_rag_reader(connection):
    if connection.execute("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader' AND rolcanlogin)").fetchone()[0] is True:
        from scripts import provision_rag_reader
        connection.execute(provision_rag_reader.ROLE_FILES[0].read_text(encoding='utf-8'))
        if provision_rag_reader.pending_files(connection):
            raise ProvisioningError('active_rag_policies_incomplete')


def provision(connection, *, apply: bool = False, expected_system_identifier: Optional[str] = None):
    """기존 인증을 보존하고 변경과 사후 검사를 한 트랜잭션으로 처리한다."""
    if apply and (not expected_system_identifier or not expected_system_identifier.isdigit()):
        raise ProvisioningError('apply_requires_cluster_identifier')
    guard = ROLE_FILES[0].read_text(encoding='utf-8')
    with connection.transaction():
        # 호출자의 기본값에 의존하지 않고 데이터 SQL보다 먼저 읽기 전용을 지정한다.
        connection.execute('SET TRANSACTION READ ONLY')
        identity = server_identity(connection, expected_system_identifier)
        check_active_rag_reader(connection)
        connection.execute(guard)
        planned = pending_files(connection)
    if not apply:
        return {'mode': 'check', 'system_identifier': identity,
                'pending': [p.name for p in planned], 'applied': []}
    with connection.transaction():
        connection.execute('SET TRANSACTION READ WRITE')
        server_identity(connection, expected_system_identifier)
        # 실행기끼리 직렬화한다. 다른 관리자의 동시 DDL은 별도로 금지한다.
        connection.execute('SELECT pg_advisory_xact_lock(61010701)')
        missing_role = not connection.execute(
            "SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gameops_sql_reader')"
        ).fetchone()[0]
        check_active_rag_reader(connection)
        connection.execute(guard)
        # 01 guard가 필요한 경우에만 역할을 생성한 뒤 나머지 누락 정책을 재판정한다.
        applied = [ROLE_FILES[0].name] if missing_role else []
        for path in pending_files(connection):
            connection.execute(path.read_text(encoding='utf-8'))
            applied.append(path.name)
        connection.execute(guard)
        if pending_files(connection):
            raise ProvisioningError('postcondition_failed')
    return {'mode': 'apply', 'system_identifier': identity, 'pending': [], 'applied': applied}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--database', required=True)
    parser.add_argument('--admin', required=True)
    parser.add_argument('--expected-system-identifier')
    parser.add_argument('--apply', action='store_true', help='검사 결과의 클러스터 식별자를 명시해 적용')
    args = parser.parse_args(argv)
    try:
        validate_target(args.host, args.port, args.database, args.admin)
        if args.apply and (not args.expected_system_identifier or not args.expected_system_identifier.isdigit()):
            raise ProvisioningError('apply_requires_cluster_identifier')
        # .env는 읽지 않는다. libpq 서비스/옵션/인증 환경변수에 의한 암묵적 대체도 거부한다.
        if any(k.startswith('PG') and k != 'PGPASSFILE' for k in os.environ):
            raise ProvisioningError('unexpected_libpq_environment')
        password = None if os.environ.get('PGPASSFILE') else getpass.getpass('관리자 비밀번호: ')
        if password is not None and not password:
            raise ProvisioningError('empty_admin_password')
        with psycopg.connect(
            host=args.host, port=args.port, dbname=args.database, user=args.admin,
            password=password, require_auth='scram-sha-256', connect_timeout=5,
            options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=2000',
            application_name='gameops_reader_r1', autocommit=True,
        ) as connection:
            result = provision(connection, apply=args.apply,
                               expected_system_identifier=args.expected_system_identifier)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ProvisioningError as error:
        print('STOP: ' + str(error), file=sys.stderr)
    except Exception as error:
        # DSN, SQL 본문, driver 예외의 message/detail/context는 출력하지 않는다.
        state = getattr(error, 'sqlstate', None)
        print('STOP: ' + type(error).__name__ + ((' SQLSTATE=' + state) if state else ''), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
