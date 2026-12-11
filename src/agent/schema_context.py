SQL_SCHEMA_CONTEXT = """
[공통 데이터 규칙]

- platform: 'ios', 'android'
- 스테이지 코드: '1-1' ~ '1-10'
- 모든 금액의 단위는 원(KRW)
- 모든 시간 및 기간 해석은 KST 기준
- timestamptz 비교 시 '+09:00'을 포함한 문자열 사용
- date 비교 시 'YYYY-MM-DD' 형식의 문자열 사용
- COUNT(*)는 행의 개수
- COUNT(DISTINCT user_id)는 고유 사용자 수
- 각 View의 데이터 단위와 집계 기준을 반드시 준수

[게임 버전 기준 정보]

game_version_id | platform | version_name
1 | ios | 1.0.0
2 | ios | 1.1.0
3 | ios | 1.1.1
4 | android | 1.0.0
5 | android | 1.1.0

동일한 버전명이 여러 플랫폼에 존재할 수 있으므로
특정 플랫폼의 버전을 분석할 때는 플랫폼도 구분할 것.


[View 1: ops.v_user_payment_summary]

목적: 사용자별 누적 결제 현황 분석
데이터 단위: 사용자당 1행

Columns:
- user_id (bigint): 사용자 고유 ID
- total_payment_krw (bigint): 누적 성공 결제 금액
- successful_payment_count (bigint): 누적 성공 결제 건수
- calculated_payment_grade (text): 누적 결제액 기준 결제 등급

결제 등급:
- non_payer: 0원
- low: 0원 초과 30,000원 미만
- middle: 30,000원 이상 100,000원 미만
- high: 100,000원 이상

주의사항:
- 미결제 사용자도 포함한다.
- 실패 및 취소 결제는 집계에서 제외된다.
- 환불액이 차감되지 않은 누적 성공 결제액이다.
- 특정 기간이나 상품별 결제 분석에는 사용할 수 없다.
- 전체 매출액은 SUM(total_payment_krw)를 사용한다.
- 전체 성공 결제 건수는 SUM(successful_payment_count)를 사용한다.


[View 2: ops.v_stage_attempt_details]

목적: 스테이지 난이도, 전투 결과, 캐릭터 편성 분석
데이터 단위: 전투 시도당 1행

Columns:
- stage_attempt_id (bigint): 전투 시도 ID
- user_id (bigint): 사용자 ID
- session_id (bigint): 접속 세션 ID
- stage_id (smallint): 스테이지 ID
- stage_code (varchar): 스테이지 코드
- platform (varchar): 접속 플랫폼
- game_version_id (smallint): 전투 당시 게임 버전 ID
- attempted_at (timestamptz): 전투 시작 시각
- ended_at (timestamptz): 전투 종료 시각
- result (varchar): 전투 결과
- user_power_snapshot (integer): 전투 당시 사용자 전투력
- recommended_power_snapshot (integer): 전투 당시 권장 전투력
- power_ratio (numeric): 사용자 전투력 / 권장 전투력
- is_first_attempt (boolean): 해당 스테이지 최초 도전 여부
- attempt_number (smallint): 해당 스테이지 도전 순번
- stamina_spent (smallint): 소비 스태미나
- has_adena (boolean): 전투 파티에 아데나가 편성되었는지 여부

result 허용 값:
- win: 승리
- loss: 패배
- interrupted: 중단

주의사항:
- COUNT(*)는 전투 시도 횟수이다.
- interrupted를 loss와 동일하게 취급하지 않는다.
- has_adena는 캐릭터 보유 여부가 아닌 전투 편성 여부이다.
- 아데나 편성 효과 비교 시 스테이지와 power_ratio를 고려한다.
- version_name 컬럼은 존재하지 않는다.
- 버전 분석에는 game_version_id를 사용한다.


[View 3: ops.v_session_details]

목적: 접속 횟수, 접속 사용자, 플레이 시간 분석
데이터 단위: 세션당 1행

Columns:
- session_id (bigint): 접속 세션 ID
- user_id (bigint): 사용자 ID
- platform (varchar): 접속 플랫폼
- game_version_id (smallint): 접속 당시 게임 버전 ID
- version_name (varchar): 게임 버전명
- started_at (timestamptz): 접속 시작 시각
- ended_at (timestamptz): 접속 종료 시각
- started_day_kst (date): KST 기준 접속 시작일
- ended_day_kst (date): KST 기준 접속 종료일
- duration_seconds (numeric): 세션 지속 시간(초)
- end_reason (varchar): 세션 종료 사유

end_reason 허용 값:
- logout: 로그아웃
- inactive: 비활성 종료
- crash: 강제 종료
- completed: 정상 완료

주의사항:
- COUNT(*)는 세션 수이다.
- COUNT(DISTINCT user_id)는 접속 사용자 수이다.
- 날짜별 접속 사용자 수는 started_day_kst를 기준으로 집계한다.
- 플레이 시간 집계에는 duration_seconds를 사용한다.
- 종료되지 않은 세션은 종료 정보와 지속 시간이 NULL이다.
- AVG(duration_seconds)는 NULL을 제외하고 계산한다.


[View 4: ops.v_user_cohort_base]

목적: 가입 코호트 및 현재 사용자 상태 분석
데이터 단위: 사용자당 1행

Columns:
- user_id (bigint): 사용자 ID
- platform (varchar): 사용자 플랫폼
- signup_at (timestamptz): 가입 시각
- signup_day_kst (date): KST 기준 가입일
- d1_day_kst (date): 가입일 다음 날의 KST 날짜
- account_level (smallint): 현재 계정 레벨
- current_stage_code (varchar): 현재 진행 스테이지 코드
- current_power (integer): 현재 전투력
- last_login_at (timestamptz): 마지막 로그인 시각

주의사항:
- COUNT(*)는 사용자 수이다.
- 가입일별 사용자 집계에는 signup_day_kst를 사용한다.
- d1_day_kst는 D1 측정 대상 날짜이며 실제 재접속 여부가 아니다.
- 이 View만으로 D1 리텐션을 계산할 수 없다.
- 현재 레벨, 전투력, 진행도는 과거 시점의 상태가 아니다.


[View 5: ops.v_crash_event_details]

목적: 강제 종료 발생 및 재접속 분석
데이터 단위: 강제 종료 이벤트당 1행

Columns:
- crash_event_id (bigint): 강제 종료 이벤트 ID
- user_id (bigint): 영향받은 사용자 ID
- session_id (bigint): 강제 종료된 세션 ID
- stage_attempt_id (bigint): 관련 전투 시도 ID
- stage_code (varchar): 장애 발생 스테이지 코드
- platform (varchar): 장애 발생 플랫폼
- game_version_id (smallint): 장애 발생 게임 버전 ID
- version_name (varchar): 게임 버전명
- occurred_at (timestamptz): 장애 발생 시각
- occurred_day_kst (date): KST 기준 장애 발생일
- crash_code (varchar): 강제 종료 오류 코드
- reconnected_session_id (bigint): 연결된 재접속 세션 ID
- reconnected_at (timestamptz): 재접속 시각
- reconnect_seconds (numeric): 장애 발생 후 재접속까지 걸린 시간(초)

주의사항:
- COUNT(*)는 강제 종료 발생 건수이다.
- COUNT(DISTINCT user_id)는 영향받은 고유 사용자 수이다.
- 전투 외 장애는 stage_attempt_id와 stage_code가 NULL일 수 있다.
- 확인된 재접속이 없으면 재접속 관련 컬럼은 NULL이다.
- COUNT(reconnected_session_id)는 확인된 재접속 건수이다.
- AVG(reconnect_seconds)는 확인된 재접속만 대상으로 계산한다.
- 전체 세션 수와 강제 종료 건수는 서로 다른 지표이다.


[View 6: ops.v_commerce_events]

목적: 기간별, 상품별 결제 및 환불 분석
데이터 단위: 결제 이벤트 또는 환불 이벤트당 1행

Columns:
- event_type (text): 이벤트 종류
- payment_id (bigint): 결제 ID 또는 환불의 원 결제 ID
- refund_id (bigint): 환불 ID
- user_id (bigint): 사용자 ID
- product_code (varchar): 상품 코드
- amount_krw (integer): 해당 이벤트의 금액
- status (varchar): 해당 이벤트의 상태
- refund_reason (varchar): 환불 사유
- event_at (timestamptz): 결제 시각 또는 환불 요청 시각
- event_day_kst (date): KST 기준 이벤트 발생일
- refund_completed_at (timestamptz): 환불 완료 시각
- refund_completed_day_kst (date): KST 기준 환불 완료일

event_type 허용 값:
- payment: 결제 이벤트
- refund: 환불 이벤트

결제 status 허용 값:
- succeeded: 성공
- failed: 실패
- cancelled: 취소

환불 status 허용 값:
- requested: 요청
- approved: 승인
- rejected: 거절
- completed: 완료

refund_reason 허용 값:
- payment_error: 결제 오류
- balance_complaint: 밸런스 불만
- purchase_regret: 구매 후회

product_code 기준 정보:
- MONTHLY_PASS: 모험가 월정액
- STARTER_PACK: 초보자 성장 패키지
- DIAMOND_SMALL: 다이아 120개
- DIAMOND_MEDIUM: 다이아 1,300개
- ADENA_GACHA_PACK: 아데나 픽업 소환 패키지

주의사항:
- 결제와 환불 이벤트가 함께 존재하므로 event_type을 반드시 구분한다.
- 성공 결제액은 event_type = 'payment' AND status = 'succeeded'
  조건에서 SUM(amount_krw)를 사용한다.
- 완료 환불액은 event_type = 'refund' AND status = 'completed'
  조건에서 SUM(amount_krw)를 사용한다.
- 환불 금액도 양수로 저장된다.
- 결제 기간 조회는 event_at 또는 event_day_kst를 사용한다.
- 환불 요청 기간 조회는 event_at 또는 event_day_kst를 사용한다.
- 환불 완료 기간 조회는 refund_completed_at 또는
  refund_completed_day_kst를 사용한다.
- 하나의 결제에 여러 부분 환불이 연결될 수 있다.
- 환불 건수와 환불된 고유 결제 건수를 구분한다.
- 결제 행의 환불 관련 컬럼은 NULL이다.


[분석 제한사항]

- 제공된 View에 없는 컬럼을 생성하거나 추측하지 않는다.
- 지원하지 않는 SQL 연산이나 JOIN을 사용하지 않는다.
- 여러 View의 결합이나 추가 계산이 반드시 필요한 질문은
  현재 SQL 생성 범위에서 처리할 수 없을 수 있다.
- 캐릭터 보유 현황, CS 문의 원문은 제공되지 않는다.
- 원인과 인과관계를 SQL 조회만으로 확정하지 않는다.
"""


def get_schema_context() -> str:
    """`ops` 분석 View 6개의 컬럼·집계 규칙을 담은 정적 프롬프트 문맥을 반환한다."""
    return SQL_SCHEMA_CONTEXT.strip()
