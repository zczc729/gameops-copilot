"""새 tmpfs PostgreSQL 16.14에서만 실행하는 정합성 복구 독립 테스트.

실행: gameops/bin/python -B tests/rag/check_document_reconciliation.py --docker
.env·pytest conftest를 읽지 않으며 기존 운영 DB에 접속하지 않는다.
"""
import hashlib
import json
from pathlib import Path
import sys
import unittest

import psycopg
from psycopg.types.json import Jsonb

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_rag_reader_provisioning as base
from scripts import provision_rag_reader as rag
from scripts import provision_sql_reader as sql_reader

REPORT = PROJECT / 'reports/rag_document_reconciliation_20261113'
MIGRATION = PROJECT / 'db/migrations/20261113_01_reconcile_rag_knowledge_documents.sql'
RESTORE = REPORT / '20261113_01_restore_rag_knowledge_documents.sql'
RUN_DOCKER = base.RUN_DOCKER


@unittest.skipUnless(RUN_DOCKER, 'requires --docker and an independent cluster')
class ReconciliationTests(unittest.TestCase):
    container = None
    docker = classmethod(base.IsolatedPostgresTests.docker.__func__)
    connect = classmethod(base.IsolatedPostgresTests.connect.__func__)
    remove_container = classmethod(base.IsolatedPostgresTests.remove_container.__func__)
    setUpClass = classmethod(base.IsolatedPostgresTests.setUpClass.__func__)

    def setUp(self):
        base.IsolatedPostgresTests.setUp(self)
        self.assertEqual(self.c.execute('SHOW server_version_num').fetchone()[0], '160014')
        self.c.execute((PROJECT / 'db/seed_master_data.sql').read_text())
        self.c.execute((PROJECT / 'db/seed_scenarios.sql').read_text())
        rag.provision(self.c, apply=True, expected_system_identifier=self.identifier)
        self.c.execute("SELECT set_config('gameops.expected_system_identifier',%s,false)", (self.identifier,))
        self.c.execute("SET gameops.rag_key_reference_reviewed='canonical-20261113'")
        self.canonical = self.rows()
        # 실제 시드 실행 결과를 마이그레이션 전후 비교의 기준으로 삼는다.
        self.before = [r['before_row'] for r in json.loads((REPORT / 'read_only_evidence.json').read_text())['results'][0]]
        self.load_legacy()

    def rows(self):
        return self.c.execute('SELECT jsonb_agg(to_jsonb(d) ORDER BY document_id) FROM ops.knowledge_documents d').fetchone()[0]

    def sequence(self):
        return self.c.execute('SELECT last_value,is_called FROM ops.knowledge_documents_document_id_seq').fetchone()

    def load_legacy(self):
        self.c.execute('''UPDATE ops.knowledge_documents d SET
            content=e.content,created_at=e.created_at,effective_at=e.effective_at,source_key=e.source_key
            FROM jsonb_populate_recordset(NULL::ops.knowledge_documents,%s) e WHERE d.document_id=e.document_id''', (Jsonb(self.before),))

    def apply(self, path=MIGRATION):
        self.c.execute(path.read_text(), prepare=False)

    def reject(self, path=MIGRATION):
        before,seq=self.rows(),self.sequence()
        with self.assertRaises(psycopg.Error):
            self.apply(path)
        self.c.execute('ROLLBACK')
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.sequence(),seq)

    def test_exact_seed_and_view_and_scope(self):
        before,seq=self.rows(),self.sequence()
        self.apply()
        self.assertEqual(self.rows(),self.canonical)  # 본문·NULL을 포함한 10개 컬럼 비교
        self.assertEqual(self.sequence(),seq)
        after=self.rows()
        self.assertEqual([a['document_id'] for a,b in zip(after,before) if a!=b],[3,4,6])
        allowed={3:{'content','created_at','effective_at','source_key'},4:{'content','created_at','effective_at','source_key'},6:{'content'}}
        for a,b in zip(after,before):
            self.assertEqual({k for k in a if a[k]!=b[k]},allowed.get(a['document_id'],set()))
        self.assertEqual(self.c.execute('SELECT jsonb_agg(to_jsonb(v) ORDER BY document_id) FROM ops.v_rag_knowledge_documents v').fetchone()[0],after)

    def test_reexecution_no_update(self):
        self.apply()
        versions=self.c.execute('SELECT document_id,xmin::text FROM ops.knowledge_documents ORDER BY 1').fetchall()
        self.apply()
        self.assertEqual(self.c.execute('SELECT document_id,xmin::text FROM ops.knowledge_documents ORDER BY 1').fetchall(),versions)

    def test_already_canonical(self):
        self.c.execute('''UPDATE ops.knowledge_documents d SET content=e.content,created_at=e.created_at,effective_at=e.effective_at,source_key=e.source_key
            FROM jsonb_populate_recordset(NULL::ops.knowledge_documents,%s) e WHERE d.document_id=e.document_id''',(Jsonb(self.canonical),))
        versions=self.c.execute('SELECT xmin::text FROM ops.knowledge_documents ORDER BY document_id').fetchall()
        self.apply()
        self.assertEqual(self.c.execute('SELECT xmin::text FROM ops.knowledge_documents ORDER BY document_id').fetchall(),versions)

    def test_legacy_canonical_duplicate_rejected(self):
        self.c.execute('''INSERT INTO ops.knowledge_documents (document_type,title,content,created_at,source_key)
            VALUES ('incident_notice','duplicate','duplicate',now(),'incident-2026-09-26-ios-stage-1-3-crash')''')
        self.reject()

    def test_modified_content_rejected(self):
        self.c.execute("UPDATE ops.knowledge_documents SET content=content||'unexpected' WHERE document_id=6")
        self.reject()

    def test_unrelated_document_change_rejected(self):
        self.c.execute("UPDATE ops.knowledge_documents SET title='unexpected' WHERE document_id=1")
        self.reject()

    def test_partial_canonical_rejected(self):
        self.c.execute("UPDATE ops.knowledge_documents SET source_key='incident-2026-09-26-ios-stage-1-3-crash' WHERE document_id=3")
        self.reject()

    def test_missing_document_rejected(self):
        self.c.execute('DELETE FROM ops.knowledge_documents WHERE document_id=5')
        self.reject()

    def test_failure_after_update_rolls_back(self):
        # UPDATE 이후 View 검증 실패를 유도해 전체 rollback을 확인한다.
        self.c.execute('''CREATE OR REPLACE VIEW ops.v_rag_knowledge_documents AS
            SELECT document_id,source_key,document_type,title,content,created_at,effective_at,game_version_id,platform,stage_id
            FROM ops.knowledge_documents WHERE document_id<>6''')
        self.reject()

    def test_cluster_and_reference_review_required(self):
        self.c.execute("SET gameops.expected_system_identifier='0'")
        self.reject()
        self.c.execute("SELECT set_config('gameops.expected_system_identifier',%s,false)",(self.identifier,))
        self.c.execute("SET gameops.rag_key_reference_reviewed='not-reviewed'")
        self.reject()

    def test_new_fk_reference_rejected(self):
        self.c.execute('CREATE TABLE ops.key_consumer(key text REFERENCES ops.knowledge_documents(source_key))')
        self.reject()

    def test_lock_conflict_rejected(self):
        with self.connect() as blocker:
            blocker.execute('BEGIN')
            blocker.execute('LOCK TABLE ops.knowledge_documents IN ROW EXCLUSIVE MODE')
            try: self.reject()
            finally: blocker.execute('ROLLBACK')

    def test_backup_verify_restore_and_restore_noop(self):
        seq=self.sequence()
        cur=self.c.execute((REPORT/'backup_read_only.sql').read_text(),prepare=False)
        backup=None
        while True:
            if cur.description: backup=cur.fetchone()[0]
            if not cur.nextset(): break
        self.assertEqual(backup['rows'],self.rows())
        self.assertEqual(backup['system_identifier'],self.identifier)
        self.apply()
        cur=self.c.execute((REPORT/'verify_canonical_read_only.sql').read_text(),prepare=False)
        results=[]
        while True:
            if cur.description: results.append(cur.fetchall())
            if not cur.nextset():break
        self.assertTrue(all(not row[3] for row in results[0]))
        self.assertEqual(results[1],[(6,6,6)])
        self.assertEqual(results[2],[])
        self.apply(RESTORE)
        self.assertEqual(self.rows(),backup['rows'])
        self.assertEqual(self.sequence(),seq)
        versions=self.c.execute('SELECT xmin::text FROM ops.knowledge_documents ORDER BY document_id').fetchall()
        self.apply(RESTORE)
        self.assertEqual(self.c.execute('SELECT xmin::text FROM ops.knowledge_documents ORDER BY document_id').fetchall(),versions)

    def test_restore_refuses_later_changes(self):
        self.apply()
        self.c.execute("UPDATE ops.knowledge_documents SET content=content||'new edit' WHERE document_id=3")
        self.reject(RESTORE)

    def test_reader_contract_and_other_tables_preserved(self):
        def snapshot():
            values=[]
            for q in ["SELECT oid,relowner,relacl::text,reloptions FROM pg_class WHERE relnamespace IN ('ops'::regnamespace,'simulation'::regnamespace,'evaluation'::regnamespace) ORDER BY oid",
                      "SELECT oid,rolname,rolcanlogin,rolinherit,rolconnlimit,rolconfig FROM pg_roles WHERE rolname IN ('gameops_sql_reader','gameops_rag_reader') ORDER BY oid",
                      'SELECT setdatabase,setrole,setconfig FROM pg_db_role_setting ORDER BY 1,2',
                      'SELECT * FROM pg_hba_file_rules ORDER BY rule_number']:
                values.append(self.c.execute(q).fetchall())
            for name, in self.c.execute("SELECT schemaname||'.'||tablename FROM pg_tables WHERE schemaname IN ('ops','simulation','evaluation') AND tablename<>'knowledge_documents' ORDER BY 1").fetchall():
                values.append(self.c.execute('SELECT jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text) FROM '+name+' t').fetchone())
            return values
        before=snapshot()
        self.apply()
        self.assertEqual(snapshot(),before)
        self.assertFalse(sql_reader.pending_files(self.c))
        self.assertFalse(rag.pending_files(self.c))
        for role,allowed,denied in [('gameops_sql_reader','ops.v_stage_attempt_details','ops.v_rag_knowledge_documents'),('gameops_rag_reader','ops.v_rag_knowledge_documents','ops.v_stage_attempt_details')]:
            self.c.execute('SET SESSION AUTHORIZATION '+role)
            try:
                self.c.execute('SELECT * FROM '+allowed+' LIMIT 1')
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):self.c.execute('SELECT * FROM '+denied+' LIMIT 1')
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):self.c.execute('SELECT * FROM ops.knowledge_documents LIMIT 1')
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):self.c.execute("UPDATE ops.v_rag_knowledge_documents SET title='forbidden'")
            finally:self.c.execute('RESET SESSION AUTHORIZATION')


if __name__ == '__main__':
    unittest.main(verbosity=2)
