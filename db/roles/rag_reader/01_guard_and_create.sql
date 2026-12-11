-- 6-2A-4A. provision_rag_reader.py가 단일 트랜잭션으로 실행한다.
-- READ ONLY 검사에서는 역할을 만들지 않는다. 공유 ACL은 변경하지 않는다.
DO $rag_guard$
DECLARE
    reader_oid oid;
    admin_oid oid;
    database_oid oid;
    view_oid oid;
    expected_definition text;
    actual_definition text;
    saved_path text;
BEGIN
    IF current_database() <> 'gameops'
       OR session_user <> 'gameops_admin' OR current_user <> session_user
       OR current_setting('server_version_num')::int NOT BETWEEN 160000 AND 169999
       OR pg_is_in_recovery() THEN
        RAISE EXCEPTION 'RAG: wrong database, administrator, version or recovery state';
    END IF;
    SELECT oid INTO admin_oid FROM pg_roles WHERE rolname = 'gameops_admin' AND rolsuper;
    SELECT oid INTO database_oid FROM pg_database
      WHERE datname = 'gameops' AND datdba = admin_oid AND datallowconn;
    IF admin_oid IS NULL OR database_oid IS NULL THEN
        RAISE EXCEPTION 'RAG: administrator or database owner differs';
    END IF;
    IF (SELECT count(*) FROM pg_namespace
        WHERE nspname IN ('ops', 'simulation', 'evaluation') AND nspowner = admin_oid) <> 3 THEN
        RAISE EXCEPTION 'RAG: expected administrator-owned schemas are required';
    END IF;
    SELECT c.oid INTO view_oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'ops' AND c.relname = 'v_rag_knowledge_documents'
        AND c.relkind = 'v' AND c.relowner = admin_oid
        AND c.reloptions = ARRAY['security_invoker=false'];
    IF view_oid IS NULL OR NOT EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'ops' AND c.relname = 'knowledge_documents' AND c.relkind = 'r'
          AND c.relowner = admin_oid AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity
          AND has_table_privilege(admin_oid, c.oid, 'SELECT')
    ) THEN
        RAISE EXCEPTION 'RAG: review View/source owner, invoker option, source SELECT and RLS';
    END IF;
    -- pg_get_viewdef의 스키마 생략이 호출자 search_path에 영향받지 않도록 한다.
    -- 정의를 읽은 직후 복원한다.
    expected_definition := 'SELECT document_id, source_key, document_type, title, content,
        created_at, effective_at, game_version_id, platform, stage_id
        FROM ops.knowledge_documents;';
    saved_path := current_setting('search_path');
    PERFORM set_config('search_path', 'pg_catalog', true);
    actual_definition := pg_get_viewdef(view_oid, false);
    PERFORM set_config('search_path', saved_path, true);
    IF regexp_replace(actual_definition, '\s', '', 'g') <>
       regexp_replace(expected_definition, '\s', '', 'g') THEN
        RAISE EXCEPTION 'RAG: View definition differs from the reviewed direct projection';
    END IF;

    -- PUBLIC의 효과는 개별 역할 REVOKE로 차단할 수 없다. 발견하면 적용 전에 중단한다.
    IF EXISTS (
        SELECT FROM pg_database d
        CROSS JOIN LATERAL aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
        WHERE d.oid = database_oid AND a.grantee = 0
          AND (a.privilege_type <> 'CONNECT' OR a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a
        WHERE a.grantee = 0 AND NOT (n.nspname IN ('ops', 'public', 'pg_catalog', 'information_schema')
            AND a.privilege_type = 'USAGE' AND NOT a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL aclexplode(c.relacl) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
    ) OR EXISTS (
        SELECT FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL aclexplode(t.attacl) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
    ) OR EXISTS (
        SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
    ) THEN
        RAISE EXCEPTION 'RAG: PUBLIC privilege conflict; shared ACL requires separate impact review'
            USING ERRCODE = 'P6A01';
    END IF;
    IF EXISTS (
        SELECT FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE a.grantee = 0 AND NOT (d.defaclobjtype = 'T'
            AND a.privilege_type = 'USAGE' AND NOT a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_roles r LEFT JOIN pg_default_acl d
          ON d.defaclrole = r.oid AND d.defaclnamespace = 0 AND d.defaclobjtype = 'f'
        CROSS JOIN LATERAL aclexplode(coalesce(d.defaclacl, acldefault('f', r.oid))) a
        WHERE r.oid = admin_oid AND a.grantee = 0
    ) THEN
        RAISE EXCEPTION 'RAG: future PUBLIC grant conflict; review creator default ACL separately'
            USING ERRCODE = 'P6A02';
    END IF;

    -- 기존 SQL Reader에 이미 문서 권한이 유입된 경우에도 자동 회수하지 않는다.
    IF EXISTS (
        SELECT FROM pg_roles r WHERE r.rolname = 'gameops_sql_reader'
          AND (has_table_privilege(r.oid, view_oid, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
               OR has_any_column_privilege(r.oid, view_oid, 'SELECT,INSERT,UPDATE,REFERENCES')
               OR has_table_privilege(r.oid, 'ops.knowledge_documents', 'SELECT')
               OR has_any_column_privilege(r.oid, 'ops.knowledge_documents', 'SELECT'))
    ) THEN
        RAISE EXCEPTION 'RAG: SQL Reader already has document privileges; review role separation';
    END IF;

    SELECT oid INTO reader_oid FROM pg_roles WHERE rolname = 'gameops_rag_reader';
    IF reader_oid IS NOT NULL THEN
        IF EXISTS (SELECT FROM pg_roles WHERE oid = reader_oid AND (rolsuper OR rolcreatedb
                   OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit OR rolconnlimit <> 2)) THEN
            RAISE EXCEPTION 'RAG: unexpected Reader role attributes';
        END IF;
        -- NOINHERIT만으로 SET ROLE 경로가 사라지지 않는다. 양방향 멤버십을 거부한다.
        IF EXISTS (SELECT FROM pg_auth_members WHERE member = reader_oid OR roleid = reader_oid) THEN
            RAISE EXCEPTION 'RAG: unexpected Reader membership';
        END IF;
        IF EXISTS (
            SELECT FROM pg_shdepend d WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = reader_oid
              AND NOT (d.deptype = 'a' AND (
                  (d.dbid = 0 AND d.classid = 'pg_database'::regclass AND d.objid = database_oid)
                  OR (d.dbid = database_oid AND d.classid = 'pg_namespace'::regclass
                      AND d.objid = 'ops'::regnamespace)
                  OR (d.dbid = database_oid AND d.classid = 'pg_class'::regclass
                      AND d.objid = view_oid AND d.objsubid = 0)))
        ) THEN
            RAISE EXCEPTION 'RAG: unexpected ownership, grant, default ACL or cross-database dependency';
        END IF;
        IF EXISTS (
            WITH allowed_acl AS (
                SELECT 'CONNECT' AS allowed, datacl AS acl FROM pg_database WHERE oid = database_oid
                UNION ALL SELECT 'USAGE', nspacl FROM pg_namespace WHERE oid = 'ops'::regnamespace
                UNION ALL SELECT 'SELECT', relacl FROM pg_class WHERE oid = view_oid
            )
            SELECT FROM allowed_acl x CROSS JOIN LATERAL aclexplode(x.acl) a
            WHERE (a.grantee = reader_oid AND (a.privilege_type <> x.allowed OR a.is_grantable))
               OR a.grantor = reader_oid
        ) OR EXISTS (
            SELECT FROM pg_attribute t CROSS JOIN LATERAL aclexplode(t.attacl) a
            WHERE a.grantee = reader_oid OR a.grantor = reader_oid
        ) THEN
            RAISE EXCEPTION 'RAG: unexpected Reader ACL or grant option';
        END IF;
        IF EXISTS (
            SELECT FROM pg_db_role_setting s CROSS JOIN LATERAL unnest(s.setconfig) x(setting)
            WHERE s.setrole = reader_oid AND NOT (s.setdatabase = database_oid AND x.setting IN (
                'default_transaction_read_only=on', 'statement_timeout=5s', 'lock_timeout=2s',
                'idle_in_transaction_session_timeout=15s', 'search_path=ops'))
        ) THEN
            RAISE EXCEPTION 'RAG: conflicting Reader session settings';
        END IF;
        -- 실제 유효 권한도 검사한다. 컬럼 권한과 schema USAGE 유무를 독립적으로 확인한다.
        IF has_database_privilege(reader_oid, database_oid, 'CREATE,TEMPORARY') OR EXISTS (
            SELECT FROM pg_namespace n WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND (has_schema_privilege(reader_oid, n.oid, 'CREATE')
                   OR (n.nspname NOT IN ('ops', 'public') AND has_schema_privilege(reader_oid, n.oid, 'USAGE')))
        ) OR EXISTS (
            SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND (has_table_privilege(reader_oid, c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
                   OR has_any_column_privilege(reader_oid, c.oid, 'INSERT,UPDATE,REFERENCES')
                   OR (c.oid <> view_oid AND (has_table_privilege(reader_oid, c.oid, 'SELECT')
                       OR has_any_column_privilege(reader_oid, c.oid, 'SELECT'))))
        ) OR EXISTS (
            SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND c.relkind = 'S'
              -- WHERE의 평가 순서에 의존하지 않고 시퀀스에만 함수를 적용한다.
              AND CASE WHEN c.relkind = 'S'
                  THEN has_sequence_privilege(reader_oid, c.oid, 'USAGE,SELECT,UPDATE') ELSE false END
        ) OR EXISTS (
            SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND has_function_privilege(reader_oid, p.oid, 'EXECUTE')
        ) THEN
            RAISE EXCEPTION 'RAG: effective privileges exceed the RAG View allowlist';
        END IF;
    ELSIF current_setting('transaction_read_only') = 'off' THEN
        CREATE ROLE gameops_rag_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 2;
    END IF;
END
$rag_guard$;
