-- 6-1B-2: SQL Tool 계정에 ops 스키마 접근 권한 부여
-- 테이블 SELECT 권한은 아직 부여하지 않는다.

GRANT USAGE ON SCHEMA ops TO gameops_sql_reader;