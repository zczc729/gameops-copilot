-- Existing databases only. Run against an explicitly reviewed target.
-- psql -X -v ON_ERROR_STOP=1 -d <explicit-target> -f <this-file>
-- Reader grants are managed separately.
BEGIN;

SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

CREATE OR REPLACE VIEW ops.v_session_details AS
SELECT
    s.session_id,
    s.user_id,
    s.platform,
    s.game_version_id,
    gv.version_name,
    s.started_at,
    s.ended_at,
    (s.started_at AT TIME ZONE 'Asia/Seoul')::DATE AS started_day_kst,
    (s.ended_at AT TIME ZONE 'Asia/Seoul')::DATE AS ended_day_kst,
    EXTRACT(EPOCH FROM (s.ended_at - s.started_at)) AS duration_seconds,
    s.end_reason
FROM ops.sessions s
JOIN ops.game_versions gv
  ON gv.game_version_id = s.game_version_id;

COMMENT ON VIEW ops.v_session_details IS
'세션당 한 행에 클라이언트 버전, 원본 타임스탬프, 서울 기준 날짜를 제공하는 분석용 뷰.';

COMMENT ON COLUMN ops.v_session_details.duration_seconds IS
'종료 시각에서 시작 시각을 뺀 경과 초(numeric). 소수 초를 보존하며 미종료 세션은 NULL이다.';

COMMIT;
