-- 6-1B-3: SQL Tool 전용 역할에 분석 뷰 조회 권한 부여
-- 아직 일반 ops 테이블의 SELECT 권한은 부여하지 않는다.

GRANT SELECT ON TABLE
    ops.v_user_payment_summary,
    ops.v_stage_attempt_details,
    ops.v_session_details,
    ops.v_user_cohort_base,
    ops.v_crash_event_details,
    ops.v_commerce_events
TO gameops_sql_reader;
