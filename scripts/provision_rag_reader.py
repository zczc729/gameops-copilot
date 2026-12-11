"""6-2A-4A RAG Reader 역할 준비. 기본은 읽기 전용 검사이며 비밀번호/LOGIN/HBA는 변경하지 않는다."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from typing import Optional

import psycopg

PROJECT = Path(__file__).resolve().parents[1]
ROLE_FILES = tuple(PROJECT / 'db' / 'roles' / 'rag_reader' / name for name in (
    '01_guard_and_create.sql', '02_grant_rag_view.sql', '03_configure_session.sql',
))

PLAN_SQL = """
WITH r AS (SELECT oid FROM pg_roles WHERE rolname = 'gameops_rag_reader'),
     d AS (SELECT * FROM pg_database WHERE datname = 'gameops'),
     settings AS (
         SELECT unnest(setconfig) AS value FROM pg_db_role_setting
         WHERE setrole = (SELECT oid FROM r) AND setdatabase = (SELECT oid FROM d)
     )
SELECT
    NOT EXISTS (SELECT FROM r),
    NOT (
        EXISTS (SELECT FROM d CROSS JOIN LATERAL aclexplode(datacl) a
                WHERE a.grantee = (SELECT oid FROM r) AND a.privilege_type = 'CONNECT')
        AND coalesce(has_schema_privilege((SELECT oid FROM r), 'ops', 'USAGE'), false)
        AND coalesce(has_table_privilege((SELECT oid FROM r), 'ops.v_rag_knowledge_documents', 'SELECT'), false)
    ),
    (SELECT count(*) FROM settings WHERE value IN (
        'default_transaction_read_only=on', 'statement_timeout=5s', 'lock_timeout=2s',
        'idle_in_transaction_session_timeout=15s', 'search_path=ops')) <> 5
"""


# 직접 CLI 실행에서도 프로젝트 import 경로를 명시한다. 앱 설정을 import하지 않는다.
sys.path.insert(0, str(PROJECT))
from scripts.provision_sql_reader import ProvisioningError, server_identity, validate_target


def pending_files(connection):
    """부족한 기존 정책만 번호순으로 반환한다. SQL guard가 먼저 이상 상태를 거부한다."""
    return tuple(path for path, needed in zip(ROLE_FILES, connection.execute(PLAN_SQL).fetchone()) if needed)


def provision(connection, *, apply: bool = False, expected_system_identifier: Optional[str] = None):
    """기존 인증을 보존하고 변경과 사후 검사를 한 트랜잭션으로 처리한다."""
    if apply and (not expected_system_identifier or not expected_system_identifier.isdigit()):
        raise ProvisioningError('apply_requires_cluster_identifier')
    guard = ROLE_FILES[0].read_text(encoding='utf-8')
    with connection.transaction():
        # 호출자의 기본값에 의존하지 않고 데이터 SQL보다 먼저 읽기 전용을 지정한다.
        connection.execute('SET TRANSACTION READ ONLY')
        identity = server_identity(connection, expected_system_identifier)
        connection.execute(guard)
        planned = pending_files(connection)
    if not apply:
        return {'mode': 'check', 'system_identifier': identity,
                'pending': [p.name for p in planned], 'applied': []}
    with connection.transaction():
        connection.execute('SET TRANSACTION READ WRITE')
        server_identity(connection, expected_system_identifier)
        # 실행기끼리 직렬화한다. 다른 관리자의 동시 DDL은 별도로 금지한다.
        connection.execute('SELECT pg_advisory_xact_lock(62010401)')
        missing_role = not connection.execute(
            "SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gameops_rag_reader')"
        ).fetchone()[0]
        connection.execute(guard)
        # RAG guard가 필요한 경우에만 역할을 생성한 뒤 나머지 누락 정책을 재판정한다.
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
            application_name='gameops_rag_reader_6_2a_4a', autocommit=True,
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
        if state == 'P6A01':
            print('PUBLIC ACL conflict. Review shared privileges separately before retrying.', file=sys.stderr)
        if state == 'P6A02':
            print('Default ACL conflict. Review future PUBLIC grants separately before retrying.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
