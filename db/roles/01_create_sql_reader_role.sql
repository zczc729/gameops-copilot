-- 6-1G-R1: 생성 전 검사와 기존 Reader 검사. 비밀번호/LOGIN은 변경하지 않는다.
-- 지원 계약: PostgreSQL 16, gameops, gameops_admin. 예상 밖 상태는 자동 정리하지 않는다.
-- 실행기는 전체 01~08을 단일 트랜잭션으로 실행한다.
-- READ ONLY에서는 검사만 하며, 역할이 없어도 생성하지 않는다.
DO $reader_guard$
DECLARE
    reader_oid oid;
    admin_oid oid;
    database_oid oid;
    view_oids oid[];
    function_oids oid[];
BEGIN
    IF current_database() <> 'gameops'
       OR session_user <> 'gameops_admin' OR current_user <> session_user
       OR current_setting('server_version_num')::int NOT BETWEEN 160000 AND 169999
       OR pg_is_in_recovery() THEN
        RAISE EXCEPTION 'R1: wrong database, administrator, version or recovery state';
    END IF;
    SELECT oid INTO admin_oid FROM pg_roles WHERE rolname = 'gameops_admin' AND rolsuper;
    SELECT oid INTO database_oid FROM pg_database
      WHERE datname = 'gameops' AND datdba = admin_oid AND datallowconn;
    IF admin_oid IS NULL OR database_oid IS NULL THEN
        RAISE EXCEPTION 'R1: administrator or database owner differs';
    END IF;
    -- 실행기는 활성 RAG 역할의 전체 4A 계약을 먼저 검사한다.
    IF EXISTS (SELECT FROM pg_roles WHERE rolcanlogin
               AND rolname NOT IN ('gameops_admin', 'gameops_sql_reader', 'gameops_rag_reader')) THEN
        RAISE EXCEPTION 'R1: other LOGIN roles require a PUBLIC privilege impact review';
    END IF;
    IF (SELECT count(*) FROM pg_namespace
        WHERE nspname IN ('ops', 'simulation', 'evaluation') AND nspowner = admin_oid) <> 3
       OR EXISTS (SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE n.nspname IN ('ops', 'simulation', 'evaluation') AND c.relowner <> admin_oid)
       OR EXISTS (SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname IN ('ops', 'simulation', 'evaluation') AND p.proowner <> admin_oid) THEN
        RAISE EXCEPTION 'R1: schema or object ownership differs';
    END IF;
    SELECT array_agg(c.oid) INTO view_oids
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'ops' AND c.relkind = 'v' AND c.reloptions IS NULL
        AND c.relname IN (
            'v_user_payment_summary', 'v_stage_attempt_details', 'v_session_details',
            'v_user_cohort_base', 'v_crash_event_details', 'v_commerce_events'
        );
    SELECT array_agg(p.oid) INTO function_oids
      FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
      WHERE n.nspname = 'ops' AND p.pronargs = 0 AND NOT p.prosecdef
        AND p.prorettype = 'trigger'::regtype AND p.prokind = 'f'
        AND p.proname IN ('apply_growth_event', 'apply_resource_transaction',
          'check_stage_party_size', 'set_updated_at', 'validate_crash_event',
          'validate_party_member_owner', 'validate_payment_amount', 'validate_refund',
          'validate_session_context', 'validate_stage_attempt');
    IF coalesce(cardinality(view_oids), 0) <> 6 OR coalesce(cardinality(function_oids), 0) <> 10 THEN
        RAISE EXCEPTION 'R1: initialize the expected schema before provisioning';
    END IF;
    -- PUBLIC의 초기 CONNECT/TEMP와 기존 함수 10개 EXECUTE만 회수 대상으로 허용한다.
    IF EXISTS (
        SELECT FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a
        WHERE a.grantee = 0 AND NOT (n.nspname IN ('public', 'pg_catalog', 'information_schema')
              AND a.privilege_type = 'USAGE' AND NOT a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) a
        WHERE d.oid = database_oid AND a.grantee = 0
          AND (a.privilege_type NOT IN ('CONNECT', 'TEMPORARY') OR a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        CROSS JOIN LATERAL aclexplode(c.relacl) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
    ) OR EXISTS (
        SELECT FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace CROSS JOIN LATERAL aclexplode(t.attacl) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
    ) OR EXISTS (
        SELECT FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND a.grantee = 0
          AND NOT (p.oid = ANY(function_oids) AND a.privilege_type = 'EXECUTE' AND NOT a.is_grantable)
    ) OR EXISTS (
        SELECT FROM pg_default_acl d CROSS JOIN LATERAL aclexplode(d.defaclacl) a
        WHERE a.grantee = 0 AND NOT (d.defaclrole = admin_oid AND d.defaclnamespace = 0
            AND d.defaclobjtype = 'f' AND a.privilege_type = 'EXECUTE' AND NOT a.is_grantable)
    ) THEN
        RAISE EXCEPTION 'R1: unexpected PUBLIC or future-object grant';
    END IF;
    SELECT oid INTO reader_oid FROM pg_roles WHERE rolname = 'gameops_sql_reader';
    IF reader_oid IS NOT NULL THEN
        IF EXISTS (SELECT FROM pg_roles WHERE oid = reader_oid AND (rolsuper OR rolcreatedb
                   OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit OR rolconnlimit <> 2)) THEN
            RAISE EXCEPTION 'R1: unexpected Reader role attributes';
        END IF;
        IF EXISTS (SELECT FROM pg_auth_members WHERE member = reader_oid OR roleid = reader_oid) THEN
            RAISE EXCEPTION 'R1: unexpected Reader membership';
        END IF;
        -- 소유권, 다른 DB ACL, 기본 ACL, RLS 정책 등 알려진 ACL 참조 외의 의존성은 거부한다.
        IF EXISTS (
            SELECT FROM pg_shdepend d WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = reader_oid
              AND NOT (d.deptype = 'a' AND (
                  (d.dbid = 0 AND d.classid = 'pg_database'::regclass AND d.objid = database_oid)
                  OR (d.dbid = database_oid AND d.classid = 'pg_namespace'::regclass
                      AND d.objid = 'ops'::regnamespace)
                  OR (d.dbid = database_oid AND d.classid = 'pg_class'::regclass
                      AND d.objid = ANY(view_oids) AND d.objsubid = 0)))
        ) THEN
            RAISE EXCEPTION 'R1: unexpected Reader ownership, grant or cross-database dependency';
        END IF;
        IF EXISTS (
            WITH allowed_acl AS (
                SELECT 'CONNECT' AS allowed, datacl AS acl FROM pg_database WHERE oid = database_oid
                UNION ALL SELECT 'USAGE', nspacl FROM pg_namespace WHERE oid = 'ops'::regnamespace
                UNION ALL SELECT 'SELECT', relacl FROM pg_class WHERE oid = ANY(view_oids)
            )
            SELECT FROM allowed_acl x CROSS JOIN LATERAL aclexplode(x.acl) a
            WHERE (a.grantee = reader_oid AND (a.privilege_type <> x.allowed OR a.is_grantable))
               OR a.grantor = reader_oid
        ) OR EXISTS (
            SELECT FROM pg_attribute t CROSS JOIN LATERAL aclexplode(t.attacl) a
            WHERE a.grantee = reader_oid OR a.grantor = reader_oid
        ) THEN
            RAISE EXCEPTION 'R1: unexpected Reader ACL or grant option';
        END IF;
        IF EXISTS (
            SELECT FROM pg_db_role_setting s CROSS JOIN LATERAL unnest(s.setconfig) x(setting)
            WHERE s.setrole = reader_oid AND NOT (s.setdatabase = database_oid AND x.setting IN (
                'default_transaction_read_only=on', 'statement_timeout=5s', 'lock_timeout=2s',
                'idle_in_transaction_session_timeout=15s', 'search_path=ops'))
        ) THEN
            RAISE EXCEPTION 'R1: conflicting Reader session settings';
        END IF;
    ELSIF current_setting('transaction_read_only') = 'off' THEN
        CREATE ROLE gameops_sql_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
            NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 2;
    END IF;
END
$reader_guard$;
