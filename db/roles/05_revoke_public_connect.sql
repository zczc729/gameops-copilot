-- 6-1B-5: PUBLIC의 gameops 데이터베이스 접속 권한 제거
-- 승인된 역할에만 추후 CONNECT를 명시적으로 부여한다.

REVOKE CONNECT
ON DATABASE gameops
FROM PUBLIC;