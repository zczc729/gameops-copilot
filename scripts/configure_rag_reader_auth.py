"""6-2A-4E RAG Reader 인증. 기본 검사, 명시적 HBA/비밀번호 준비/LOGIN/복구."""
import argparse
from contextlib import contextmanager
import getpass
import json
import os
from pathlib import Path
import sys
import uuid
import warnings

import psycopg
from psycopg import sql

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from scripts import configure_reader_auth as r2
from scripts import provision_rag_reader as rag

TEMPLATE = PROJECT / 'db/auth/pg_hba.conf.6-2A-4E.proposed'
ROLE = 'gameops_rag_reader'


@contextmanager
def operation_lock(connection):
    # 기존 R1/R2와 RAG 프로비저닝의 lock을 같은 순서로 취득한다.
    with r2.operation_lock(connection):
        if not connection.execute('SELECT pg_try_advisory_lock(62010401)').fetchone()[0]:
            raise r2.AuthError('rag_provisioning_busy')
        try:
            yield
        finally:
            if not connection.closed:
                try:
                    connection.execute('SELECT pg_advisory_unlock(62010401)')
                except psycopg.Error:
                    pass


def state(connection, expected=None):
    sql_status = r2.state(connection, expected)
    result = rag.provision(connection, expected_system_identifier=expected)
    if result['pending']:
        raise r2.AuthError('rag_policies_incomplete')
    row = connection.execute("""SELECT rolcanlogin, rolpassword IS NOT NULL,
        coalesce(rolpassword LIKE 'SCRAM-SHA-256$%',false)
        FROM pg_authid WHERE rolname='gameops_rag_reader'""").fetchone()
    return dict(system_identifier=result['system_identifier'], login=row[0],
                password_present=row[1], password_scram=row[2],
                sql_reader_ready=sql_status['login'] and sql_status['password_scram'],
                hba_disk_matches=r2.disk_rules(connection) == r2.EXPECTED_RAG)


def require_hba(connection):
    if r2.disk_rules(connection, True) != r2.EXPECTED_RAG:
        raise r2.AuthError('rag_hba_required')


def denied_connections(connect, password):
    for database in ('postgres', 'template1'):
        r2.denied_probe(connect, database, ROLE, password, 'hba')
    # Physical replication uses a separate HBA database match.
    try:
        with connect(database='replication', user=ROLE, password=password, replication='true'):
            pass
    except psycopg.OperationalError as error:
        if 'pg_hba.conf rejects replication connection' not in str(error):
            raise r2.AuthError('unexpected_replication_failure') from None
    else:
        raise r2.AuthError('unexpected_replication_allowed')


def verify_reader(connect, password):
    with connect(user=ROLE, password=password) as reader:
        row = reader.execute("""SELECT current_database(),current_user,
            current_setting('default_transaction_read_only'),current_setting('transaction_read_only'),
            current_setting('statement_timeout'),current_setting('lock_timeout'),
            current_setting('idle_in_transaction_session_timeout'),current_setting('search_path')""").fetchone()
        if row != ('gameops', ROLE, 'on', 'on', '5s', '2s', '15s', 'ops'):
            raise r2.AuthError('rag_session_defaults')
        reader.execute('SELECT 1 FROM ops.v_rag_knowledge_documents LIMIT 1')
    r2.denied_probe(connect, 'gameops', ROLE, uuid.uuid4().hex, 'password')
    denied_connections(connect, password)
    r2.denied_probe(connect, 'gameops', 'gameops_admin', password, 'password')


def verify_sql_reader(connect, password):
    if not password:
        raise r2.AuthError('sql_reader_password_required')
    r2.verify_reader(connect, password)


def apply_hba(connection, files, connect, sql_password, rag_password=None, event=None):
    with operation_lock(connection):
        status = state(connection, files.identifier)
        if not status['sql_reader_ready']:
            raise r2.AuthError('sql_reader_auth_required')
        if status['login'] and not rag_password:
            raise r2.AuthError('existing_rag_login_requires_verification')
        verify_sql_reader(connect, sql_password)

        def verify_existing():
            verify_sql_reader(connect, sql_password)
            if status['login']:
                verify_reader(connect, rag_password)

        return r2.install_hba(connection, files, connect, TEMPLATE.read_bytes(), r2.EXPECTED_RAG,
                              r2.SUPPORTED, verify_existing, event)


def prepare_password(connection, identifier, password):
    """클라이언트 SCRAM 변환 후 verifier만 전송한다. 실패는 전체 rollback한다."""
    if not identifier or not identifier.isdigit():
        raise r2.AuthError('mutation_requires_cluster_identifier')
    if not password:
        raise r2.AuthError('empty_rag_password')
    if '\x00' in password:
        raise r2.AuthError('invalid_password_nul')
    with operation_lock(connection), connection.transaction():
        connection.execute('SET TRANSACTION READ WRITE')
        connection.execute("SET LOCAL password_encryption='scram-sha-256'")
        status = state(connection, identifier)
        require_hba(connection)
        if status['login'] or status['password_present']:
            raise r2.AuthError('password_requires_new_nologin_role')
        # 비밀을 포함한 문장을 보내기 전에 core PostgreSQL SQL/parameter 로깅을 끈다.
        # LOCAL 설정은 transaction 종료 시 원복된다.
        for setting in (
            "log_min_messages='panic'", "client_min_messages='error'",
            "log_statement='none'", "log_duration=off", "log_min_duration_statement=-1",
            "log_min_duration_sample=-1", "log_transaction_sample_rate=0",
            "log_min_error_statement='panic'", "log_parameter_max_length=0",
            "log_parameter_max_length_on_error=0",
        ):
            connection.execute('SET LOCAL ' + setting)
        # 서버 감사 확장이 있는 환경에서는 해당 감사 정책을 별도로 검토한다.
        if connection.execute("SELECT EXISTS (SELECT FROM pg_settings WHERE name='pgaudit.log')").fetchone()[0]:
            connection.execute("SET LOCAL pgaudit.log='none'")
        verifier = connection.pgconn.encrypt_password(password.encode(), ROLE.encode(), b'scram-sha-256')
        connection.execute(sql.SQL('ALTER ROLE gameops_rag_reader PASSWORD {}').format(
            sql.Literal(verifier.decode())))
        prepared = state(connection, identifier)
        if prepared['login'] or not prepared['password_scram']:
            raise r2.AuthError('password_postcondition_failed')
    return dict(password_changed=True, login_changed=False)


def activate_login(connection, connect, identifier, password, sql_password):
    if not identifier or not identifier.isdigit():
        raise r2.AuthError('mutation_requires_cluster_identifier')
    with operation_lock(connection):
        status = state(connection, identifier)
        require_hba(connection)
        if not status['sql_reader_ready'] or not status['password_scram']:
            raise r2.AuthError('scram_preparation_required')
        r2.verify_admin(connect, identifier)
        verify_sql_reader(connect, sql_password)
        denied_connections(connect, password)
        r2.denied_probe(connect, 'gameops', 'gameops_admin', password, 'password')
        if status['login']:
            try:
                verify_reader(connect, password)
            except Exception:
                raise r2.AuthError('existing_rag_verification_failed', login_changed=False,
                                   password_changed=False) from None
            return dict(login_changed=False, password_changed=False)
        try:
            with connection.transaction():
                connection.execute('SET TRANSACTION READ WRITE')
                rag.server_identity(connection, identifier)
                connection.execute(rag.ROLE_FILES[0].read_text())
                if rag.pending_files(connection):
                    raise r2.AuthError('rag_policies_incomplete')
                connection.execute('ALTER ROLE gameops_rag_reader LOGIN')
            verify_reader(connect, password)
            verify_sql_reader(connect, sql_password)
        except BaseException as error:
            restored = False

            def disable(control):
                with control.transaction():
                    control.execute('SET TRANSACTION READ WRITE')
                    rag.server_identity(control, identifier)
                    control.execute('ALTER ROLE gameops_rag_reader NOLOGIN')

            try:
                disable(connection)
                restored = True
            except BaseException:
                try:
                    with connect() as recovery:
                        disable(recovery)
                    restored = True
                except BaseException:
                    pass
            raise r2.AuthError('rag_login_activation_failed', failure_type=type(error).__name__,
                               reader_nologin_restored=restored, password_changed=False) from None
        return dict(login_changed=True, password_changed=False)


def hidden_input(prompt):
    # 제어 터미널이 없을 때 getpass가 평문 입력으로 fallback하지 않도록 한다.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('host', 'database', 'admin'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--expected-system-identifier')
    parser.add_argument('--container')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--apply-hba', action='store_true')
    actions.add_argument('--prepare-password', action='store_true')
    actions.add_argument('--activate-login', action='store_true')
    actions.add_argument('--restore-backup')
    parser.add_argument('--backup-sha256')
    args = parser.parse_args(argv)
    try:
        rag.validate_target(args.host, args.port, args.database, args.admin)
        mutation = args.apply_hba or args.prepare_password or args.activate_login or args.restore_backup
        if mutation and (not args.expected_system_identifier or not args.expected_system_identifier.isdigit()):
            raise r2.AuthError('mutation_requires_cluster_identifier')
        if any(k.startswith('PG') and k != 'PGPASSFILE' for k in os.environ):
            raise r2.AuthError('unexpected_libpq_environment')
        if (args.apply_hba or args.restore_backup) and not args.container:
            raise r2.AuthError('container_required')
        admin_password = None if os.environ.get('PGPASSFILE') else hidden_input('관리자 비밀번호: ')
        if admin_password == '':
            raise r2.AuthError('empty_admin_password')

        def connect(database='gameops', user='gameops_admin', password=None, **kwargs):
            return psycopg.connect(host=args.host, port=args.port, dbname=database, user=user,
                password=admin_password if password is None else password,
                require_auth='scram-sha-256', connect_timeout=5, autocommit=True,
                options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=2000'
                        if user == 'gameops_admin' else '',
                application_name='gameops_rag_reader_6_2a_4e', **kwargs)

        if args.restore_backup:
            files = r2.DockerHba(args.container, args.expected_system_identifier)
            # SQL이 차단된 장애에서도 OS 복원 경로를 사용할 수 있다.
            files.restore(args.restore_backup, args.backup_sha256 or '')
            files.reload_os()
            try:
                r2.wait_admin(connect, files.identifier)
            except Exception:
                raise r2.AuthError('backup_restored_but_admin_unverified', hba_restored=True) from None
            result = dict(hba_restored=True, admin_reconnected=True, login_changed=False)
        else:
            with connect() as control:
                status = state(control, args.expected_system_identifier)
                result = status
                if args.apply_hba:
                    sql_password = hidden_input('기존 SQL Reader 비밀번호: ')
                    password = hidden_input('기존 RAG Reader 비밀번호: ') if status['login'] else None
                    result = apply_hba(control, r2.DockerHba(args.container, status['system_identifier']),
                        connect, sql_password, password,
                        event=lambda record: print(json.dumps(record), file=sys.stderr, flush=True))
                elif args.prepare_password:
                    if status['login'] or status['password_present']:
                        raise r2.AuthError('password_requires_new_nologin_role')
                    password = hidden_input('신규 RAG Reader 비밀번호: ')
                    if password != hidden_input('신규 RAG Reader 비밀번호 확인: '):
                        raise r2.AuthError('password_confirmation_mismatch')
                    result = prepare_password(control, status['system_identifier'], password)
                elif args.activate_login:
                    sql_password = hidden_input('기존 SQL Reader 비밀번호: ')
                    password = hidden_input('RAG Reader 비밀번호 (기존 값 확인): ')
                    if not password:
                        raise r2.AuthError('empty_rag_password')
                    result = activate_login(control, connect, status['system_identifier'], password, sql_password)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except r2.AuthError as error:
        print(json.dumps(error.report, ensure_ascii=False), file=sys.stderr)
    except rag.ProvisioningError as error:
        print(json.dumps(dict(error=str(error))), file=sys.stderr)
    except Exception as error:
        print(json.dumps(dict(error=type(error).__name__, sqlstate=getattr(error, 'sqlstate', None))), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
