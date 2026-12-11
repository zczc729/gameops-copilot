"""6-2A-4A 독립 unittest. .env와 pytest DB bootstrap을 사용하지 않는다.

--docker는 이 프로세스가 만든 tmpfs PostgreSQL 16에서만 실행한다.
업무 데이터 seed 및 DML 없이 빈 schema와 카탈로그/실제 조회로 권한을 검증한다.
"""
import contextlib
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

import psycopg

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
from scripts import provision_rag_reader as rag
from scripts import provision_sql_reader as sql_reader

RUN_DOCKER = '--docker' in sys.argv
if RUN_DOCKER:
    sys.argv.remove('--docker')


class UnitTests(unittest.TestCase):
    def test_reuses_existing_identity_and_target_checks(self):
        self.assertIs(rag.server_identity, sql_reader.server_identity)
        self.assertIs(rag.validate_target, sql_reader.validate_target)

    def test_apply_requires_identifier_before_sql(self):
        for identifier in (None, '', 'invalid'):
            c = MagicMock()
            with self.subTest(identifier=identifier), self.assertRaises(rag.ProvisioningError):
                rag.provision(c, apply=True, expected_system_identifier=identifier)
            c.execute.assert_not_called()

    def test_check_is_readonly(self):
        c = MagicMock()
        with patch.object(rag, 'server_identity', return_value='123'), patch.object(
                rag, 'pending_files', return_value=rag.ROLE_FILES):
            result = rag.provision(c)
        self.assertEqual(c.execute.call_args_list[0].args[0], 'SET TRANSACTION READ ONLY')
        self.assertEqual(c.execute.call_count, 2)
        self.assertEqual(result['applied'], [])

    def test_cli_rejects_libpq_override(self):
        args = ['--host', '127.0.0.1', '--port', '6543', '--database', 'gameops', '--admin', 'gameops_admin']
        with patch.dict(os.environ, {'PGHOSTADDR': 'other'}, clear=True), \
             patch.object(rag.psycopg, 'connect') as connect, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rag.main(args), 1)
        connect.assert_not_called()

    def test_cli_suppresses_secret(self):
        args = ['--host', '127.0.0.1', '--port', '6543', '--database', 'gameops', '--admin', 'gameops_admin']
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), patch.object(rag.getpass, 'getpass', return_value='test'), \
             patch.object(rag.psycopg, 'connect', side_effect=RuntimeError('SECRET_DSN')), \
             contextlib.redirect_stderr(output):
            self.assertEqual(rag.main(args), 1)
        self.assertNotIn('SECRET_DSN', output.getvalue())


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
        name = 'gameops-rag-reader-' + secrets.token_hex(6)
        env = dict(os.environ, POSTGRES_PASSWORD=cls.password)
        cls.container = cls.docker('run', '--pull=never', '-d', '--name', name,
            '--label', 'gameops.rag-reader-test=true', '--network', 'bridge',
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
        # 쓰기 대상은 setUpClass가 생성하고 ID를 대조한 새 클러스터로 고정한다.
        with self.connect('postgres') as c:
            c.execute('DROP DATABASE IF EXISTS gameops WITH (FORCE)')
            c.execute('DROP ROLE IF EXISTS gameops_rag_reader')
            c.execute('DROP ROLE IF EXISTS gameops_sql_reader')
            c.execute('DROP ROLE IF EXISTS rag_extra')
            c.execute('CREATE DATABASE gameops OWNER gameops_admin')
        self.c = self.connect()
        self.addCleanup(self.c.close)
        self.c.execute((PROJECT / 'db/schema.sql').read_text())
        # 기존 R1 완료 상태를 격리 fixture에만 준비한다. 업무 seed/DML은 실행하지 않는다.
        sql_reader.provision(self.c, apply=True, expected_system_identifier=self.identifier)

    def apply(self):
        return rag.provision(self.c, apply=True, expected_system_identifier=self.identifier)

    def scalar(self, sql):
        return self.c.execute(sql).fetchone()[0]

    def preserved_state(self):
        # 허용된 RAG ACL 추가분을 제외하고 기존 역할/소유자/공유 ACL/기본 ACL을 비교한다.
        result = []
        for sql in (
            "SELECT * FROM pg_roles WHERE rolname <> 'gameops_rag_reader' ORDER BY oid",
            """SELECT * FROM pg_db_role_setting
               WHERE setrole IS DISTINCT FROM (SELECT oid FROM pg_roles WHERE rolname='gameops_rag_reader')
               ORDER BY setdatabase,setrole""",
            "SELECT oid,defaclrole,defaclnamespace,defaclobjtype,defaclacl::text FROM pg_default_acl ORDER BY oid",
            "SELECT oid,proowner,proacl::text,pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace='ops'::regnamespace ORDER BY oid",
        ):
            result.append(self.c.execute(sql).fetchall())
        for catalog, owner, acl, extra, kind in (
            ('pg_database', 'datdba', 'datacl', 'datname', "'d'::\"char\""),
            ('pg_namespace', 'nspowner', 'nspacl', 'nspname', "'n'::\"char\""),
            ('pg_class', 'relowner', 'relacl', 'relname,relkind,reloptions',
             "(CASE WHEN c.relkind='S' THEN 'S' ELSE 'r' END)::\"char\""),
        ):
            result.append(self.c.execute(f"""
                SELECT c.oid,{owner},{extra}, ARRAY(
                    SELECT ROW(a.grantor,a.grantee,a.privilege_type,a.is_grantable)::text
                    FROM aclexplode(coalesce(c.{acl}, acldefault({kind}, c.{owner}))) a
                    WHERE a.grantee IS DISTINCT FROM (SELECT oid FROM pg_roles WHERE rolname='gameops_rag_reader')
                    ORDER BY 1
                ) FROM {catalog} c ORDER BY c.oid
            """).fetchall())
        names = self.c.execute("""SELECT n.nspname,c.relname,c.relkind FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname IN ('ops','simulation','evaluation') AND c.relkind IN ('r','S')
            ORDER BY 1,2""").fetchall()
        for schema, name, kind in names:
            projection = 'count(*)' if kind == 'r' else 'last_value,is_called'
            query = psycopg.sql.SQL('SELECT ' + projection + ' FROM {}.{}').format(
                psycopg.sql.Identifier(schema), psycopg.sql.Identifier(name))
            result.append((schema, name, self.c.execute(query).fetchall()))
        return result

    def test_readonly_check_does_not_create(self):
        before = self.preserved_state()
        self.assertEqual(len(rag.provision(self.c)['pending']), 3)
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))
        self.assertEqual(before, self.preserved_state())

    def test_creation_noop_and_existing_state_preserved(self):
        before = self.preserved_state()
        self.assertEqual(len(self.apply()['applied']), 3)
        self.assertEqual(before, self.preserved_state())
        versions = [self.c.execute(sql).fetchall() for sql in (
            "SELECT xmin::text FROM pg_authid WHERE rolname='gameops_rag_reader'",
            "SELECT xmin::text FROM pg_db_role_setting WHERE setrole='gameops_rag_reader'::regrole",
            "SELECT xmin::text FROM pg_database WHERE datname='gameops'",
            "SELECT xmin::text FROM pg_class WHERE oid='ops.v_rag_knowledge_documents'::regclass",
            "SELECT xmin::text FROM pg_namespace WHERE nspname='ops'",
        )]
        self.assertEqual(self.apply()['applied'], [])
        after = [self.c.execute(sql).fetchall() for sql in (
            "SELECT xmin::text FROM pg_authid WHERE rolname='gameops_rag_reader'",
            "SELECT xmin::text FROM pg_db_role_setting WHERE setrole='gameops_rag_reader'::regrole",
            "SELECT xmin::text FROM pg_database WHERE datname='gameops'",
            "SELECT xmin::text FROM pg_class WHERE oid='ops.v_rag_knowledge_documents'::regclass",
            "SELECT xmin::text FROM pg_namespace WHERE nspname='ops'",
        )]
        self.assertEqual(versions, after)
        self.assertEqual(before, self.preserved_state())
        self.assertEqual(sql_reader.provision(self.c, apply=True,
            expected_system_identifier=self.identifier)['applied'], [])

    def test_new_role_attributes_and_no_password(self):
        self.apply()
        self.assertEqual(self.c.execute("""SELECT rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,
            rolreplication,rolbypassrls,rolinherit,rolconnlimit,rolpassword IS NULL
            FROM pg_authid WHERE rolname='gameops_rag_reader'""").fetchone(),
            (False,False,False,False,False,False,False,2,True))

    def test_session_defaults_and_timeouts(self):
        self.apply()
        settings = self.scalar("""SELECT setconfig FROM pg_db_role_setting
            WHERE setrole='gameops_rag_reader'::regrole
              AND setdatabase=(SELECT oid FROM pg_database WHERE datname='gameops')""")
        self.assertEqual(set(settings), {'default_transaction_read_only=on', 'statement_timeout=5s',
            'lock_timeout=2s', 'idle_in_transaction_session_timeout=15s', 'search_path=ops'})

    def test_missing_grants_and_settings_repaired(self):
        self.apply()
        self.c.execute('REVOKE SELECT ON ops.v_rag_knowledge_documents FROM gameops_rag_reader')
        self.assertEqual(self.apply()['applied'], ['02_grant_rag_view.sql'])
        self.c.execute('ALTER ROLE gameops_rag_reader IN DATABASE gameops RESET lock_timeout')
        self.assertEqual(self.apply()['applied'], ['03_configure_session.sql'])
        self.assertEqual(rag.provision(self.c)['pending'], [])

    def test_all_application_relations_and_columns_effective_acl(self):
        self.apply()
        rows = self.c.execute("""SELECT n.nspname,c.relname,c.relkind,
            has_table_privilege('gameops_rag_reader',c.oid,'SELECT'),
            has_any_column_privilege('gameops_rag_reader',c.oid,'SELECT'),
            has_table_privilege('gameops_rag_reader',c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
            has_any_column_privilege('gameops_rag_reader',c.oid,'INSERT,UPDATE,REFERENCES')
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname IN ('ops','simulation','evaluation') AND c.relkind IN ('r','v','p','m','f')""").fetchall()
        self.assertGreater(len(rows), 25)
        for schema, name, kind, select, column_select, write, column_write in rows:
            with self.subTest(relation=schema + '.' + name):
                allowed = schema == 'ops' and name == 'v_rag_knowledge_documents'
                self.assertEqual((select,column_select,write,column_write),(allowed,allowed,False,False))
        self.assertFalse(self.scalar("SELECT has_database_privilege('gameops_rag_reader','gameops','CREATE,TEMP')"))
        for schema in ('simulation','evaluation'):
            self.assertFalse(self.c.execute("SELECT has_schema_privilege('gameops_rag_reader',%s,'USAGE,CREATE')",(schema,)).fetchone()[0])
        self.assertFalse(self.scalar("""SELECT EXISTS (SELECT FROM pg_class c
            WHERE c.relnamespace='ops'::regnamespace AND c.relkind='S'
            AND CASE WHEN c.relkind='S'
                THEN has_sequence_privilege('gameops_rag_reader',c.oid,'USAGE,SELECT,UPDATE')
                ELSE false END)"""))
        self.assertFalse(self.scalar("""SELECT EXISTS (SELECT FROM pg_proc p
            WHERE p.pronamespace='ops'::regnamespace
              AND has_function_privilege('gameops_rag_reader',p.oid,'EXECUTE'))"""))

    def test_actual_rag_and_sql_reader_queries_are_separate(self):
        self.apply()
        before = self.preserved_state()
        for role, allowed, denied in (
            ('gameops_rag_reader', ('ops.v_rag_knowledge_documents',),
             ('ops.knowledge_documents','ops.users','ops.cs_tickets','ops.v_user_payment_summary',
              'ops.v_stage_attempt_details','ops.v_session_details','ops.v_user_cohort_base','ops.v_crash_event_details',
              'simulation.user_profiles','evaluation.incident_ground_truth')),
            ('gameops_sql_reader', ('ops.v_user_payment_summary','ops.v_stage_attempt_details',
                                    'ops.v_session_details','ops.v_user_cohort_base','ops.v_crash_event_details'),
             ('ops.v_rag_knowledge_documents','ops.knowledge_documents','ops.crash_events',
              'simulation.incident_rules','evaluation.incident_ground_truth')),
        ):
            with self.c.transaction(force_rollback=True):
                self.c.execute(psycopg.sql.SQL('SET SESSION AUTHORIZATION {}').format(psycopg.sql.Identifier(role)))
                self.assertEqual(self.scalar('SELECT current_user'),role)
                for relation in allowed:
                    self.c.execute('SELECT * FROM ' + relation + ' LIMIT 0')
                for relation in denied:
                    with self.subTest(role=role,relation=relation), self.c.transaction(force_rollback=True):
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                            self.c.execute('SELECT * FROM ' + relation + ' LIMIT 0')
        self.assertEqual(before, self.preserved_state())

    def test_existing_sql_reader_document_access_rejected_and_preserved(self):
        for statement in (
            'GRANT SELECT ON ops.v_rag_knowledge_documents TO gameops_sql_reader',
            'GRANT SELECT(content) ON ops.v_rag_knowledge_documents TO gameops_sql_reader',
            'GRANT SELECT ON ops.knowledge_documents TO gameops_sql_reader',
            'GRANT SELECT(content) ON ops.knowledge_documents TO gameops_sql_reader',
            'GRANT pg_read_all_data TO gameops_sql_reader WITH INHERIT TRUE',
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                before = self.preserved_state()
                with self.assertRaises(psycopg.Error):
                    self.apply()
                self.assertEqual(before, self.preserved_state())
                self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))

    def test_write_and_ddl_plans_denied_without_data_changes(self):
        self.apply()
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET SESSION AUTHORIZATION gameops_rag_reader')
            # READ WRITE 트랜잭션에서 권한 자체의 차단을 검사한다. EXPLAIN은 DML을 실행하지 않는다.
            for statement in (
                'EXPLAIN INSERT INTO ops.v_rag_knowledge_documents SELECT * FROM ops.v_rag_knowledge_documents',
                'EXPLAIN UPDATE ops.v_rag_knowledge_documents SET title=title',
                'EXPLAIN DELETE FROM ops.v_rag_knowledge_documents',
                'SELECT * FROM ops.v_rag_knowledge_documents FOR UPDATE',
                'CREATE TABLE ops.rag_forbidden (id integer)',
                'CREATE TEMP TABLE rag_forbidden (id integer)',
                'SET ROLE gameops_sql_reader',
                'SET ROLE gameops_admin',
            ):
                with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                        self.c.execute(statement)

    def test_role_attributes_rejected(self):
        self.apply()
        for attribute in ('SUPERUSER','CREATEDB','CREATEROLE','REPLICATION','BYPASSRLS','INHERIT','CONNECTION LIMIT 3'):
            with self.subTest(attribute=attribute), self.c.transaction(force_rollback=True):
                self.c.execute('ALTER ROLE gameops_rag_reader ' + attribute)
                with self.assertRaises(psycopg.Error):
                    rag.provision(self.c)

    def test_memberships_and_set_role_paths_rejected(self):
        self.apply()
        self.c.execute('CREATE ROLE rag_extra NOLOGIN')
        for statement in (
            'GRANT gameops_sql_reader TO gameops_rag_reader',
            'GRANT gameops_rag_reader TO gameops_sql_reader',
            'GRANT gameops_admin TO gameops_rag_reader WITH INHERIT FALSE, SET TRUE',
            'GRANT pg_read_all_data TO gameops_rag_reader',
            'GRANT rag_extra TO gameops_rag_reader',
            'GRANT gameops_rag_reader TO rag_extra',
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                with self.assertRaises(psycopg.Error):
                    rag.provision(self.c)

    def test_extra_direct_acl_ownership_and_settings_rejected(self):
        self.apply()
        for statement in (
            'GRANT SELECT ON ops.knowledge_documents TO gameops_rag_reader',
            'GRANT SELECT(content) ON ops.knowledge_documents TO gameops_rag_reader',
            'GRANT SELECT ON ops.v_user_payment_summary TO gameops_rag_reader',
            'GRANT SELECT ON simulation.user_profiles TO gameops_rag_reader',
            'GRANT USAGE ON SCHEMA evaluation TO gameops_rag_reader',
            'GRANT UPDATE ON ops.v_rag_knowledge_documents TO gameops_rag_reader',
            'GRANT SELECT ON ops.v_rag_knowledge_documents TO gameops_rag_reader WITH GRANT OPTION',
            'GRANT SELECT(content) ON ops.v_rag_knowledge_documents TO gameops_rag_reader',
            'GRANT CREATE ON SCHEMA ops TO gameops_rag_reader',
            'GRANT TEMP ON DATABASE gameops TO gameops_rag_reader',
            'GRANT CONNECT ON DATABASE postgres TO gameops_rag_reader',
            'GRANT USAGE ON SEQUENCE ops.knowledge_documents_document_id_seq TO gameops_rag_reader',
            'GRANT EXECUTE ON FUNCTION ops.set_updated_at() TO gameops_rag_reader',
            'ALTER TABLE ops.users OWNER TO gameops_rag_reader',
            'ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO gameops_rag_reader',
            "ALTER ROLE gameops_rag_reader SET statement_timeout='0'",
            "ALTER ROLE gameops_rag_reader IN DATABASE gameops SET search_path=public",
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                with self.assertRaises(psycopg.Error):
                    rag.provision(self.c)

    def test_public_conflicts_rejected_without_shared_revoke(self):
        for statement in (
            'GRANT TEMP ON DATABASE gameops TO PUBLIC',
            'GRANT CREATE ON SCHEMA public TO PUBLIC',
            'GRANT USAGE ON SCHEMA simulation TO PUBLIC',
            'GRANT SELECT ON ops.knowledge_documents TO PUBLIC',
            'GRANT SELECT(content) ON ops.knowledge_documents TO PUBLIC',
            'GRANT UPDATE ON ops.v_rag_knowledge_documents TO PUBLIC',
            'GRANT USAGE ON SEQUENCE ops.knowledge_documents_document_id_seq TO PUBLIC',
            'GRANT EXECUTE ON FUNCTION ops.set_updated_at() TO PUBLIC',
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                before = self.preserved_state()
                with self.assertRaises(psycopg.Error) as failure:
                    self.apply()
                self.assertEqual(failure.exception.sqlstate, 'P6A01')
                self.assertEqual(before,self.preserved_state())
                self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))

    def test_public_connect_is_preserved(self):
        self.c.execute('GRANT CONNECT ON DATABASE gameops TO PUBLIC')
        before = self.preserved_state()
        self.apply()
        self.assertEqual(before, self.preserved_state())
        self.assertTrue(self.scalar("""SELECT EXISTS (SELECT FROM pg_database d,
            LATERAL aclexplode(d.datacl) a WHERE d.datname='gameops'
            AND a.grantee=0 AND a.privilege_type='CONNECT')"""))

    def test_default_acl_conflicts_rejected(self):
        for statement in (
            'ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC',
            'ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT SELECT ON TABLES TO PUBLIC',
            'ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC',
            'ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT EXECUTE ON FUNCTIONS TO PUBLIC',
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                with self.assertRaises(psycopg.Error) as failure:
                    self.apply()
                self.assertEqual(failure.exception.sqlstate, 'P6A02')

    def test_null_function_acl_includes_implicit_public_execute(self):
        with self.c.transaction(force_rollback=True):
            self.c.execute('ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO PUBLIC')
            self.c.execute("CREATE FUNCTION ops.rag_probe() RETURNS integer LANGUAGE sql AS 'SELECT 1'")
            self.c.execute('ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC')
            self.assertTrue(self.scalar("SELECT proacl IS NULL FROM pg_proc WHERE oid='ops.rag_probe()'::regprocedure"))
            with self.assertRaises(psycopg.Error) as failure:
                self.apply()
            self.assertEqual(failure.exception.sqlstate, 'P6A01')

    def test_fresh_schema_public_defaults_fail_before_creation(self):
        # 초기 PUBLIC 상태에서도 기존 R1을 자동 실행하지 않는지 확인한다.
        with self.connect('postgres') as c:
            c.execute('DROP DATABASE gameops WITH (FORCE)')
            c.execute('DROP ROLE gameops_sql_reader')
            c.execute('CREATE DATABASE gameops OWNER gameops_admin')
        self.c.close()
        self.c = self.connect()
        self.addCleanup(self.c.close)
        self.c.execute((PROJECT / 'db/schema.sql').read_text())
        before = self.preserved_state()
        with self.assertRaises(psycopg.Error):
            self.apply()
        self.assertEqual(before,self.preserved_state())
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))

    def test_view_contract_and_owner_rejected(self):
        for statement in (
            'DROP VIEW ops.v_rag_knowledge_documents',
            'ALTER VIEW ops.v_rag_knowledge_documents SET (security_invoker=true)',
            'ALTER VIEW ops.v_rag_knowledge_documents RESET (security_invoker)',
            'ALTER VIEW ops.v_rag_knowledge_documents OWNER TO gameops_sql_reader',
            'CREATE OR REPLACE VIEW ops.v_rag_knowledge_documents AS '
            'SELECT document_id,source_key,document_type,title,content,created_at,effective_at,'
            'game_version_id,platform,stage_id FROM ops.knowledge_documents WHERE false',
            'ALTER TABLE ops.knowledge_documents OWNER TO gameops_sql_reader',
            'ALTER VIEW ops.v_rag_knowledge_documents RENAME COLUMN content TO body',
            'ALTER TABLE ops.knowledge_documents ENABLE ROW LEVEL SECURITY',
            'ALTER TABLE ops.knowledge_documents FORCE ROW LEVEL SECURITY',
        ):
            with self.subTest(statement=statement), self.c.transaction(force_rollback=True):
                self.c.execute(statement)
                with self.assertRaises(psycopg.Error):
                    self.apply()

    def test_failure_rolls_back_creation_then_recovers(self):
        before = self.preserved_state()
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder)/rag.ROLE_FILES[-1].name
            bad.write_text('SELECT 1/0;')
            with patch.object(rag,'ROLE_FILES',rag.ROLE_FILES[:-1]+(bad,)):
                with self.assertRaises(psycopg.errors.DivisionByZero):
                    self.apply()
        self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))
        self.assertEqual(before,self.preserved_state())
        self.assertEqual(len(self.apply()['applied']),3)

    def test_failure_rolls_back_existing_role_repair_then_recovers(self):
        self.apply()
        self.c.execute('REVOKE SELECT ON ops.v_rag_knowledge_documents FROM gameops_rag_reader')
        self.c.execute('ALTER ROLE gameops_rag_reader IN DATABASE gameops RESET lock_timeout')
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder)/rag.ROLE_FILES[-1].name
            bad.write_text('SELECT 1/0;')
            with patch.object(rag,'ROLE_FILES',rag.ROLE_FILES[:-1]+(bad,)):
                with self.assertRaises(psycopg.errors.DivisionByZero):
                    self.apply()
        self.assertFalse(self.scalar("SELECT has_table_privilege('gameops_rag_reader','ops.v_rag_knowledge_documents','SELECT')"))
        self.assertEqual(len(self.apply()['applied']),2)

    def test_postcondition_failure_rolls_back_then_recovers(self):
        for extra_sql in ('SELECT 1;',
                          rag.ROLE_FILES[-1].read_text() + '\nGRANT SELECT ON ops.users TO gameops_rag_reader;'):
            with self.subTest(extra_sql=extra_sql), tempfile.TemporaryDirectory() as folder:
                bad = Path(folder) / rag.ROLE_FILES[-1].name
                bad.write_text(extra_sql)
                with patch.object(rag, 'ROLE_FILES', rag.ROLE_FILES[:-1] + (bad,)):
                    with self.assertRaises((rag.ProvisioningError, psycopg.Error)):
                        self.apply()
                self.assertFalse(self.scalar("SELECT EXISTS (SELECT FROM pg_roles WHERE rolname='gameops_rag_reader')"))
        self.assertEqual(len(self.apply()['applied']), 3)

    def test_wrong_cluster_database_and_session_rejected(self):
        with self.assertRaises(rag.ProvisioningError):
            rag.provision(self.c,apply=True,expected_system_identifier='1')
        with self.connect('postgres') as c, self.assertRaises(rag.ProvisioningError):
            rag.provision(c,apply=True,expected_system_identifier=self.identifier)
        self.apply()
        with self.c.transaction(force_rollback=True):
            self.c.execute('SET SESSION AUTHORIZATION gameops_rag_reader')
            with self.assertRaises((rag.ProvisioningError,psycopg.Error)):
                rag.provision(self.c)

    def test_cli_entrypoint_check_apply_and_noop(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'pgpass'
            path.touch(mode=0o600)
            path.write_text('127.0.0.1:' + str(self.port) + ':gameops:gameops_admin:' + self.password + '\n')
            env = dict(os.environ,PGPASSFILE=str(path),PYTHONDONTWRITEBYTECODE='1')
            command = [sys.executable,'-B',str(PROJECT/'scripts/provision_rag_reader.py'),
                '--host','127.0.0.1','--port',str(self.port),'--database','gameops','--admin','gameops_admin']
            reports = []
            for flags in ([],['--apply','--expected-system-identifier',self.identifier],
                          ['--apply','--expected-system-identifier',self.identifier]):
                result = subprocess.run(command+flags,capture_output=True,text=True,env=env,timeout=15)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertNotIn(self.password,result.stdout+result.stderr)
                reports.append(json.loads(result.stdout))
            self.assertEqual(len(reports[0]['pending']),3)
            self.assertEqual(len(reports[1]['applied']),3)
            self.assertEqual(reports[2]['applied'],[])

    def test_concurrent_provisioning_serialized(self):
        from concurrent.futures import ThreadPoolExecutor

        def run():
            with self.connect() as c:
                return rag.provision(c,apply=True,expected_system_identifier=self.identifier)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(),range(2)))
        self.assertEqual(sorted(len(r['applied']) for r in results),[0,3])
        self.assertEqual(rag.provision(self.c)['pending'],[])


if __name__ == '__main__':
    if RUN_DOCKER and any(k.startswith('PG') for k in os.environ):
        sys.exit('STOP: unset libpq environment before isolated tests; values withheld')
    unittest.main(verbosity=2)
