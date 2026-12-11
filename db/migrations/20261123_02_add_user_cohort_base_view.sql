-- Existing databases only. Run against an explicitly reviewed target.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
-- Reader grants are managed separately.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE OR REPLACE VIEW ops.v_user_cohort_base AS
SELECT
    u.user_id,
    u.platform,
    u.signup_at,
    (u.signup_at AT TIME ZONE 'Asia/Seoul')::DATE AS signup_day_kst,
    (u.signup_at AT TIME ZONE 'Asia/Seoul')::DATE + 1 AS d1_day_kst,
    u.account_level,
    st.stage_code AS current_stage_code,
    u.current_power,
    u.last_login_at
FROM ops.users u
JOIN ops.stages st
  ON st.stage_id = u.current_stage_id;

COMMENT ON VIEW ops.v_user_cohort_base IS
'가입 코호트 분석용 사용자당 한 행. 계정 레벨·스테이지·전투력은 조회 시점의 현재 상태다.';

COMMENT ON COLUMN ops.v_user_cohort_base.d1_day_kst IS
'서울 기준 가입 날짜의 다음 달력 날짜. 세션의 started_day_kst와 비교하는 날짜 키다.';

-- 기본 또는 기존 ACL이 신규 뷰를 노출하면 전체 트랜잭션을 중단한다.
DO $cohort_guard$
DECLARE
    cohort_view regclass := 'ops.v_user_cohort_base'::regclass;
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles r
        WHERE r.rolname IN ('gameops_sql_reader', 'gameops_rag_reader')
          AND has_any_column_privilege(r.oid, cohort_view, 'SELECT')
    ) OR EXISTS (
        SELECT
        FROM (
            SELECT relacl AS acl FROM pg_class WHERE oid = cohort_view
            UNION ALL
            SELECT attacl FROM pg_attribute WHERE attrelid = cohort_view
        ) AS privileges
        CROSS JOIN LATERAL aclexplode(privileges.acl) AS a
        WHERE a.grantee = 0 AND a.privilege_type = 'SELECT'
    ) THEN
        RAISE EXCEPTION 'ops.v_user_cohort_base: unexpected Reader or PUBLIC SELECT; review default and existing ACLs';
    END IF;
END
$cohort_guard$;

COMMIT;
