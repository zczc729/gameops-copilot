
-- 6-1B-7: SQL Tool 전용 세션 보안 정책
-- gameops DB에 접속하는 gameops_sql_reader에만 적용

-- 기본 트랜잭션을 읽기 전용으로 설정
ALTER ROLE gameops_sql_reader IN DATABASE gameops
    SET default_transaction_read_only = on;

-- SQL 최대 실행 시간: 5초
ALTER ROLE gameops_sql_reader IN DATABASE gameops
    SET statement_timeout = '5s';

-- 잠금 대기 최대 시간: 2초
ALTER ROLE gameops_sql_reader IN DATABASE gameops
    SET lock_timeout = '2s';

-- 열린 트랜잭션의 유휴 허용 시간: 15초
ALTER ROLE gameops_sql_reader IN DATABASE gameops
    SET idle_in_transaction_session_timeout = '15s';

-- 기본 탐색 스키마
ALTER ROLE gameops_sql_reader IN DATABASE gameops
    SET search_path = ops;
