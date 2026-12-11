
-- 6-1B-8A: SQL Tool 함수 실행 권한 강화
-- 적용 대상: gameops 데이터베이스
-- 기존 함수 및 향후 생성 함수의 PUBLIC EXECUTE 제한

-- 트랜잭션은 R1 실행기가 01~08 전체에 대해 관리한다. 파일 자체에서 COMMIT하지 않는다.

-- 기존 ops 트리거 함수 10개의 PUBLIC EXECUTE 회수
REVOKE EXECUTE ON FUNCTION
    ops.apply_growth_event(),
    ops.apply_resource_transaction(),
    ops.check_stage_party_size(),
    ops.set_updated_at(),
    ops.validate_crash_event(),
    ops.validate_party_member_owner(),
    ops.validate_payment_amount(),
    ops.validate_refund(),
    ops.validate_session_context(),
    ops.validate_stage_attempt()
FROM PUBLIC;

-- gameops_admin이 향후 생성하는 함수의 기본 권한 변경
ALTER DEFAULT PRIVILEGES FOR ROLE gameops_admin
    REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

