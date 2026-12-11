"""R1 및 SQL Reader 독립 unittest. 루트 pytest/conftest와 앱 .env를 읽지 않는다.

기본: DB 없는 단위 검사. --docker: 이 프로세스가 새로 만든 tmpfs 클러스터만 쓰기 검증.
"""
import contextlib
from datetime import date, datetime
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
from scripts import provision_rag_reader as rag
from scripts import provision_sql_reader as r1
import psycopg
from sqlalchemy import event, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import ProgrammingError

from src.sql_tool.reader_engine import create_sql_reader_engine
from src.sql_tool.sql_executor import execute_read_query
from src.sql_tool.sql_validator import SQLValidationError

RUN_DOCKER = '--docker' in sys.argv
if RUN_DOCKER:
    sys.argv.remove('--docker')

COHORT_MIGRATION = PROJECT / 'db/migrations/20261123_02_add_user_cohort_base_view.sql'
CRASH_MIGRATION = PROJECT / 'db/migrations/20261123_03_add_crash_event_details_view.sql'
COMMERCE_MIGRATION = PROJECT / 'db/migrations/20261123_04_add_commerce_events_view.sql'


class UnitTests(unittest.TestCase):
    def test_target_contract(self):
        for target in (('remote', 5432, 'gameops', 'gameops_admin'),
                       ('localhost', 0, 'gameops', 'gameops_admin'),
                       ('localhost', 5432, 'postgres', 'gameops_admin'),
                       ('localhost', 5432, 'gameops', 'postgres')):
            with self.subTest(target=target), self.assertRaises(r1.ProvisioningError):
                r1.validate_target(*target)
        r1.validate_target('127.0.0.1', 6543, 'gameops', 'gameops_admin')

    def test_apply_requires_identifier_before_sql(self):
        c = MagicMock()
        with self.assertRaises(r1.ProvisioningError):
            r1.provision(c, apply=True)
        c.execute.assert_not_called()

    def test_identity_rejects_actual_database_admin_and_owner(self):
        good = ('gameops', 'gameops_admin', 'gameops_admin', True, 'gameops_admin', 160014, False, '123')
        for index, bad in ((0, 'postgres'), (1, 'reader'), (2, 'reader'), (3, False),
                           (4, 'other'), (5, 150000), (6, True)):
            row = list(good); row[index] = bad
            c = MagicMock(); c.execute.return_value.fetchone.return_value = tuple(row)
            with self.subTest(index=index), self.assertRaises(r1.ProvisioningError):
                r1.server_identity(c, '123')
        c = MagicMock(); c.execute.return_value.fetchone.return_value = good
        with self.assertRaises(r1.ProvisioningError):
            r1.server_identity(c, '999')

    def test_check_is_readonly_without_policy_sql(self):
        c = MagicMock()
        with patch.object(r1, 'server_identity', return_value='123'), patch.object(
                r1, 'pending_files', return_value=r1.ROLE_FILES):
            result = r1.provision(c)
        self.assertEqual(result['applied'], [])
        self.assertEqual(c.execute.call_args_list[0].args[0], 'SET TRANSACTION READ ONLY')
        self.assertEqual(c.execute.call_count, 3)  # mode + active RAG check + read-only guard

    def test_cli_suppresses_driver_secret(self):
        args = ['--host', '127.0.0.1', '--port', '6543', '--database', 'gameops', '--admin', 'gameops_admin']
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch.object(r1.getpass, 'getpass', return_value='test'), \
             patch.object(r1.psycopg, 'connect', side_effect=RuntimeError('SECRET_DSN')), \
             contextlib.redirect_stderr(output):
            self.assertEqual(r1.main(args), 1)
        self.assertNotIn('SECRET_DSN', output.getvalue())

    def test_cli_rejects_libpq_overrides_without_connecting(self):
        args = ['--host', '127.0.0.1', '--port', '6543', '--database', 'gameops', '--admin', 'gameops_admin']
        with patch.dict(os.environ, {'PGHOSTADDR': 'other'}, clear=True), \
             patch.object(r1.psycopg, 'connect') as connect, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(r1.main(args), 1)
        connect.assert_not_called()


@unittest.skipUnless(RUN_DOCKER, '별도 클러스터 시험은 --docker로만 실행')
class IsolatedPostgresTests(unittest.TestCase):
    container = None

    @classmethod
    def docker(cls, *args, env=None):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, env=env, timeout=60)
        if result.returncode:
            raise RuntimeError('isolated Docker operation failed; details withheld')
        return result.stdout.strip()

    @classmethod
    def setUpClass(cls):
        cls.password = secrets.token_urlsafe(32)
        name = 'gameops-reader-r1-' + secrets.token_hex(6)
        env = dict(os.environ, POSTGRES_PASSWORD=cls.password)
        cls.container = cls.docker('run', '--pull=never', '-d', '--name', name,
            '--label', 'gameops.reader-r1-test=true', '--network', 'bridge',
            '--tmpfs', '/var/lib/postgresql/data:rw,noexec,nosuid,size=256m',
            '-p', '127.0.0.1::5432', '-e', 'POSTGRES_USER=gameops_admin',
            '-e', 'POSTGRES_DB=gameops', '-e', 'POSTGRES_PASSWORD', 'postgres:16.14', env=env)
        cls.addClassCleanup(cls.remove_container)
        # 접속 전에 신규 컨테이너의 tmpfs 전용 저장소와 loopback 동적 포트를 검증한다.
        spec = json.loads(cls.docker('inspect', '--format',
            '{{json .Mounts}}', cls.container))
        tmpfs = json.loads(cls.docker('inspect', '--format', '{{json .HostConfig.Tmpfs}}', cls.container))
        if (set(tmpfs or {}) != {'/var/lib/postgresql/data'} or any(
                mount['Type'] != 'tmpfs' or mount['Destination'] != '/var/lib/postgresql/data'
                for mount in spec)):
            raise RuntimeError('test storage isolation not proven')
        ports = json.loads(cls.docker('inspect', '--format',
            '{{json .NetworkSettings.Ports}}', cls.container))['5432/tcp']
        if len(ports) != 1 or ports[0]['HostIp'] != '127.0.0.1':
            raise RuntimeError('test endpoint isolation not proven')
        cls.port = int(ports[0]['HostPort'])
        if cls.port == 5432:
            raise RuntimeError('production port is forbidden')
        for _ in range(100):
            try:
                with cls.connect('postgres') as c:
                    cls.identifier = c.execute('SELECT system_identifier::text FROM pg_control_system()').fetchone()[0]
                break
            except psycopg.Error:
                time.sleep(0.2)
        else:
            raise RuntimeError('isolated PostgreSQL startup failed')
        socket_id = cls.docker('exec', cls.container, 'psql', '-X', '-At', '-U', 'gameops_admin',
                              '-d', 'postgres', '-c', 'SELECT system_identifier::text FROM pg_control_system()')
        if socket_id != cls.identifier:
            raise RuntimeError('host connection does not match created cluster')
        print('Isolated PostgreSQL 16.14: tmpfs, dynamic loopback port, container/SQL identity matched.', flush=True)

    @classmethod
    def remove_container(cls):
        if cls.container:
            cls.docker('rm', '-f', cls.container)
            cls.container = None

    @classmethod
    def connect(cls, database='gameops', user='gameops_admin', password=None):
        # PG 서비스나 .env 대신 생성한 포트와 메모리 내 테스트 비밀만 사용한다.
        return psycopg.connect(host='127.0.0.1', port=cls.port, dbname=database, user=user,
            password=password or cls.password, require_auth='scram-sha-256', connect_timeout=3,
            autocommit=True, options='-c statement_timeout=5000 -c lock_timeout=2000')

    def setUp(self):
        with self.connect('postgres') as c:
            c.execute('DROP DATABASE IF EXISTS gameops WITH (FORCE)')
            if c.execute("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_sql_reader')").fetchone()[0]:
                c.execute('DROP OWNED BY gameops_sql_reader')
                c.execute('DROP ROLE gameops_sql_reader')
            c.execute('DROP ROLE IF EXISTS r1_extra')
            c.execute('CREATE DATABASE gameops OWNER gameops_admin')
        self.c = self.connect()
        self.addCleanup(self.c.close)
        for name in ('schema.sql', 'seed_master_data.sql', 'seed_scenarios.sql'):
            self.c.execute((PROJECT / 'db' / name).read_text(encoding='utf-8'))
        self.c.execute("CREATE TABLE ops.r1_sentinel (value text); INSERT INTO ops.r1_sentinel VALUES ('preserved')")

    def apply(self):
        return r1.provision(self.c, apply=True, expected_system_identifier=self.identifier)

    def scalar(self, sql):
        return self.c.execute(sql).fetchone()[0]

    def data_fingerprint(self):
        result = []
        names = self.c.execute("SELECT n.nspname,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname IN ('ops','simulation','evaluation') AND c.relkind='r' ORDER BY 1,2").fetchall()
        for schema, table in names:
            query = psycopg.sql.SQL("SELECT count(*), md5(coalesce(string_agg(row_to_json(t)::text, '' ORDER BY row_to_json(t)::text),'')) FROM {}.{} t").format(psycopg.sql.Identifier(schema), psycopg.sql.Identifier(table))
            result.append((schema, table, self.c.execute(query).fetchone()))
        return result

    def catalog_versions(self):
        # 정상 재실행에서 GRANT/ALTER를 불필요하게 재실행하는지도 검출한다. 비밀은 읽지 않는다.
        return [self.c.execute(sql).fetchall() for sql in (
            "SELECT xmin::text FROM pg_authid WHERE rolname='gameops_sql_reader'",
            "SELECT xmin::text FROM pg_database WHERE datname='gameops'",
            "SELECT xmin::text FROM pg_db_role_setting WHERE setrole='gameops_sql_reader'::regrole",
            "SELECT c.xmin::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='ops' ORDER BY c.oid",
            "SELECT xmin::text FROM pg_default_acl ORDER BY oid",
        )]

    def test_first_creation_and_noop_rerun(self):
        data_before = self.data_fingerprint()
        result = self.apply()
        self.assertEqual(len(result['applied']), 8)
        self.assertFalse(self.scalar("SELECT rolcanlogin FROM pg_roles WHERE rolname='gameops_sql_reader'"))
        versions = self.catalog_versions()
        self.assertEqual(self.apply()['applied'], [])
        self.assertTrue(versions == self.catalog_versions())
        self.assertTrue(data_before == self.data_fingerprint())
        self.assertEqual(self.scalar('SELECT value FROM ops.r1_sentinel'), 'preserved')
        self.assertTrue(self.scalar("SELECT has_table_privilege('gameops_sql_reader','ops.v_user_payment_summary','SELECT')"))
        self.assertFalse(self.scalar("SELECT has_table_privilege('gameops_sql_reader','ops.users','SELECT')"))
        self.assertFalse(self.scalar("SELECT has_function_privilege('gameops_sql_reader','ops.set_updated_at()','EXECUTE')"))
        self.assertEqual(self.scalar("SELECT cardinality(setconfig) FROM pg_db_role_setting WHERE setrole='gameops_sql_reader'::regrole"), 5)

    def test_session_details_fresh_schema_and_migration(self):
        self.c.execute("SET TIME ZONE 'UTC'")
        self.c.execute("""
            INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id, created_at)
            VALUES (101, '2026-09-25 00:00:00+00', 'ios', 1, '2026-09-25 00:00:00+00'),
                   (102, '2026-09-25 00:00:00+00', 'android', 1, '2026-09-25 00:00:00+00');

            INSERT INTO ops.sessions (
                user_id, game_version_id, platform, started_at, ended_at, end_reason
            ) VALUES
                (101, 2, 'ios', '2026-09-27 14:59:59.750+00', '2026-09-27 15:00:00.500+00', 'logout'),
                (102, 4, 'android', '2026-09-27 15:00:00+00', NULL, NULL),
                (101, 3, 'ios', '2026-09-28 15:00:00+00', '2026-09-28 15:00:00+00', 'crash');
        """)
        counts = self.c.execute("""
            SELECT (SELECT count(*) FROM ops.sessions), count(*), count(DISTINCT session_id)
            FROM ops.v_session_details
        """).fetchone()
        self.assertEqual(counts, (3, 3, 3))

        projection = "SELECT * FROM ops.v_session_details ORDER BY session_id"
        with self.c.cursor(row_factory=psycopg.rows.dict_row) as cursor:
            fresh_rows = cursor.execute(projection).fetchall()
        self.assertEqual(list(fresh_rows[0]), [
            'session_id', 'user_id', 'platform', 'game_version_id', 'version_name',
            'started_at', 'ended_at', 'started_day_kst', 'ended_day_kst', 'duration_seconds',
            'end_reason',
        ])
        source_columns = (
            'session_id', 'user_id', 'platform', 'game_version_id', 'started_at', 'ended_at', 'end_reason',
        )
        source_rows = self.c.execute("""
            SELECT session_id, user_id, platform, game_version_id, started_at, ended_at, end_reason
            FROM ops.sessions ORDER BY session_id
        """).fetchall()
        self.assertEqual([tuple(row[key] for key in source_columns) for row in fresh_rows], source_rows)
        self.assertEqual([row['version_name'] for row in fresh_rows], ['1.1.0', '1.0.0', '1.1.1'])
        self.assertEqual([row['started_day_kst'] for row in fresh_rows], [
            date(2026, 9, 27), date(2026, 9, 28), date(2026, 9, 29),
        ])
        self.assertEqual([row['ended_day_kst'] for row in fresh_rows], [
            date(2026, 9, 28), None, date(2026, 9, 29),
        ])
        self.assertIsInstance(fresh_rows[0]['duration_seconds'], Decimal)
        self.assertEqual([row['duration_seconds'] for row in fresh_rows], [Decimal('0.750'), None, Decimal('0')])
        definition_sql = "SELECT pg_get_viewdef('ops.v_session_details'::regclass)"
        definition = self.scalar(definition_sql)
        self.apply()
        reader_access_sql = """
            SELECT has_table_privilege('gameops_sql_reader', 'ops.v_session_details', 'SELECT')
        """
        self.assertTrue(self.scalar(reader_access_sql))

        # Reproduce the pre-migration schema inside the disposable cluster.
        self.c.execute("DROP VIEW ops.v_session_details")
        before_check = self.catalog_versions()
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'initialize the expected schema'):
            r1.provision(self.c)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'initialize the expected schema'):
            self.apply()
        self.assertEqual(self.catalog_versions(), before_check)

        before = self.data_fingerprint()
        old_views_sql = """
            SELECT oid, relowner, relacl, pg_get_viewdef(oid)
            FROM pg_class
            WHERE relnamespace = 'ops'::regnamespace AND relkind = 'v'
              AND relname <> 'v_session_details'
            ORDER BY relname
        """
        old_views = self.c.execute(old_views_sql).fetchall()
        migration = PROJECT / 'db' / 'migrations' / '20261123_01_add_session_details_view.sql'
        migration_sql = migration.read_text(encoding='utf-8')
        self.c.execute(migration_sql)
        self.c.execute(migration_sql)
        self.assertFalse(self.scalar(reader_access_sql))
        grant_file = '03_grant_analysis_views_select.sql'
        self.assertEqual(r1.provision(self.c)['pending'], [grant_file])
        self.assertEqual(self.apply()['applied'], [grant_file])
        self.assertEqual(self.apply()['applied'], [])

        self.assertEqual(self.data_fingerprint(), before)
        self.assertEqual(self.c.execute(old_views_sql).fetchall(), old_views)
        self.assertEqual(self.scalar(definition_sql), definition)
        self.assertTrue(self.scalar(reader_access_sql))
        with self.c.transaction(force_rollback=True):
            self.c.execute("SET LOCAL ROLE gameops_sql_reader")
            self.assertEqual(self.scalar("SELECT count(*) FROM ops.v_session_details"), 3)
            with self.c.cursor(row_factory=psycopg.rows.dict_row) as cursor:
                self.assertEqual(cursor.execute(projection).fetchall(), fresh_rows)

    def test_missing_policies_only(self):
        self.apply()
        self.c.execute('REVOKE SELECT ON ops.v_stage_attempt_details FROM gameops_sql_reader')
        self.assertEqual(self.apply()['applied'], ['03_grant_analysis_views_select.sql'])

    def test_user_cohort_fresh_schema_and_migration(self):
        self.assertEqual(self.scalar('SHOW server_version_num'), '160014')
        self.c.execute("SET TIME ZONE 'UTC'")
        self.assertEqual(self.scalar('SELECT count(*) FROM ops.v_user_cohort_base'), 0)
        self.c.execute("""
            INSERT INTO ops.users (
                user_id, signup_at, platform, account_level, current_stage_id,
                current_power, last_login_at, created_at
            ) VALUES
                (101, '2026-09-30 14:59:59.999999+00', 'ios', 3, 2, 850,
                    '2026-09-30 15:10:00+00', '2026-10-01 00:00:00+00'),
                (102, '2026-09-30 15:00:00+00', 'android', 1, 2, 0,
                    NULL, '2026-10-01 00:00:00+00'),
                (103, '2026-12-31 14:59:59.999999+00', 'ios', 4, 10, 999,
                    NULL, '2027-01-01 00:00:00+00'),
                (104, '2026-12-31 15:00:00+00', 'android', 2, 1, 700,
                    NULL, '2027-01-01 00:00:00+00');

            INSERT INTO ops.sessions (user_id, game_version_id, platform, started_at, ended_at, end_reason)
            VALUES
                (101, 3, 'ios', '2026-09-30 14:59:59.999999+00', '2026-09-30 15:00:00.500+00', 'logout'),
                (101, 3, 'ios', '2026-09-30 15:00:00+00', '2026-09-30 15:05:00+00', 'logout'),
                (101, 3, 'ios', '2026-09-30 15:10:00+00', NULL, NULL);
        """)
        projection = 'SELECT * FROM ops.v_user_cohort_base ORDER BY user_id'
        with self.c.cursor(row_factory=psycopg.rows.namedtuple_row) as cursor:
            fresh_rows = cursor.execute(projection).fetchall()
        self.assertEqual(self.c.execute("""
            SELECT (SELECT count(*) FROM ops.users), count(*), count(DISTINCT user_id)
            FROM ops.v_user_cohort_base
        """).fetchone(), (4, 4, 4))
        self.assertEqual(self.c.execute("""
            SELECT table_schema, table_name
            FROM information_schema.view_table_usage
            WHERE view_schema = 'ops' AND view_name = 'v_user_cohort_base'
            ORDER BY table_schema, table_name
        """).fetchall(), [('ops', 'stages'), ('ops', 'users')])

        column_types = """
            SELECT attname, format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = 'ops.v_user_cohort_base'::regclass AND attnum > 0 AND NOT attisdropped
            ORDER BY attnum
        """
        expected_types = [
            ('user_id', 'bigint'), ('platform', 'character varying(10)'),
            ('signup_at', 'timestamp with time zone'), ('signup_day_kst', 'date'),
            ('d1_day_kst', 'date'), ('account_level', 'smallint'),
            ('current_stage_code', 'character varying(20)'), ('current_power', 'integer'),
            ('last_login_at', 'timestamp with time zone'),
        ]
        self.assertEqual(self.c.execute(column_types).fetchall(), expected_types)
        self.assertEqual([(row.signup_day_kst, row.d1_day_kst) for row in fresh_rows], [
            (date(2026, 9, 30), date(2026, 10, 1)), (date(2026, 10, 1), date(2026, 10, 2)),
            (date(2026, 12, 31), date(2027, 1, 1)), (date(2027, 1, 1), date(2027, 1, 2)),
        ])
        self.assertEqual([row.current_stage_code for row in fresh_rows], ['1-2', '1-2', '1-10', '1-1'])
        original_values = [
            (row.user_id, row.platform, row.signup_at, row.account_level, row.current_power, row.last_login_at)
            for row in fresh_rows
        ]
        self.assertEqual(original_values, self.c.execute("""
            SELECT user_id, platform, signup_at, account_level, current_power, last_login_at
            FROM ops.users ORDER BY user_id
        """).fetchall())
        self.assertIsNone(fresh_rows[1].last_login_at)
        self.c.execute("SET TIME ZONE 'America/Los_Angeles'")
        self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)

        # Only the session start date matches; a signup-day session crossing midnight does not.
        session_join = """
            SELECT c.user_id, s.session_id
            FROM ops.v_user_cohort_base c
            LEFT JOIN ops.v_session_details s
              ON s.user_id = c.user_id AND s.started_day_kst = c.d1_day_kst
            ORDER BY c.user_id, s.session_id
        """
        expected_join = [(101, 2), (101, 3), (102, None), (103, None), (104, None)]
        self.assertEqual(self.c.execute(session_join).fetchall(), expected_join)

        self.apply()
        rag.provision(self.c, apply=True, expected_system_identifier=self.identifier)
        cohort_definition = "SELECT pg_get_viewdef('ops.v_user_cohort_base'::regclass)"
        fresh_definition = self.scalar(cohort_definition)
        # Dropping the View clears its ACL and preserves the other View grants.
        self.c.execute('DROP VIEW ops.v_user_cohort_base')
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'initialize the expected schema'):
            r1.provision(self.c)
        data_before = self.data_fingerprint()
        view_catalog = """
            SELECT c.oid, c.relowner, c.relacl::text, c.reloptions, pg_get_viewdef(c.oid),
                   obj_description(c.oid, 'pg_class'),
                   ARRAY(SELECT attacl::text FROM pg_attribute
                         WHERE attrelid = c.oid AND attnum > 0 ORDER BY attnum)
            FROM pg_class c
            WHERE relnamespace = 'ops'::regnamespace AND relkind = 'v'
        """
        existing_views = view_catalog + " AND relname <> 'v_user_cohort_base' ORDER BY relname"
        old_views = self.c.execute(existing_views).fetchall()
        migration = COHORT_MIGRATION.read_text(encoding='utf-8')
        self.c.execute(migration)
        after_first_run = self.c.execute(view_catalog + ' ORDER BY relname').fetchall()
        self.c.execute(migration)
        self.assertEqual(self.c.execute(view_catalog + ' ORDER BY relname').fetchall(), after_first_run)
        self.assertEqual(self.c.execute(existing_views).fetchall(), old_views)
        self.assertEqual(self.data_fingerprint(), data_before)
        self.assertEqual(self.scalar(cohort_definition), fresh_definition)
        self.assertEqual(self.c.execute(column_types).fetchall(), expected_types)
        self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)
        self.assertEqual(self.c.execute(session_join).fetchall(), expected_join)

        grant_file = '03_grant_analysis_views_select.sql'
        self.assertEqual(r1.provision(self.c)['pending'], [grant_file])
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_sql_reader')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT user_id FROM ops.v_user_cohort_base')

        self.assertEqual(self.apply()['applied'], [grant_file])
        self.assertEqual(r1.provision(self.c)['pending'], [])
        versions = self.catalog_versions()
        self.assertEqual(self.apply()['applied'], [])
        self.assertEqual(self.catalog_versions(), versions)
        self.assertEqual(self.c.execute(existing_views).fetchall(), old_views)
        self.assertEqual(self.data_fingerprint(), data_before)
        self.assertEqual(self.scalar(cohort_definition), fresh_definition)
        self.assertEqual(self.c.execute("""
            SELECT pg_get_userbyid(a.grantee), a.privilege_type, a.is_grantable
            FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
            WHERE c.oid = 'ops.v_user_cohort_base'::regclass AND a.grantee <> c.relowner
        """).fetchall(), [('gameops_sql_reader', 'SELECT', False)])
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_sql_reader')
            self.assertEqual(self.scalar('SELECT count(*) FROM ops.v_user_cohort_base'), 4)
            self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_rag_reader')
            self.c.execute('SELECT * FROM ops.v_rag_knowledge_documents LIMIT 0')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT user_id FROM ops.v_user_cohort_base')

    def test_user_cohort_migration_rolls_back_on_acl_conflicts(self):
        self.apply()
        migration = COHORT_MIGRATION.read_text(encoding='utf-8')
        self.c.execute('DROP VIEW ops.v_user_cohort_base')
        acl_query = 'SELECT oid, defaclacl::text FROM pg_default_acl ORDER BY oid'
        for role in ('PUBLIC', 'gameops_sql_reader'):
            with self.subTest(role=role):
                self.c.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT SELECT ON TABLES TO ' + role)
                defaults = self.c.execute(acl_query).fetchall()
                with self.assertRaisesRegex(psycopg.errors.RaiseException, 'unexpected Reader or PUBLIC SELECT'):
                    self.c.execute(migration)
                self.c.execute('ROLLBACK')
                self.assertIsNone(self.scalar("SELECT to_regclass('ops.v_user_cohort_base')"))
                self.assertEqual(self.c.execute(acl_query).fetchall(), defaults)
                self.c.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA ops REVOKE SELECT ON TABLES FROM ' + role)

        self.c.execute(migration)
        self.c.execute('GRANT SELECT (user_id) ON ops.v_user_cohort_base TO gameops_sql_reader')
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'unexpected Reader or PUBLIC SELECT'):
            self.c.execute(migration)
        self.c.execute('ROLLBACK')
        self.assertTrue(self.scalar("""
            SELECT has_column_privilege('gameops_sql_reader', 'ops.v_user_cohort_base', 'user_id', 'SELECT')
        """))

    def test_crash_event_details_fresh_schema_and_migration(self):
        self.assertEqual(self.scalar('SHOW server_version_num'), '160014')
        self.c.execute("SET TIME ZONE 'UTC'")
        self.assertEqual(self.scalar('SELECT count(*) FROM ops.v_crash_event_details'), 0)
        self.c.execute("""
            BEGIN;
            INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id, created_at)
            VALUES (101, '2026-09-25 00:00+00', 'ios', 1, '2026-09-25 00:00+00'),
                   (102, '2026-09-25 00:00+00', 'android', 1, '2026-09-25 00:00+00');

            INSERT INTO ops.sessions (session_id, user_id, game_version_id, platform, started_at, ended_at, end_reason)
            VALUES
                (201, 101, 2, 'ios', '2026-09-28 08:50+00', '2026-09-28 08:59:59.750+00', 'crash'),
                (202, 101, 3, 'ios', '2026-09-28 09:00:00.050+00', NULL, NULL),
                (203, 101, 3, 'ios', '2026-09-30 14:50+00', '2026-09-30 14:59:59.999999+00', 'crash'),
                (204, 102, 5, 'android', '2026-09-30 14:50+00', '2026-09-30 15:00+00', 'crash'),
                (205, 101, 3, 'ios', '2026-12-31 14:50+00', '2026-12-31 14:59:59.999999+00', 'crash'),
                (206, 102, 5, 'android', '2026-12-31 14:50+00', '2026-12-31 15:00+00', 'crash');

            INSERT INTO ops.user_characters (user_character_id, user_id, character_id, acquired_at, acquisition_source)
            SELECT id, 101, id, '2026-09-25 01:00+00', 'historical' FROM generate_series(1, 3) AS id;
            INSERT INTO ops.stage_attempts (
                stage_attempt_id, session_id, stage_id, attempted_at, ended_at, result,
                user_power_snapshot, recommended_power_snapshot, is_first_attempt, attempt_number
            ) VALUES
                (301, 201, 3, '2026-09-28 08:59+00', '2026-09-28 08:59:59.750+00', 'interrupted', 100, 100, true, 1),
                (302, 201, 2, '2026-09-28 08:58+00', '2026-09-28 08:58:30+00', 'interrupted', 100, 100, true, 1);
            INSERT INTO ops.stage_party_members (stage_attempt_id, slot_number, user_character_id, character_power_snapshot)
            SELECT sa.stage_attempt_id, uc.user_character_id, uc.user_character_id, 30
            FROM ops.stage_attempts sa CROSS JOIN ops.user_characters uc;

            INSERT INTO ops.crash_events (
                crash_event_id, user_id, session_id, stage_attempt_id, game_version_id,
                occurred_at, crash_code, reconnected_session_id, reconnected_at
            ) VALUES
                (401, 101, 201, 301, 2, '2026-09-28 08:59:59.750+00',
                    'IOS_STAGE_1_3_EFFECT_PIPELINE', 202, '2026-09-28 09:00:00.123456+00'),
                (402, 101, 201, NULL, 2, '2026-09-28 08:59:59.750+00', 'OTHER', NULL, NULL),
                (403, 101, 203, NULL, 3, '2026-09-30 14:59:59.999999+00', 'OTHER', NULL, NULL),
                (404, 102, 204, NULL, 5, '2026-09-30 15:00+00', 'OTHER', NULL, NULL),
                (405, 101, 205, NULL, 3, '2026-12-31 14:59:59.999999+00', 'OTHER', NULL, NULL),
                (406, 102, 206, NULL, 5, '2026-12-31 15:00+00', 'OTHER', NULL, NULL);
            COMMIT;
        """)
        projection = 'SELECT * FROM ops.v_crash_event_details ORDER BY crash_event_id'
        with self.c.cursor(row_factory=psycopg.rows.namedtuple_row) as cursor:
            fresh_rows = cursor.execute(projection).fetchall()

        self.assertEqual(self.c.execute("""
            SELECT (SELECT count(*) FROM ops.crash_events), count(*), count(DISTINCT crash_event_id),
                   count(DISTINCT user_id), count(DISTINCT session_id), count(stage_attempt_id),
                   count(reconnected_session_id)
            FROM ops.v_crash_event_details
        """).fetchone(), (6, 6, 6, 2, 5, 1, 1))
        self.assertEqual(self.c.execute("""
            SELECT attname, format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = 'ops.v_crash_event_details'::regclass AND attnum > 0 AND NOT attisdropped
            ORDER BY attnum
        """).fetchall(), [
            ('crash_event_id', 'bigint'), ('user_id', 'bigint'), ('session_id', 'bigint'),
            ('stage_attempt_id', 'bigint'), ('stage_code', 'character varying(20)'),
            ('platform', 'character varying(10)'), ('game_version_id', 'smallint'),
            ('version_name', 'character varying(30)'), ('occurred_at', 'timestamp with time zone'),
            ('occurred_day_kst', 'date'), ('crash_code', 'character varying(50)'),
            ('reconnected_session_id', 'bigint'), ('reconnected_at', 'timestamp with time zone'),
            ('reconnect_seconds', 'numeric'),
        ])
        self.assertEqual(self.c.execute("""
            SELECT table_schema, table_name FROM information_schema.view_table_usage
            WHERE view_schema = 'ops' AND view_name = 'v_crash_event_details' ORDER BY 1, 2
        """).fetchall(), [('ops', name) for name in (
            'crash_events', 'game_versions', 'sessions', 'stage_attempts', 'stages',
        )])
        self.assertEqual([
            (row.crash_event_id, row.user_id, row.session_id, row.stage_attempt_id, row.game_version_id,
             row.occurred_at, row.crash_code, row.reconnected_session_id, row.reconnected_at)
            for row in fresh_rows
        ], self.c.execute("""
            SELECT crash_event_id, user_id, session_id, stage_attempt_id, game_version_id,
                   occurred_at, crash_code, reconnected_session_id, reconnected_at
            FROM ops.crash_events ORDER BY crash_event_id
        """).fetchall())
        self.assertEqual([(row.platform, row.game_version_id, row.version_name) for row in fresh_rows], [
            ('ios', 2, '1.1.0'), ('ios', 2, '1.1.0'), ('ios', 3, '1.1.1'),
            ('android', 5, '1.1.0'), ('ios', 3, '1.1.1'), ('android', 5, '1.1.0'),
        ])
        self.assertEqual([row.occurred_day_kst for row in fresh_rows], [
            date(2026, 9, 28), date(2026, 9, 28), date(2026, 9, 30),
            date(2026, 10, 1), date(2026, 12, 31), date(2027, 1, 1),
        ])
        self.assertEqual((fresh_rows[0].stage_attempt_id, fresh_rows[0].stage_code), (301, '1-3'))
        self.assertIsInstance(fresh_rows[0].reconnect_seconds, Decimal)
        self.assertEqual(fresh_rows[0].reconnect_seconds, Decimal('0.373456'))
        self.assertEqual([
            (row.stage_attempt_id, row.stage_code, row.reconnected_session_id, row.reconnected_at, row.reconnect_seconds)
            for row in fresh_rows[1:]
        ], [(None, None, None, None, None)] * 5)
        self.c.execute("SET TIME ZONE 'America/Los_Angeles'")
        self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)

        view_details = """
            SELECT pg_get_viewdef(c.oid), obj_description(c.oid, 'pg_class'),
                   ARRAY(SELECT col_description(c.oid, a.attnum) FROM pg_attribute a
                         WHERE a.attrelid = c.oid AND a.attnum > 0 ORDER BY a.attnum)
            FROM pg_class c WHERE c.oid = 'ops.v_crash_event_details'::regclass
        """
        fresh_details = self.c.execute(view_details).fetchone()
        self.assertTrue(fresh_details[1])
        self.assertEqual(sum(comment is not None for comment in fresh_details[2]), 6)

        # Simulate the missing crash View and its grant with the other Views installed.
        self.c.execute('DROP VIEW ops.v_crash_event_details')
        self.c.execute("""
            CREATE ROLE gameops_sql_reader NOLOGIN NOINHERIT CONNECTION LIMIT 2;
            GRANT SELECT ON ops.v_user_payment_summary, ops.v_stage_attempt_details,
                            ops.v_session_details, ops.v_user_cohort_base,
                            ops.v_commerce_events TO gameops_sql_reader;
        """)
        for policy in (r1.ROLE_FILES[1], *r1.ROLE_FILES[3:]):
            self.c.execute(policy.read_text(encoding='utf-8'))
        rag.provision(self.c, apply=True, expected_system_identifier=self.identifier)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'initialize the expected schema'):
            r1.provision(self.c)
        data_before = self.data_fingerprint()
        existing_views = """
            SELECT c.oid, c.relowner, c.relacl::text, c.reloptions, pg_get_viewdef(c.oid),
                   obj_description(c.oid, 'pg_class'),
                   ARRAY(SELECT ROW(attacl::text, col_description(c.oid, attnum))::text
                         FROM pg_attribute WHERE attrelid = c.oid AND attnum > 0 ORDER BY attnum)
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname IN ('ops', 'simulation', 'evaluation') AND c.relkind = 'v'
              AND c.relname <> 'v_crash_event_details' ORDER BY c.oid
        """
        views_before = self.c.execute(existing_views).fetchall()
        migration = CRASH_MIGRATION.read_text(encoding='utf-8')
        self.c.execute(migration)
        self.assertEqual(self.c.execute(view_details).fetchone(), fresh_details)
        self.c.execute('CREATE ROLE r1_extra; GRANT SELECT (crash_event_id) ON ops.v_crash_event_details TO r1_extra')
        target_acl = """
            SELECT c.oid, c.relowner, c.relacl::text, a.attacl::text
            FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
            WHERE c.oid = 'ops.v_crash_event_details'::regclass AND a.attname = 'crash_event_id'
        """
        acl_before_rerun = self.c.execute(target_acl).fetchone()
        self.assertTrue(self.scalar("""
            SELECT has_column_privilege('r1_extra', 'ops.v_crash_event_details', 'crash_event_id', 'SELECT')
        """))
        self.c.execute(migration)
        self.assertEqual(self.c.execute(target_acl).fetchone(), acl_before_rerun)
        self.assertEqual(self.c.execute(existing_views).fetchall(), views_before)
        self.assertEqual(self.data_fingerprint(), data_before)
        self.assertEqual(self.c.execute(view_details).fetchone(), fresh_details)
        self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)

        grant_file = '03_grant_analysis_views_select.sql'
        self.assertEqual(r1.provision(self.c)['pending'], [grant_file])
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_sql_reader')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT crash_event_id FROM ops.v_crash_event_details LIMIT 0')
        self.assertEqual(self.apply()['applied'], [grant_file])
        self.assertEqual(r1.provision(self.c)['pending'], [])
        versions = self.catalog_versions()
        self.assertEqual(self.apply()['applied'], [])
        self.assertEqual(self.catalog_versions(), versions)
        self.assertEqual(self.c.execute(existing_views).fetchall(), views_before)
        self.assertEqual(self.data_fingerprint(), data_before)
        self.assertEqual(self.c.execute(view_details).fetchone(), fresh_details)
        acl_after_grant = self.c.execute(target_acl).fetchone()
        self.assertEqual(acl_after_grant[:2], acl_before_rerun[:2])
        self.assertEqual(acl_after_grant[3], acl_before_rerun[3])
        self.assertEqual(self.c.execute("""
            SELECT c.relname, a.privilege_type, a.is_grantable
            FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
            WHERE c.relnamespace = 'ops'::regnamespace AND a.grantee = 'gameops_sql_reader'::regrole
            ORDER BY c.relname
        """).fetchall(), [(name, 'SELECT', False) for name in (
            'v_commerce_events', 'v_crash_event_details', 'v_session_details', 'v_stage_attempt_details',
            'v_user_cohort_base', 'v_user_payment_summary',
        )])
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_sql_reader')
            self.assertEqual(self.scalar('SELECT count(*) FROM ops.v_crash_event_details'), len(fresh_rows))
            self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_rag_reader')
            self.c.execute('SELECT * FROM ops.v_rag_knowledge_documents LIMIT 0')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT crash_event_id FROM ops.v_crash_event_details LIMIT 0')

    def test_commerce_events_on_fresh_schema_and_migrated_reader(self):
        self.assertEqual(self.scalar('SHOW server_version_num'), '160014')
        self.c.execute("""
            SET TIME ZONE 'UTC';
            INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id)
            VALUES (101, '2026-09-25 00:00+00', 'ios', 1),
                   (102, '2026-09-25 00:00+00', 'android', 1),
                   (103, '2026-09-25 00:00+00', 'android', 1);

            INSERT INTO ops.payments (payment_id, user_id, product_id, paid_at, amount_krw, status, provider_reference)
            VALUES (201, 101, 3, '2026-09-25 14:59:59+00', 1200, 'succeeded', 'commerce-201'),
                   (202, 101, 3, '2026-09-26 00:59:59+00', 1200, 'succeeded', 'commerce-202'),
                   (203, 102, 3, '2026-09-26 01:00:00+00', 1200, 'succeeded', 'commerce-203'),
                   (204, 101, 5, '2026-09-26 01:00:00+00', 33000, 'succeeded', 'commerce-204'),
                   (205, 102, 5, '2026-09-26 15:00:00+00', 33000, 'succeeded', 'commerce-205'),
                   (206, 103, 5, '2026-09-27 01:00:00+00', 33000, 'failed', 'commerce-206'),
                   (207, 103, 5, '2026-09-27 02:00:00+00', 33000, 'cancelled', 'commerce-207');

            INSERT INTO ops.refunds (refund_id, payment_id, requested_at, completed_at, amount_krw, reason, status)
            VALUES (301, 204, '2026-09-26 14:59:59+00', '2026-09-26 15:00:00+00',
                    10000, 'balance_complaint', 'completed'),
                   (302, 204, '2026-09-27 01:00:00+00', '2026-09-27 02:00:00+00',
                    6500, 'balance_complaint', 'completed'),
                   (303, 203, '2026-09-27 01:00:00+00', NULL, 1000, 'payment_error', 'approved'),
                   (304, 201, '2026-09-25 15:00:00+00', '2026-09-26 00:59:59+00',
                    500, 'purchase_regret', 'completed');
        """)
        projection = 'SELECT * FROM ops.v_commerce_events ORDER BY event_type, payment_id, refund_id'
        cursor = self.c.execute(projection)
        self.assertEqual([column.name for column in cursor.description], [
            'event_type', 'payment_id', 'refund_id', 'user_id', 'product_code', 'amount_krw',
            'status', 'refund_reason', 'event_at', 'event_day_kst',
            'refund_completed_at', 'refund_completed_day_kst',
        ])
        fresh_rows = cursor.fetchall()
        for kind, table, event_id in (('payment', 'payments', 'payment_id'), ('refund', 'refunds', 'refund_id')):
            with self.subTest(event_type=kind):
                counts = self.c.execute(
                    f'SELECT count(*), count(DISTINCT {event_id}) '
                    'FROM ops.v_commerce_events WHERE event_type = %s', (kind,),
                ).fetchone()
                source_count = self.scalar(f'SELECT count(*) FROM ops.{table}')
                self.assertEqual(counts, (source_count, source_count))
        self.assertEqual(self.scalar("""
            SELECT count(*)
            FROM ops.v_commerce_events e
            JOIN ops.payments p USING (payment_id)
            JOIN ops.products pr USING (product_id)
            WHERE e.user_id = p.user_id AND e.product_code = pr.product_code
        """), len(fresh_rows))
        payments = {row[1]: row for row in fresh_rows if row[0] == 'payment'}
        refunds = {row[2]: row for row in fresh_rows if row[0] == 'refund'}
        self.assertEqual(payments[205], (
            'payment', 205, None, 102, 'ADENA_GACHA_PACK', 33000, 'succeeded', None,
            datetime.fromisoformat('2026-09-26T15:00:00+00:00'), date(2026, 9, 27), None, None,
        ))
        self.assertEqual(refunds[301], (
            'refund', 204, 301, 101, 'ADENA_GACHA_PACK', 10000, 'completed', 'balance_complaint',
            datetime.fromisoformat('2026-09-26T14:59:59+00:00'), date(2026, 9, 26),
            datetime.fromisoformat('2026-09-26T15:00:00+00:00'), date(2026, 9, 27),
        ))
        self.assertEqual(refunds[303][6:], (
            'approved', 'payment_error', datetime.fromisoformat('2026-09-27T01:00:00+00:00'),
            date(2026, 9, 27), None, None,
        ))

        self.apply()
        rag.provision(self.c, apply=True, expected_system_identifier=self.identifier)
        self.c.execute('DROP VIEW ops.v_commerce_events')
        self.c.execute(COMMERCE_MIGRATION.read_text(encoding='utf-8'))
        self.assertEqual(self.c.execute(projection).fetchall(), fresh_rows)
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_sql_reader')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT 1 FROM ops.v_commerce_events LIMIT 0')
        self.assertEqual(self.apply()['applied'], ['03_grant_analysis_views_select.sql'])
        self.assertEqual(self.apply()['applied'], [])
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET LOCAL ROLE gameops_rag_reader')
            self.c.execute('SELECT 1 FROM ops.v_rag_knowledge_documents LIMIT 0')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                self.c.execute('SELECT 1 FROM ops.v_commerce_events LIMIT 0')

        password = secrets.token_urlsafe(32)
        self.c.execute(psycopg.sql.SQL('ALTER ROLE gameops_sql_reader LOGIN PASSWORD {}').format(
            psycopg.sql.Literal(password)
        ))
        reader_url = URL.create(
            'postgresql+psycopg', username='gameops_sql_reader', password=password,
            host='127.0.0.1', port=self.port, database='gameops',
        )
        with patch('src.sql_tool.reader_engine.build_sql_reader_url', return_value=reader_url):
            engine = create_sql_reader_engine()
        self.addCleanup(engine.dispose)

        cases = (
            ("""SELECT product_code, SUM(amount_krw) AS total_krw
                FROM ops.v_commerce_events WHERE event_type = 'payment' AND status = 'succeeded'
                GROUP BY product_code""", [{'product_code': 'ADENA_GACHA_PACK', 'total_krw': 66000},
                                          {'product_code': 'DIAMOND_SMALL', 'total_krw': 3600}]),
            ("""SELECT product_code, COUNT(DISTINCT user_id) AS purchasers
                FROM ops.v_commerce_events WHERE event_type = 'payment' AND status = 'succeeded'
                GROUP BY product_code""", [{'product_code': 'ADENA_GACHA_PACK', 'purchasers': 2},
                                          {'product_code': 'DIAMOND_SMALL', 'purchasers': 2}]),
            ("""SELECT refund_reason, COUNT(*) AS refund_count, SUM(amount_krw) AS refunded_krw
                FROM ops.v_commerce_events WHERE event_type = 'refund' AND status = 'completed'
                GROUP BY refund_reason""", [
                    {'refund_reason': 'balance_complaint', 'refund_count': 2, 'refunded_krw': 16500},
                    {'refund_reason': 'purchase_regret', 'refund_count': 1, 'refunded_krw': 500},
                ]),
        )
        for sql, expected in cases:
            with self.subTest(query=sql.splitlines()[0]):
                result = execute_read_query(engine, sql)
                self.assertCountEqual(result.rows, expected)
                self.assertFalse(result.truncated)

        cutoff = "'2026-09-26 10:00:00+09:00'"
        for kind, event_id, timestamp, status, before, after in (
            ('payment', 'payment_id', 'event_at', 'succeeded', [201, 202], [203, 204, 205]),
            ('refund', 'refund_id', 'refund_completed_at', 'completed', [304], [301, 302]),
        ):
            for comparison, expected in (('<', before), ('>=', after)):
                with self.subTest(event_type=kind, comparison=comparison):
                    result = execute_read_query(engine, f"""
                        SELECT {event_id} FROM ops.v_commerce_events
                        WHERE event_type = '{kind}' AND status = '{status}'
                          AND {timestamp} {comparison} {cutoff}
                        ORDER BY {event_id}
                    """)
                    self.assertEqual(result.rows, [{event_id: value} for value in expected])

    def test_crash_where_filters_with_sql_reader(self):
        self.assertEqual(self.scalar('SHOW server_version_num'), '160014')
        self.c.execute("""
            INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id, created_at)
            VALUES (101, '2026-09-25 00:00+00', 'ios', 1, '2026-09-25 00:00+00'),
                   (102, '2026-09-25 00:00+00', 'android', 1, '2026-09-25 00:00+00');

            INSERT INTO ops.sessions (
                session_id, user_id, game_version_id, platform, started_at, ended_at, end_reason
            )
            SELECT session_id, user_id, version_id, platform, ended_at - INTERVAL '1 minute', ended_at, 'crash'
            FROM (VALUES
                (201, 101, 2, 'ios', TIMESTAMPTZ '2026-09-26 14:59:59.999999+00'),
                (202, 101, 2, 'ios', TIMESTAMPTZ '2026-09-26 15:00:00+00'),
                (203, 101, 2, 'ios', TIMESTAMPTZ '2026-09-27 14:59:59.999999+00'),
                (204, 101, 2, 'ios', TIMESTAMPTZ '2026-09-27 15:00:00+00'),
                (205, 102, 4, 'android', TIMESTAMPTZ '2026-09-27 03:00:00+00'),
                (206, 101, 1, 'ios', TIMESTAMPTZ '2026-09-27 03:00:00+00')
            ) AS sample(session_id, user_id, version_id, platform, ended_at);

            INSERT INTO ops.crash_events (
                crash_event_id, user_id, session_id, game_version_id, occurred_at, crash_code
            )
            SELECT session_id + 200, user_id, session_id, game_version_id, ended_at, 'WHERE_FILTER_TEST'
            FROM ops.sessions WHERE session_id BETWEEN 201 AND 206;
        """)
        self.apply()
        password = secrets.token_urlsafe(32)
        self.c.execute(psycopg.sql.SQL('ALTER ROLE gameops_sql_reader LOGIN PASSWORD {}').format(
            psycopg.sql.Literal(password)
        ))
        self.c.execute("ALTER ROLE gameops_sql_reader IN DATABASE gameops SET TimeZone = 'UTC'")
        reader_url = URL.create(
            'postgresql+psycopg', username='gameops_sql_reader', password=password,
            host='127.0.0.1', port=self.port, database='gameops',
        )
        with patch('src.sql_tool.reader_engine.build_sql_reader_url', return_value=reader_url):
            engine = create_sql_reader_engine()
        self.addCleanup(engine.dispose)

        with engine.connect() as connection:
            self.assertEqual(connection.scalar(text('SELECT current_user')), 'gameops_sql_reader')
            self.assertEqual(connection.scalar(text('SHOW TimeZone')), 'UTC')
            self.assertEqual(connection.scalar(text('SHOW transaction_read_only')), 'on')

        executed = []

        def record_statement(conn, cursor, statement, parameters, context, executemany):
            executed.append(statement)

        event.listen(engine, 'before_cursor_execute', record_statement)
        self.addCleanup(event.remove, engine, 'before_cursor_execute', record_statement)
        base = 'SELECT crash_event_id FROM ops.v_crash_event_details WHERE '
        platform_version = "platform = 'ios' AND version_name = '1.1.0' AND "
        cases = (
            (
                'kst_date',
                platform_version + "occurred_day_kst >= '2026-09-27' AND occurred_day_kst < '2026-09-28'",
                [402, 403],
            ),
            (
                'timestamptz',
                platform_version + "occurred_at >= '2026-09-27 00:00:00+09:00' "
                "AND occurred_at < '2026-09-28 00:00:00+09:00'",
                [402, 403],
            ),
            (
                'default_precedence',
                "platform = 'ios' OR platform = 'android' AND version_name = '1.0.0'",
                [401, 402, 403, 404, 405, 406],
            ),
            (
                'grouped_precedence',
                "(platform = 'ios' OR platform = 'android') AND version_name = '1.0.0'",
                [405, 406],
            ),
        )
        for name, condition, expected_ids in cases:
            with self.subTest(filter=name):
                executed.clear()
                sql = base + condition + ' ORDER BY crash_event_id'
                result = execute_read_query(engine, sql + ';')
                self.assertEqual(result.rows, [{'crash_event_id': event_id} for event_id in expected_ids])
                self.assertFalse(result.truncated)
                self.assertEqual(executed, [
                    'SET TRANSACTION READ ONLY',
                    "SET LOCAL statement_timeout = '5s'",
                    "SET LOCAL lock_timeout = '2s'",
                    sql,
                ])

        for relation in ('ops.crash_events', 'simulation.incident_rules', 'evaluation.incident_ground_truth'):
            with self.subTest(relation=relation):
                sql = f'SELECT 1 FROM {relation} WHERE 1 < 2'
                with self.assertRaisesRegex(SQLValidationError, '허용되지 않은 테이블 또는 뷰입니다'):
                    execute_read_query(engine, sql)
                with engine.connect() as connection, self.assertRaises(ProgrammingError) as denied:
                    connection.execute(text(sql))
                self.assertEqual(denied.exception.orig.sqlstate, '42501')

        with self.assertRaisesRegex(SQLValidationError, '허용되지 않은 SQL 구문입니다: Join'):
            execute_read_query(engine, """
                SELECT * FROM ops.v_crash_event_details JOIN ops.v_session_details
                ON v_crash_event_details.session_id = v_session_details.session_id
                WHERE occurred_day_kst >= '2026-09-27'
            """)

    def test_group_by_with_sql_reader(self):
        self.c.execute("""
            BEGIN;
            INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id)
            VALUES (101, '2026-09-26 14:59:59+00', 'ios', 1),
                   (102, '2026-09-26 14:59:59+00', 'ios', 1),
                   (103, '2026-09-26 15:00:00+00', 'android', 1);

            INSERT INTO ops.sessions (
                session_id, user_id, game_version_id, platform, started_at, ended_at, end_reason
            ) VALUES
                (201, 101, 2, 'ios', '2026-09-27 01:00+00', '2026-09-27 02:00+00', 'crash'),
                (202, 102, 2, 'ios', '2026-09-27 01:00+00', '2026-09-27 02:00+00', 'crash'),
                (203, 103, 4, 'android', '2026-09-27 01:00+00', '2026-09-27 02:00+00', 'crash');

            INSERT INTO ops.crash_events (user_id, session_id, game_version_id, occurred_at, crash_code)
            SELECT user_id, session_id, game_version_id, ended_at, 'GROUP_BY_TEST'
            FROM ops.sessions WHERE session_id BETWEEN 201 AND 203;

            INSERT INTO ops.user_characters (user_character_id, user_id, character_id, acquired_at, acquisition_source)
            SELECT id, 101, id, '2026-09-26 15:01+00', 'historical' FROM generate_series(1, 3) AS id;

            INSERT INTO ops.stage_attempts (
                stage_attempt_id, session_id, stage_id, attempted_at, ended_at, result,
                user_power_snapshot, recommended_power_snapshot, is_first_attempt, attempt_number
            ) VALUES
                (301, 201, 1, '2026-09-27 01:01+00', '2026-09-27 01:02+00', 'loss', 100, 100, true, 1),
                (302, 201, 1, '2026-09-27 01:03+00', '2026-09-27 01:04+00', 'loss', 100, 100, false, 2),
                (303, 201, 2, '2026-09-27 01:05+00', '2026-09-27 01:06+00', 'loss', 100, 100, true, 1),
                (304, 201, 2, '2026-09-27 01:07+00', '2026-09-27 01:08+00', 'win', 100, 100, false, 2);

            INSERT INTO ops.stage_party_members (stage_attempt_id, slot_number, user_character_id, character_power_snapshot)
            SELECT stage_attempt_id, user_character_id, user_character_id, 30
            FROM ops.stage_attempts CROSS JOIN ops.user_characters;
            COMMIT;
        """)
        self.apply()
        password = secrets.token_urlsafe(32)
        self.c.execute(psycopg.sql.SQL('ALTER ROLE gameops_sql_reader LOGIN PASSWORD {}').format(
            psycopg.sql.Literal(password)
        ))
        reader_url = URL.create(
            'postgresql+psycopg', username='gameops_sql_reader', password=password,
            host='127.0.0.1', port=self.port, database='gameops',
        )
        with patch('src.sql_tool.reader_engine.build_sql_reader_url', return_value=reader_url):
            engine = create_sql_reader_engine()
        self.addCleanup(engine.dispose)

        cases = (
            (
                'SELECT platform, version_name, COUNT(*) AS total FROM ops.v_crash_event_details '
                'GROUP BY platform, version_name;',
                [
                    {'platform': 'ios', 'version_name': '1.1.0', 'total': 2},
                    {'platform': 'android', 'version_name': '1.0.0', 'total': 1},
                ],
            ),
            (
                "SELECT stage_code, COUNT(*) AS total FROM ops.v_stage_attempt_details "
                "WHERE result = 'loss' GROUP BY stage_code;",
                [{'stage_code': '1-1', 'total': 2}, {'stage_code': '1-2', 'total': 1}],
            ),
            (
                'SELECT signup_day_kst, COUNT(*) AS total FROM ops.v_user_cohort_base GROUP BY signup_day_kst;',
                [
                    {'signup_day_kst': date(2026, 9, 26), 'total': 2},
                    {'signup_day_kst': date(2026, 9, 27), 'total': 1},
                ],
            ),
        )
        for sql, expected in cases:
            with self.subTest(sql=sql):
                result = execute_read_query(engine, sql)
                self.assertCountEqual(result.rows, expected)
                self.assertFalse(result.truncated)

    def test_crash_migration_rolls_back_on_acl_conflicts(self):
        self.c.execute('CREATE ROLE gameops_sql_reader NOLOGIN')
        if not self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname = 'gameops_rag_reader')"):
            self.c.execute('CREATE ROLE gameops_rag_reader NOLOGIN')
        self.c.execute('DROP VIEW ops.v_crash_event_details')
        migration = CRASH_MIGRATION.read_text(encoding='utf-8')
        defaults = 'SELECT oid, defaclacl::text FROM pg_default_acl ORDER BY oid'
        for role in ('PUBLIC', 'gameops_sql_reader', 'gameops_rag_reader'):
            with self.subTest(default_acl=role):
                self.c.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT SELECT ON TABLES TO ' + role)
                before = self.c.execute(defaults).fetchall()
                with self.assertRaisesRegex(psycopg.errors.RaiseException, 'unexpected Reader or PUBLIC SELECT'):
                    self.c.execute(migration)
                self.c.execute('ROLLBACK')
                self.assertIsNone(self.scalar("SELECT to_regclass('ops.v_crash_event_details')"))
                self.assertEqual(self.c.execute(defaults).fetchall(), before)
                self.c.execute('ALTER DEFAULT PRIVILEGES IN SCHEMA ops REVOKE SELECT ON TABLES FROM ' + role)

        self.c.execute(migration)
        self.c.execute("COMMENT ON VIEW ops.v_crash_event_details IS 'existing comment'")
        for role in ('PUBLIC', 'gameops_sql_reader', 'gameops_rag_reader'):
            with self.subTest(column_acl=role):
                self.c.execute('GRANT SELECT (crash_event_id) ON ops.v_crash_event_details TO ' + role)
                state = """
                    SELECT attacl::text, obj_description(attrelid, 'pg_class'), pg_get_viewdef(attrelid)
                    FROM pg_attribute WHERE attrelid = 'ops.v_crash_event_details'::regclass
                      AND attname = 'crash_event_id'
                """
                before = self.c.execute(state).fetchone()
                with self.assertRaisesRegex(psycopg.errors.RaiseException, 'unexpected Reader or PUBLIC SELECT'):
                    self.c.execute(migration)
                self.c.execute('ROLLBACK')
                self.assertEqual(self.c.execute(state).fetchone(), before)
                self.c.execute('REVOKE SELECT (crash_event_id) ON ops.v_crash_event_details FROM ' + role)

    def test_crash_migration_rolls_back_when_source_is_locked(self):
        self.c.execute('DROP VIEW ops.v_crash_event_details')
        with self.connect() as blocker, blocker.transaction(force_rollback=True):
            blocker.execute('LOCK TABLE ops.crash_events IN ACCESS EXCLUSIVE MODE')
            with self.assertRaises(psycopg.errors.LockNotAvailable):
                self.c.execute(CRASH_MIGRATION.read_text(encoding='utf-8'))
            self.c.execute('ROLLBACK')
            self.assertIsNone(self.scalar("SELECT to_regclass('ops.v_crash_event_details')"))

    def test_login_and_password_preserved(self):
        self.apply()
        secret = secrets.token_urlsafe(32)
        self.c.execute(psycopg.sql.SQL('ALTER ROLE gameops_sql_reader LOGIN PASSWORD {}').format(psycopg.sql.Literal(secret)))
        verifier = self.scalar("SELECT rolpassword FROM pg_authid WHERE rolname='gameops_sql_reader'")
        self.assertEqual(self.apply()['applied'], [])
        self.assertTrue(self.c.execute("SELECT rolcanlogin AND rolpassword = %s FROM pg_authid WHERE rolname='gameops_sql_reader'", (verifier,)).fetchone()[0])
        with self.connect(user='gameops_sql_reader', password=secret) as reader:
            self.assertEqual(reader.execute('SHOW transaction_read_only').fetchone()[0], 'on')
            reader.execute('SELECT 1 FROM ops.v_stage_attempt_details LIMIT 0')

    def test_admin_attributes_rejected(self):
        self.apply()
        for attribute in ('SUPERUSER', 'CREATEDB', 'CREATEROLE', 'REPLICATION', 'BYPASSRLS', 'INHERIT', 'CONNECTION LIMIT 3'):
            with self.subTest(attribute=attribute), self.c.transaction(force_rollback=True):
                self.c.execute('ALTER ROLE gameops_sql_reader ' + attribute)
                with self.assertRaises(psycopg.Error):
                    self.c.execute(r1.ROLE_FILES[0].read_text())

    def test_memberships_in_both_directions_rejected(self):
        self.apply(); self.c.execute('CREATE ROLE r1_extra NOLOGIN')
        for sql in ('GRANT r1_extra TO gameops_sql_reader', 'GRANT gameops_sql_reader TO r1_extra'):
            with self.subTest(direction=sql), self.c.transaction(force_rollback=True):
                self.c.execute(sql)
                with self.assertRaises(psycopg.Error):
                    self.c.execute(r1.ROLE_FILES[0].read_text())

    def test_extra_grants_and_ownership_rejected(self):
        self.apply()
        statements = (
            'GRANT SELECT ON ops.users TO gameops_sql_reader',
            'GRANT SELECT (user_id) ON ops.users TO gameops_sql_reader',
            'GRANT SELECT (user_id) ON ops.v_user_payment_summary TO gameops_sql_reader',
            'GRANT SELECT ON ops.v_user_payment_summary TO gameops_sql_reader WITH GRANT OPTION',
            'GRANT SELECT ON ops.v_session_details TO gameops_sql_reader WITH GRANT OPTION',
            'GRANT UPDATE ON ops.v_session_details TO gameops_sql_reader',
            'GRANT SELECT ON ops.v_user_cohort_base TO gameops_sql_reader WITH GRANT OPTION',
            'GRANT UPDATE ON ops.v_user_cohort_base TO gameops_sql_reader',
            'GRANT SELECT ON ops.v_user_cohort_base TO PUBLIC',
            'GRANT SELECT ON ops.v_crash_event_details TO gameops_sql_reader WITH GRANT OPTION',
            'GRANT UPDATE ON ops.v_crash_event_details TO gameops_sql_reader',
            'GRANT SELECT (crash_event_id) ON ops.v_crash_event_details TO gameops_sql_reader',
            'GRANT SELECT ON ops.v_crash_event_details TO PUBLIC',
            'GRANT SELECT ON ops.v_rag_knowledge_documents TO gameops_sql_reader',
            'GRANT CREATE ON SCHEMA ops TO gameops_sql_reader',
            'GRANT TEMP ON DATABASE gameops TO gameops_sql_reader',
            'GRANT CONNECT ON DATABASE postgres TO gameops_sql_reader',
            'GRANT EXECUTE ON FUNCTION ops.set_updated_at() TO gameops_sql_reader',
            'GRANT USAGE ON SEQUENCE ops.users_user_id_seq TO gameops_sql_reader',
            'ALTER TABLE ops.r1_sentinel OWNER TO gameops_sql_reader',
            'ALTER DATABASE gameops OWNER TO gameops_sql_reader',
            'ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO gameops_sql_reader',
            'GRANT SELECT ON ops.users TO PUBLIC',
            'GRANT CREATE ON DATABASE gameops TO PUBLIC',
            'ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT EXECUTE ON FUNCTIONS TO PUBLIC',
            "ALTER ROLE gameops_sql_reader SET statement_timeout='0'",
        )
        for sql in statements:
            with self.subTest(policy=sql), self.c.transaction(force_rollback=True):
                self.c.execute(sql)
                with self.assertRaises(psycopg.Error):
                    self.c.execute(r1.ROLE_FILES[0].read_text())

    def test_readonly_check_does_not_create_role(self):
        self.assertEqual(len(r1.provision(self.c)['pending']), 8)
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_sql_reader')"))

    def test_failure_rolls_back_creation_grants_and_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / r1.ROLE_FILES[-1].name
            bad.write_text('SELECT 1/0;')
            with patch.object(r1, 'ROLE_FILES', r1.ROLE_FILES[:-1] + (bad,)):
                with self.assertRaises(psycopg.Error):
                    self.apply()
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_sql_reader')"))
        self.assertTrue(self.scalar("SELECT EXISTS (SELECT FROM pg_database d CROSS JOIN LATERAL aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) a WHERE d.datname='gameops' AND a.grantee=0 AND a.privilege_type='TEMPORARY')"))
        self.assertEqual(self.scalar('SELECT value FROM ops.r1_sentinel'), 'preserved')

    def test_wrong_cluster_before_mutation(self):
        with self.assertRaises(r1.ProvisioningError):
            r1.provision(self.c, apply=True, expected_system_identifier='1')
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_sql_reader')"))

    def test_wrong_database_rejected(self):
        with self.connect('postgres') as wrong, self.assertRaises(r1.ProvisioningError):
            r1.provision(wrong, apply=True, expected_system_identifier=self.identifier)

    def test_wrong_administrator_rejected(self):
        self.apply()
        secret = secrets.token_urlsafe(32)
        self.c.execute(psycopg.sql.SQL('ALTER ROLE gameops_sql_reader LOGIN PASSWORD {}').format(psycopg.sql.Literal(secret)))
        with self.connect(user='gameops_sql_reader', password=secret) as wrong, \
             self.assertRaises((r1.ProvisioningError, psycopg.Error)):
            r1.provision(wrong, apply=True, expected_system_identifier=self.identifier)

    def test_cli_check_and_apply_with_protected_passfile(self):
        args = ['--host', '127.0.0.1', '--port', str(self.port), '--database', 'gameops', '--admin', 'gameops_admin']
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pgpass'
            path.touch(mode=0o600)
            path.write_text('127.0.0.1:' + str(self.port) + ':gameops:gameops_admin:' + self.password + '\n')
            output = io.StringIO()
            with patch.dict(os.environ, {'PGPASSFILE': str(path)}, clear=True), contextlib.redirect_stdout(output):
                self.assertEqual(r1.main(args), 0)
                self.assertEqual(r1.main(args + ['--apply', '--expected-system-identifier', self.identifier]), 0)
            self.assertNotIn(self.password, output.getvalue())
            reports = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(reports[0]['mode'], 'check')
            self.assertEqual(len(reports[1]['applied']), 8)


if __name__ == '__main__':
    if RUN_DOCKER and any(k.startswith('PG') for k in os.environ):
        sys.exit('STOP: unset libpq environment before isolated tests; values withheld')
    unittest.main(verbosity=2)
