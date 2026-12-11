"""6-1G-R2: 읽기 전용 인증 검사, Docker HBA 적용/복구, 최종 LOGIN 활성화.

Reader 비밀번호는 이 도구로 설정하거나 회전하지 않는다. Runbook의 psql \\password를 사용한다.
"""
import argparse
from contextlib import contextmanager
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

import psycopg

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from scripts import provision_sql_reader as r1

HBA = '/var/lib/postgresql/data/pg_hba.conf'
PGDATA = '/var/lib/postgresql/data'
TEMPLATE = PROJECT / 'db/auth/pg_hba.conf.6-1B-8B.proposed'
# 순서까지 계약이다. 네트워크 allowlist가 아닌 역할/DB별 인증 정책이다.
EXPECTED = (
    ('local', ('gameops',), ('gameops_sql_reader',), None, 'scram-sha-256'),
    ('local', ('all',), ('gameops_sql_reader',), None, 'reject'),
    ('host', ('gameops',), ('gameops_sql_reader',), 'all', 'scram-sha-256'),
    ('host', ('all',), ('gameops_sql_reader',), 'all', 'reject'),
    ('local', ('all',), ('gameops_admin',), None, 'scram-sha-256'),
    ('host', ('all',), ('gameops_admin',), 'all', 'scram-sha-256'),
    ('local', ('replication',), ('all',), None, 'reject'),
    ('host', ('replication',), ('all',), 'all', 'reject'),
    ('local', ('all',), ('all',), None, 'reject'),
    ('host', ('all',), ('all',), 'all', 'reject'),
)
# RAG 규칙은 기존 SQL Reader 4개 규칙 뒤에 삽입한다.
RAG_RULES = (
    ('local', ('gameops',), ('gameops_rag_reader',), None, 'scram-sha-256'),
    ('local', ('all',), ('gameops_rag_reader',), None, 'reject'),
    ('host', ('gameops',), ('gameops_rag_reader',), 'all', 'scram-sha-256'),
    ('host', ('all',), ('gameops_rag_reader',), 'all', 'reject'),
)
EXPECTED_RAG = EXPECTED[:4] + RAG_RULES + EXPECTED[4:]
SUPPORTED = (EXPECTED, EXPECTED_RAG)
INITIAL = (
    ('local', ('all',), ('all',), None, 'trust'),
    ('host', ('all',), ('all',), '127.0.0.1', 'trust'),
    ('host', ('all',), ('all',), '::1', 'trust'),
    ('local', ('replication',), ('all',), None, 'trust'),
    ('host', ('replication',), ('all',), '127.0.0.1', 'trust'),
    ('host', ('replication',), ('all',), '::1', 'trust'),
    ('host', ('all',), ('all',), 'all', 'scram-sha-256'),
)


class AuthError(RuntimeError):
    """오류 코드와 비밀 없는 변경/복구 결과만 전달한다."""
    def __init__(self, code, **report):
        super().__init__(code)
        self.report = dict(error=code, **report)


def canonical_source(data, expected=EXPECTED):
    """지정된 정책의 단순 규칙만 허용하며 include/옵션/순서 차이를 거부한다."""
    rows = []
    for line in data.decode('utf-8').splitlines():
        fields = line.split('#', 1)[0].split()
        if not fields:
            continue
        if fields[0] == 'local' and len(fields) == 4:
            rows.append((fields[0], (fields[1],), (fields[2],), None, fields[3]))
        elif fields[0] == 'host' and len(fields) == 5:
            rows.append((fields[0], (fields[1],), (fields[2],), fields[3], fields[4]))
        else:
            raise AuthError('candidate_syntax_or_options')
    if tuple(rows) != expected:
        raise AuthError('candidate_order_or_policy')


def disk_rules(connection, require_target=False):
    rows = connection.execute("""
        SELECT file_name,type,database,user_name,address,auth_method,error,options,netmask
        FROM pg_hba_file_rules ORDER BY rule_number NULLS LAST,line_number
    """).fetchall()
    if not rows or any(row[0] != HBA or row[6] is not None or row[7] for row in rows):
        raise AuthError('hba_parse_include_or_options')
    masks = {'127.0.0.1': '255.255.255.255', '::1': 'ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'}
    if any(row[8] != masks.get(row[4]) for row in rows):
        raise AuthError('unsupported_hba_netmask')
    result = tuple((r[1], tuple(r[2]), tuple(r[3]), r[4], r[5]) for r in rows)
    if require_target and result not in SUPPORTED:
        raise AuthError('hba_order_or_policy')
    return result


def state(connection, expected=None):
    result = r1.provision(connection, expected_system_identifier=expected)
    if result['pending']:
        raise AuthError('r1_policies_incomplete')
    row = connection.execute("""
        SELECT rolcanlogin, rolpassword IS NOT NULL,
               coalesce(rolpassword LIKE 'SCRAM-SHA-256$%',false)
        FROM pg_authid WHERE rolname='gameops_sql_reader'
    """).fetchone()
    if row is None:
        raise AuthError('reader_missing')
    return dict(system_identifier=result['system_identifier'], login=row[0],
                password_present=row[1], password_scram=row[2],
                hba_disk_matches=disk_rules(connection) in SUPPORTED)


def denied_probe(connect, database, user, password, expected_reason):
    """접속 단계 libpq 예외는 SQLSTATE가 없을 수 있어 서버의 알려진 거부 문구만 분류한다."""
    try:
        with connect(database=database, user=user, password=password):
            pass
    except psycopg.OperationalError as error:
        # 원문은 메모리에서만 비교한다. DSN/호스트/DB를 포함할 수 있어 출력하지 않는다.
        message = str(error)
        phrase = {'password': 'password authentication failed',
                  'hba': 'pg_hba.conf rejects connection'}[expected_reason]
        if phrase in message:
            return
        raise AuthError('unexpected_connection_failure') from None
    raise AuthError('unexpected_connection_allowed')


def verify_admin(connect, identifier):
    for database in ('gameops', 'postgres'):
        with connect(database=database) as fresh:
            row = fresh.execute("SELECT current_database(),current_user,system_identifier::text FROM pg_control_system()").fetchone()
            if row != (database, 'gameops_admin', identifier):
                raise AuthError('fresh_admin_identity')


def verify_reader(connect, password):
    with connect(user='gameops_sql_reader', password=password) as reader:
        row = reader.execute("""SELECT current_database(),current_user,
            current_setting('default_transaction_read_only'),current_setting('transaction_read_only'),
            current_setting('statement_timeout'),current_setting('lock_timeout'),
            current_setting('idle_in_transaction_session_timeout'),current_setting('search_path')""").fetchone()
        if row != ('gameops','gameops_sql_reader','on','on','5s','2s','15s','ops'):
            raise AuthError('reader_session_defaults')
        for view in (
            'v_user_payment_summary', 'v_stage_attempt_details', 'v_session_details',
            'v_user_cohort_base', 'v_crash_event_details', 'v_commerce_events',
        ):
            reader.execute('SELECT 1 FROM ops.' + view + ' LIMIT 0')
    denied_probe(connect, 'gameops', 'gameops_sql_reader', uuid.uuid4().hex, 'password')
    for database in ('postgres', 'template1'):
        denied_probe(connect, database, 'gameops_sql_reader', password, 'hba')
    # Reader 비밀이 관리자 인증에도 사용되는 동일 비밀번호를 거부한다.
    denied_probe(connect, 'gameops', 'gameops_admin', password, 'password')


class DockerHba:
    """기존 PG16 Docker 경로만 지원하는 작은 파일 어댑터. 이름을 ID로 고정한다."""
    def __init__(self, container, identifier):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', container):
            raise AuthError('invalid_container')
        self.container = container
        self.identifier = identifier
        resolved = self.command('inspect', '--format', '{{.Id}}', container).decode().strip()
        if not re.fullmatch(r'[a-f0-9]{64}', resolved):
            raise AuthError('invalid_container_id')
        self.container = resolved
        self.verify_identity()

    @staticmethod
    def command(*args, data=None):
        try:
            result = subprocess.run(['docker', *args], input=data, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            raise AuthError('docker_unavailable_or_timeout') from None
        if result.returncode:
            raise AuthError('docker_operation_failed')
        return result.stdout

    def exec(self, *args, data=None):
        return self.command('exec', '-i', '--user', 'postgres', '-e', 'LC_ALL=C', self.container, *args, data=data)

    def verify_identity(self):
        output = self.exec('pg_controldata', PGDATA).decode()
        match = re.search(r'Database system identifier:\s*(\d+)', output)
        if not match or match[1] != self.identifier:
            raise AuthError('container_cluster_mismatch')

    def verify_paths(self, connection):
        if (connection.execute('SHOW hba_file').fetchone()[0] != HBA
                or connection.execute('SHOW data_directory').fetchone()[0] != PGDATA):
            raise AuthError('unsupported_postgres_paths')
        self.verify_identity()

    def read(self):
        return self.exec('sh', '-eu', '-c', '''
            test -f "$1"; test ! -L "$1"
            test "$(stat -c '%u:%g:%a:%h' "$1")" = "$(id -u):$(id -g):600:1"
            cat "$1"
        ''', 'sh', HBA)

    def backup(self, digest):
        path = HBA + '.r2.' + uuid.uuid4().hex + '.backup'
        self.exec('sh', '-eu', '-c', '''
            test ! -e "$2"
            test ! -e "$2.json"
            test "$(sha256sum "$1" | cut -d ' ' -f 1)" = "$3"
            cp -p "$1" "$2"
            cmp -s "$1" "$2"
            umask 077
            printf '{"system_identifier":"%s","backup":"%s","sha256":"%s"}\n' "$4" "$2" "$3" > "$2.json"
        ''', 'sh', HBA, path, digest, self.identifier)
        return path

    def install(self, data, digest):
        stage = HBA + '.r2.' + uuid.uuid4().hex + '.stage'
        self.exec('sh', '-eu', '-c', '''
            test ! -L "$1"; test -f "$1"; test ! -e "$2"
            test "$(sha256sum "$1" | cut -d ' ' -f 1)" = "$3"
            cp -p "$1" "$2"
            cat > "$2"
            test "$(stat -c '%u:%g:%a' "$1")" = "$(stat -c '%u:%g:%a' "$2")"
            mv -f "$2" "$1"
        ''', 'sh', HBA, stage, digest, data=data)

    def restore(self, backup, digest):
        if not re.fullmatch(re.escape(HBA) + r'\.r2\.[a-f0-9]{32}\.backup', backup):
            raise AuthError('invalid_backup_path')
        if not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise AuthError('invalid_backup_digest')
        self.verify_identity()
        receipt = json.loads(self.exec('cat', backup + '.json'))
        if receipt != dict(system_identifier=self.identifier, backup=backup, sha256=digest):
            raise AuthError('backup_receipt_mismatch')
        self.exec('sh', '-eu', '-c', '''
            test -f "$2"; test ! -L "$2"
            test "$(stat -c '%u:%g:%a:%h' "$2")" = "$(id -u):$(id -g):600:1"
            test "$(sha256sum "$2" | cut -d ' ' -f 1)" = "$3"
            stage="$2.restore"
            test ! -e "$stage"
            cp -p "$2" "$stage"
            mv -f "$stage" "$1"
            test "$(sha256sum "$1" | cut -d ' ' -f 1)" = "$3"
        ''', 'sh', HBA, backup, digest)

    def reload_os(self):
        self.exec('pg_ctl', '-D', PGDATA, 'reload')


def wait_reload(connection, before):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if connection.execute('SELECT pg_conf_load_time()').fetchone()[0] != before:
            return
        time.sleep(0.05)
    raise AuthError('reload_not_observed')


@contextmanager
def operation_lock(connection):
    if not connection.execute('SELECT pg_try_advisory_lock(61010701)').fetchone()[0]:
        raise AuthError('provisioning_busy')
    try:
        yield
    finally:
        if not connection.closed:
            try:
                connection.execute('SELECT pg_advisory_unlock(61010701)')
            except psycopg.Error:
                pass  # 연결 상실로 이미 해제된 lock 때문에 원래 복구 보고를 덮어쓰지 않는다.


def wait_admin(connect, identifier):
    deadline = time.monotonic() + 5
    while True:
        try:
            verify_admin(connect, identifier)
            return
        except psycopg.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def apply_hba(connection, files, connect, reader_password=None, event=None):
    with operation_lock(connection):
        return _apply_hba(connection, files, connect, reader_password, event)


def _apply_hba(connection, files, connect, reader_password, event):
    status = state(connection, files.identifier)
    if status['login'] and not reader_password:
        raise AuthError('existing_login_requires_reader_verification')

    def verify_existing():
        if status['login']:
            verify_reader(connect, reader_password)

    # 14개 정책에서는 기존 바이트를 보존한다. R2가 RAG 규칙을 제거하지 않는다.
    rows = disk_rules(connection)
    target = EXPECTED_RAG if rows == EXPECTED_RAG else EXPECTED
    data = files.read() if rows == EXPECTED_RAG else TEMPLATE.read_bytes()
    return install_hba(connection, files, connect, data, target,
                       (INITIAL,) + SUPPORTED, verify_existing, event)


def install_hba(connection, files, connect, data, target, baselines, verify_existing, event=None):
    """검토된 전체 정책만 설치한다. 호출자는 역할 검사와 operation_lock을 보유한다."""
    files.verify_paths(connection)
    canonical_source(data, target)
    before = files.read()
    digest = hashlib.sha256(before).hexdigest()
    rows = disk_rules(connection)
    if rows not in baselines:
        raise AuthError('unsupported_baseline_auth')
    verify_admin(connect, files.identifier)
    if rows == target:
        try:
            verify_existing()
        except Exception:
            raise AuthError('existing_auth_verification_failed', hba_changed=False,
                            login_changed=False, password_changed=False) from None
        return dict(hba_changed=False, backup=None, login_changed=False)
    backup = files.backup(digest)
    if event:
        event(dict(event='hba_backup_ready', backup=backup, backup_sha256=digest,
                   system_identifier=files.identifier))
    installed = False
    try:
        files.install(data, digest)
        installed = True
        if files.read() != data:
            raise AuthError('installed_bytes_differ')
        if disk_rules(connection, require_target=True) != target:
            raise AuthError('hba_order_or_policy')
        loaded = connection.execute('SELECT pg_conf_load_time()').fetchone()[0]
        if not connection.execute('SELECT pg_reload_conf()').fetchone()[0]:
            raise AuthError('reload_signal_failed')
        wait_reload(connection, loaded)
        verify_admin(connect, files.identifier)
        verify_existing()
        return dict(hba_changed=True, backup=backup, backup_sha256=digest, login_changed=False)
    except BaseException as error:
        restored = False
        admin_restored = False
        try:
            files.restore(backup, digest)
            restored = True
            loaded = None
            try:
                loaded = connection.execute('SELECT pg_conf_load_time()').fetchone()[0]
            except psycopg.Error:
                pass
            files.reload_os()
            if loaded is not None:
                wait_reload(connection, loaded)
            wait_admin(connect, files.identifier)
            admin_restored = True
        except BaseException:
            pass
        raise AuthError('hba_apply_failed', failure_type=type(error).__name__,
                        hba_install_completed=installed, hba_restored=restored,
                        admin_reconnected=admin_restored, backup=backup,
                        backup_sha256=digest, login_changed=False) from None


def activate_login(connection, connect, identifier, reader_password):
    with operation_lock(connection):
        return _activate_login(connection, connect, identifier, reader_password)


def _activate_login(connection, connect, identifier, reader_password):
    status = state(connection, identifier)
    disk_rules(connection, require_target=True)
    if not status['password_present'] or not status['password_scram']:
        raise AuthError('set_scram_password_with_psql_first')
    verify_admin(connect, identifier)
    # LOGIN 전에 실제 로드된 HBA에서 다른 DB 거부가 우선되는지 새 연결로 확인한다.
    denied_probe(connect, 'postgres', 'gameops_sql_reader', reader_password, 'hba')
    denied_probe(connect, 'gameops', 'gameops_admin', reader_password, 'password')
    if status['login']:
        try:
            verify_reader(connect, reader_password)
        except Exception:
            raise AuthError('existing_reader_verification_failed', login_changed=False,
                            password_changed=False) from None
        return dict(login_changed=False, password_changed=False)
    try:
        with connection.transaction():
            connection.execute('SET TRANSACTION READ WRITE')
            connection.execute('SELECT pg_advisory_xact_lock(61010701)')
            connection.execute(r1.ROLE_FILES[0].read_text(encoding='utf-8'))
            if r1.pending_files(connection):
                raise AuthError('r1_policies_incomplete')
            connection.execute('ALTER ROLE gameops_sql_reader LOGIN')
        verify_reader(connect, reader_password)
    except BaseException as error:
        disabled = False
        def disable(control):
            with control.transaction():
                control.execute('SET TRANSACTION READ WRITE')
                r1.server_identity(control, identifier)
                control.execute('ALTER ROLE gameops_sql_reader NOLOGIN')
        try:
            disable(connection)
            disabled = True
        except BaseException:
            try:
                with connect() as recovery:
                    disable(recovery)
                disabled = True
            except BaseException:
                pass
        raise AuthError('login_activation_failed', failure_type=type(error).__name__,
                        reader_nologin_restored=disabled, password_changed=False) from None
    return dict(login_changed=True, password_changed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('host', 'database', 'admin'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--port', required=True, type=int)
    parser.add_argument('--expected-system-identifier')
    parser.add_argument('--container')
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument('--apply-hba', action='store_true')
    actions.add_argument('--activate-login', action='store_true')
    actions.add_argument('--restore-backup')
    parser.add_argument('--backup-sha256')
    args = parser.parse_args(argv)
    try:
        r1.validate_target(args.host, args.port, args.database, args.admin)
        mutation = args.apply_hba or args.activate_login or args.restore_backup
        if mutation and (not args.expected_system_identifier or not args.expected_system_identifier.isdigit()):
            raise AuthError('mutation_requires_cluster_identifier')
        if any(k.startswith('PG') and k != 'PGPASSFILE' for k in os.environ):
            raise AuthError('unexpected_libpq_environment')
        if (args.apply_hba or args.restore_backup) and not args.container:
            raise AuthError('container_required')
        admin_password = None if os.environ.get('PGPASSFILE') else getpass.getpass('관리자 비밀번호: ')
        if admin_password is not None and not admin_password:
            raise AuthError('empty_admin_password')

        def connect(database='gameops', user='gameops_admin', password=None):
            return psycopg.connect(host=args.host, port=args.port, dbname=database, user=user,
                password=password if password is not None else admin_password,
                require_auth='scram-sha-256', connect_timeout=5, autocommit=True,
                options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=2000'
                        if user == 'gameops_admin' else '', application_name='gameops_reader_r2')

        if args.restore_backup:
            files = DockerHba(args.container, args.expected_system_identifier)
            files.restore(args.restore_backup, args.backup_sha256 or '')
            try:
                files.reload_os()
                # SQL 연결을 잃었을 때도 OS 경로로 복원한 후 새 연결로 완료 여부를 판단한다.
                wait_admin(connect, files.identifier)
            except Exception:
                raise AuthError('backup_restored_but_admin_unverified', hba_restored=True) from None
            result = dict(hba_restored=True, admin_reconnected=True, login_changed=False)
        else:
            with connect() as control:
                status = state(control, args.expected_system_identifier)
                result = status
                if args.apply_hba:
                    files = DockerHba(args.container, status['system_identifier'])
                    password = getpass.getpass('기존 Reader 비밀번호: ') if status['login'] else None
                    result = apply_hba(control, files, connect, password,
                        event=lambda record: print(json.dumps(record), file=sys.stderr, flush=True))
                elif args.activate_login:
                    password = getpass.getpass('Reader 비밀번호 (기존 값 확인): ')
                    if not password:
                        raise AuthError('empty_reader_password')
                    result = activate_login(control, connect, status['system_identifier'], password)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except AuthError as error:
        print(json.dumps(error.report, ensure_ascii=False), file=sys.stderr)
    except r1.ProvisioningError as error:
        print(json.dumps(dict(error=str(error))), file=sys.stderr)
    except Exception as error:
        print(json.dumps(dict(error=type(error).__name__, sqlstate=getattr(error, 'sqlstate', None))), file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
