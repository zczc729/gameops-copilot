-- 6-1B-4: PUBLIC의 임시 테이블 생성 권한 제거
-- 적용 대상: gameops 데이터베이스

REVOKE TEMPORARY
ON DATABASE gameops
FROM PUBLIC;