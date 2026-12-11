
-- 6-1B-6: SQL Tool 전용 역할에 gameops DB 접속 권한 부여
-- NOLOGIN 상태는 유지한다.

GRANT CONNECT
ON DATABASE gameops
TO gameops_sql_reader;
