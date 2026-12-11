-- Existing databases only. Run against an explicitly reviewed target.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
-- Reader grants are managed separately.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE OR REPLACE VIEW ops.v_crash_event_details AS
SELECT
    ce.crash_event_id,
    ce.user_id,
    ce.session_id,
    ce.stage_attempt_id,
    st.stage_code,
    s.platform,
    ce.game_version_id,
    gv.version_name,
    ce.occurred_at,
    (ce.occurred_at AT TIME ZONE 'Asia/Seoul')::DATE AS occurred_day_kst,
    ce.crash_code,
    ce.reconnected_session_id,
    ce.reconnected_at,
    EXTRACT(EPOCH FROM (ce.reconnected_at - ce.occurred_at)) AS reconnect_seconds
FROM ops.crash_events ce
JOIN ops.sessions s
  ON s.session_id = ce.session_id
JOIN ops.game_versions gv
  ON gv.game_version_id = ce.game_version_id
LEFT JOIN ops.stage_attempts sa
  ON sa.stage_attempt_id = ce.stage_attempt_id
LEFT JOIN ops.stages st
  ON st.stage_id = sa.stage_id;

COMMENT ON VIEW ops.v_crash_event_details IS
'장애 이벤트당 한 행. 영향 사용자와 세션은 각각 고유 ID로 센다. 전투 장애율에는 전체 전투 시도 분모가 필요하다.';

COMMENT ON COLUMN ops.v_crash_event_details.stage_attempt_id IS
'장애에 명시적으로 연결된 전투 시도. 연결이 없으면 NULL이다. 전투 중단 결과만으로는 장애 이벤트를 확인할 수 없다.';

COMMENT ON COLUMN ops.v_crash_event_details.stage_code IS
'연결된 전투 시도의 스테이지 코드. 전투 연결이 없으면 NULL이다.';

COMMENT ON COLUMN ops.v_crash_event_details.platform IS
'장애 발생 세션에 기록된 클라이언트 플랫폼.';

COMMENT ON COLUMN ops.v_crash_event_details.occurred_day_kst IS
'원본 장애 발생 시각의 Asia/Seoul 기준 달력 날짜.';

COMMENT ON COLUMN ops.v_crash_event_details.reconnected_session_id IS
'장애 이벤트에 기록된 재접속 세션. NULL은 기록이 없음을 뜻하며, 재접속률 해석에는 관측 범위 확인이 필요하다.';

COMMENT ON COLUMN ops.v_crash_event_details.reconnect_seconds IS
'기록된 재접속 시각에서 장애 발생 시각을 뺀 경과 초(numeric). 소수 초를 보존하며 재접속 시각이 없으면 NULL이다.';

-- 기본 또는 기존 ACL이 신규 뷰를 노출하면 전체 트랜잭션을 중단한다.
DO $crash_guard$
DECLARE
    crash_view regclass := 'ops.v_crash_event_details'::regclass;
BEGIN
    IF EXISTS (
        SELECT FROM pg_roles r
        WHERE r.rolname IN ('gameops_sql_reader', 'gameops_rag_reader')
          AND has_any_column_privilege(r.oid, crash_view, 'SELECT')
    ) OR EXISTS (
        SELECT
        FROM (
            SELECT relacl AS acl FROM pg_class WHERE oid = crash_view
            UNION ALL
            SELECT attacl FROM pg_attribute WHERE attrelid = crash_view
        ) AS privileges
        CROSS JOIN LATERAL aclexplode(privileges.acl) AS a
        WHERE a.grantee = 0 AND a.privilege_type = 'SELECT'
    ) THEN
        RAISE EXCEPTION 'ops.v_crash_event_details: unexpected Reader or PUBLIC SELECT; review default and existing ACLs';
    END IF;
END
$crash_guard$;

COMMIT;
