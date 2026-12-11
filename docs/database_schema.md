# GameOps Copilot — DB 논리 설계와 현재 구현

**2026-11-12 기준:** 실제 DB 정의는 [schema.sql](../db/schema.sql)을 우선한다.
이 문서의 v0.1은 논리 설계이며 현재 컬럼·제약·권한 전체를 그대로 나타내지 않는다.
아래 15A/15C 기록의 15B 연결 예정·전체 감사 미실행은 당시 이력이다. 현재 Bootstrap
연결과 17G 감사는 완료됐고, 6-1G에서 기존 `gameops`의 Snapshot 테이블·환불 CHECK를
정리했다. Snapshot backfill·17G 데이터 동일성 검증은 하지 않았다.
현재 구현·기존 검증은 CURRENT_STATUS (별도 보관)를 참고한다.
이번 문서 정리에서는 테스트·DB 점검을 재실행하지 않았다.

현재 SQL Reader는 분석 View 2개만 SELECT하며 CTE를 허용하지 않는다(18절).
RAG View SQL·격리 검증은 완료됐지만 기존 `gameops`에는 미적용이다(11.2절).
RAG Python 모듈은 데이터 모델까지만 있고 전용 Reader·Python Loader·Retriever는 미구현이다.

## 2026-11-03 추가 — 5-4C-7-15A 과거 결제 지급 스냅샷 저장 계약 (당시 이력)

15A는 저장 구조까지만 완료한다. Generator, Bootstrap owner 연결, 과거 결제 데이터 생성은 15B 범위다.

`ops.historical_payment_grant_snapshots`는 분석 시작 전 성공 결제의 당시 상품 지급 구성을 설명한다.
현재 잔액을 증명하는 경제 원장이 아니다. 테이블 존재 자체가 과거 스냅샷 결제의 명시적인 구분자다.

| 컬럼 | 타입 / 제약 | 의미 |
| --- | --- | --- |
| payment_id | BIGINT, PK, FK → ops.payments.payment_id | 결제당 최대 1행. 부모 삭제는 기본 NO ACTION으로 거부 |
| analysis_start_at | TIMESTAMPTZ, NOT NULL | 이 스냅샷이 과거로 분류되는 분석 시작 경계 |
| grant_diamonds | INTEGER, NOT NULL, >= 0 | 당시 diamonds 지급량. 기존 원장 resource_type은 diamond |
| grant_gold | INTEGER, NOT NULL, >= 0 | 당시 gold 지급량 |
| grant_material | INTEGER, NOT NULL, >= 0 | 당시 growth_material 지급량 |
| grant_tickets | INTEGER, NOT NULL, >= 0 | 당시 gacha_ticket 지급량 |

제약명은 `pk_historical_payment_grant_snapshots`, `fk_historical_payment_grant_snapshots_payment`,
`ck_historical_payment_grant_snapshots_grants`다. 네 지급량은 0을 허용하고 기본값을 두지 않아 명시적으로 저장한다.
별도 Session이나 지갑 갱신 Trigger는 없다. 결제 시각·금액·상품·사용자는 기존 payments를 참조한다.

저장은 `src.repositories.historical_payment_repository.insert_historical_payment_with_snapshot`을 사용한다.
활성 외부 SQLAlchemy Connection/transaction과 확정 Payment record, 네 지급량, 분석 시작 시각을 전달한다.
함수는 succeeded, timezone-aware 시각, `paid_at < analysis_start_at`, 네 지급량을 검사하고,
기존 `insert_payment`와 신규 스냅샷 INSERT를 내부 SAVEPOINT로 묶는다. 두 번째 INSERT 실패도
Payment까지 되돌리고 예외를 전파한다. 최종 commit/rollback은 caller 책임이며 AUTOCOMMIT은 거부한다.
반환된 payment_id만으로 commit을 의미하지 않는다. 분리된 raw INSERT로 과거 결제를 저장하는 경로는 허용하지 않는다.

DB가 직접 강제하는 범위는 FK·1:1·NOT NULL·음수 금지 및 기존 Payment 제약/가격 Trigger다.
상태·분석 경계의 교차 테이블 검증은 위 저장 함수의 계약이다. 임의 SQL로 이 API를 우회한 writer까지
검증하는 Trigger는 추가하지 않았다. 지급량은 당시 확정값을 그대로 저장하며 현재 master를 다시 읽어 덮어쓰지 않는다.
이 함수는 resource_transactions, user_resources, initial_balance, payer_profile을 읽거나 변경하지 않는다.
스냅샷을 지급 원장으로 변환하거나 과거 소비·환불을 보충하지 않는다.

### 조회와 경제 감사 기준

과거 결제는 아래 EXISTS가 참인 결제다. paid_at, provider_reference 접두사, 지급 원장 부재만으로 판별하지 않는다.
스냅샷이 없다는 사실만으로 정상 지급이 완료됐다고 판단해서도 안 된다.

```sql
SELECT p.*, h.analysis_start_at, h.grant_diamonds, h.grant_gold,
       h.grant_material, h.grant_tickets
FROM ops.payments p
JOIN ops.historical_payment_grant_snapshots h USING (payment_id);
```

환불 후보/정상 지급 원장 결제를 DB에서 조회할 때 적용할 필수 기준은 다음과 같다.
기존 정상 Payment/Refund의 지급량 계산은 계속 실제 payment_grant 원장을 사용한다.

```sql
SELECT p.*
FROM ops.payments p
WHERE p.status = 'succeeded'
  AND NOT EXISTS (
      SELECT 1 FROM ops.historical_payment_grant_snapshots h
      WHERE h.payment_id = p.payment_id
  )
  AND EXISTS (
      SELECT 1 FROM ops.resource_transactions t
      WHERE t.reference_type = 'payment' AND t.reference_id = p.payment_id
        AND t.transaction_type = 'payment_grant'
        AND t.user_id = p.user_id AND t.amount_delta > 0
  );
```

경제 감사는 스냅샷 지급량을 원장합/지갑합에 더하지 않는다. 과거 스냅샷 결제에 대한
payment_grant, refund_revoke 및 refunds는 0건이어야 한다. `status <> 'succeeded'` 또는
`paid_at >= analysis_start_at`인 스냅샷 연결도 위반으로 검사한다. 과거/현재 두 저장 방식이
겹치는 결제는 정상 지급으로 처리하지 않고 계약 위반으로 보고한다. 기존 Refund 서비스에는
과거 스냅샷을 전달하지 않는다(기존 성공 결제의 실제 지급 원장 필수 검증은 유지).

15C 구현: `fetch_refund_payment_context`는 같은 Payment SELECT에 스냅샷 EXISTS를
포함하고, 과거 결제면 `Historical snapshot payment is not refundable`로 명시적으로
거부한다. 당시 지급량을 실제 원장으로 대체하지 않는다. 일반 결제의 원장 검증은 유지한다.
자동 계획은 실제 관측 Session에서 저장한 `SavedTimelinePayment`만 받아 과거 Bootstrap
결제를 읽어 들이지 않으므로 변경하지 않았다. Batch의 commit 후 대상 확인 SELECT에는
위 NOT EXISTS/실제 양수 지급 EXISTS를 적용했다. 날짜는 관측 범위 조건이며 분류자가 아니다.
성공 상품 이력 조회는 과거 결제를 계속 포함하므로 비반복 상품 제한을 완화하지 않는다.

기존 `reports/free_gacha_5_4C_7_12/audit_queries.json`의 재사용 SQL 템플릿 중
`payment_integrity`/`refund_cumulative_revoke`는 스냅샷 없는 성공 결제만 원장 대상으로
검사한다. `historical_payment_integrity`는 과거 결제의 상태/시각 위반 및 실제 지급·환불·회수
혼입을 별도로 집계한다. 과거 실행 결과 JSON/로그는 변경하지 않았다. 이 작은 검사들의
혼합 표본 PostgreSQL 회귀만 완료했으며, 실제 100명×7일 생성 데이터 전체 감사는 미실행이다.
최종 감사에서는 위 검사와 함께 생성 횟수/반복 상품/가입 후·90일·분석 전 시각,
전체 결제 금액 분석의 과거 포함, 초기 원장·지갑 불변 및 현재 잔액=실제 원장합을 확인한다.

저장된 과거 결제액은 부분 복원된 관측 금액이다. 전체 생애 누적 결제액이라고 해석하거나
그 금액으로 기존 payer_profile을 변경하지 않는다.

### 배포 및 15B 연결 지점

신규 DB는 schema.sql로 생성한다. 기존 DB는
`db/migrations/20261103_01_add_historical_payment_grant_snapshots.sql`을 먼저 적용한 후
새 db_tables reflection 코드를 import해야 한다. Migration은 신규 테이블/주석만 추가하고
기존 행·Trigger·seed를 변경하지 않는다. 15A 검증은 새 격리 PostgreSQL DB에서만 수행했다.
기존 운영 DB에 migration을 적용하거나 과거 결제를 backfill하지 않았다.

15B는 `data_generation_service.generate_and_save_user_bootstrap`의 기존 외부 transaction에서
위 저장 함수를 호출하도록 연결해야 한다. 생성 창은
`[max(signup_at, analysis_start - 90일), analysis_start)`이며, 분석 시작 시 가입 후 8일 이상
경과한 low/middle/high에 각각 1/2/3건을 만든다. 반복 구매 가능한 기존 diamond 상품의
seed 가격/지급량만 사용하고 성공 결제만 생성한다. Session·환불·실패/취소 결제·과거 지급 원장은 만들지 않는다.
기존 초기 상태/initial_balance와 payer_profile을 보존한다.

연결 시 `_observe_saved_analysis_payment`, `_plan_additional_analysis_refund` 및
`_analysis_refund_candidates`에 과거 결제를 정상 지급 결제로 넘기지 않아야 한다.
`refund_repository.fetch_refund_payment_context`와 정상 Payment/Refund 서비스는 현 계약을 유지한다.
경제 감사에는 위 구분/교차 검사를 적용해야 한다. 저장 구조의 미확정 계약은 없으며,
결정적 생성 RNG·중복 실행/재개 정책과 실제 owner/후보/감사 연결은 15B에서 구현·검증한다.

---

GameOps Copilot PostgreSQL 스키마 설계 v0.1
1. 문서 목적
본 문서는 GameOps Copilot에서 사용할 PostgreSQL 데이터베이스의 논리 구조를 정의한다.
데이터베이스는 가상의 자동 전투형 모바일 수집 RPG에서 발생하는 다음 데이터를 저장한다.
* 사용자 및 계정 상태
* 캐릭터 보유 현황
* 재화 보유 및 변동 내역
* 접속 세션
* 스테이지 도전 및 전투 결과
* 파티 편성
* 캐릭터 성장
* 소환
* 일일 미션
* 결제 및 환불
* 강제 종료
* 고객 문의
* 패치 노트 및 운영 문서
이하 v0.1은 각 테이블의 책임·관계·주요 컬럼과 제약조건을 정한 기존 논리 설계다.
실제 PostgreSQL CREATE TABLE·View는 이미 schema.sql에 구현됐고 Python 데이터 접근은
SQLAlchemy Table reflection을 사용한다. 선언형 ORM 모델 구현을 의미하지 않는다.

2. 설계 원칙
2.1 운영 데이터와 시뮬레이션 정보를 분리한다
GameOps Copilot Agent가 조회할 수 있는 운영 데이터와 합성 데이터 생성기에만 필요한 내부 설정을 분리한다.
PostgreSQL 내부에서 다음 세 개의 스키마를 사용한다.
* ops: Agent가 조회할 수 있는 실제 운영 데이터
* simulation: 합성 데이터 생성기에 필요한 사용자 성향과 사건 주입 규칙
* evaluation: 정답 및 평가용 Ground Truth
운영 접근은 ops 안의 명시적 허용 객체로 제한한다. 현재 SQL Reader의 SELECT 대상은
분석 View 2개뿐이며 ops 전체 SELECT가 아니다. RAG 전용 권한은 11.2절의 후속 계약으로 분리한다.
simulation과 evaluation 스키마는 Agent에게 노출하지 않는다.
이를 통해 Agent가 실제 데이터를 분석하지 않고 숨겨진 정답이나 생성 규칙을 직접 읽는 문제를 방지한다.
2.2 이벤트와 현재 상태를 함께 관리한다
사용자의 현재 전투력과 재화 잔액은 상태 테이블에 저장한다.
전투력과 재화가 어떻게 변경되었는지는 이벤트 테이블에 별도로 기록한다.
예:
* 현재 상태: ops.users.current_power
* 변경 이력: ops.growth_events
* 현재 재화: ops.user_resources
* 재화 이력: ops.resource_transactions
현재 상태와 이벤트 이력은 데이터 검증 과정에서 일치해야 한다.
2.3 시간은 TIMESTAMPTZ를 사용한다
모든 날짜와 시간은 PostgreSQL의 TIMESTAMPTZ 타입을 사용한다.
합성 데이터 생성 시 기준 시간대는 다음과 같다.
Asia/Seoul
날짜 단위 분석이 필요한 경우 SQL에서 한국 시간 기준으로 변환한다.
2.4 금액은 정수로 저장한다
결제와 환불 금액은 원화 기준 정수로 저장한다.
예: 9,900원 → 9900
부동소수점 타입은 사용하지 않는다.
2.5 분석 결과는 원본 테이블에 저장하지 않는다
다음 값은 원본 컬럼으로 저장하지 않고 SQL에서 계산한다.
* 가입 후 경과 일수
* D1 리텐션
* 연속 패배 횟수
* 장기 체류 여부
* 일간 활성 사용자 수
* 스테이지별 승률
* 강제 종료율
* 누적 결제액
* 결제 등급
* 아데나 편성 승률
단, 합성 데이터 생성에 필요한 내부 결제 성향과 플레이 성향은 simulation 스키마에 저장할 수 있다.

3. 스키마 구성
3.1 ops 스키마
운영 과정에서 실제로 관찰할 수 있는 데이터를 저장한다.
주요 테이블은 다음과 같다.
기준 정보
* ops.characters
* ops.stages
* ops.game_versions
* ops.products
사용자 현재 상태
* ops.users
* ops.user_characters
* ops.user_resources
행동 및 이벤트
* ops.sessions
* ops.stage_attempts
* ops.stage_party_members
* ops.growth_events
* ops.resource_transactions
* ops.gacha_pulls
* ops.daily_mission_events
* ops.payments
* ops.refunds
* ops.crash_events
* ops.cs_tickets
비정형 운영 문서
* ops.knowledge_documents
3.2 simulation 스키마
합성 데이터를 생성하기 위한 내부 규칙을 저장한다.
* simulation.user_profiles
* simulation.incident_rules
3.3 evaluation 스키마
Agent 분석 결과를 평가하기 위한 정답 데이터를 저장한다.
* evaluation.incident_ground_truth
이 스키마는 SQL Agent가 조회할 수 없다.

4. 기준 정보 테이블
4.1 ops.characters
게임에 존재하는 캐릭터 8명의 기준 정보를 저장한다.
컬럼	타입	제약조건	설명
character_id	SMALLINT	PK	캐릭터 식별자
character_code	VARCHAR(30)	UNIQUE, NOT NULL	코드명
name	VARCHAR(50)	NOT NULL	캐릭터 이름
rarity	SMALLINT	NOT NULL, CHECK	3성, 4성, 5성
role	VARCHAR(20)	NOT NULL, CHECK	공격형, 방어형, 지원형
released_at	TIMESTAMPTZ	NOT NULL	출시 일시
is_pickup	BOOLEAN	NOT NULL	픽업 캐릭터 여부
is_active	BOOLEAN	NOT NULL	현재 사용 가능 여부
허용되는 희귀도:
3, 4, 5
허용되는 역할:
attack
defense
support
아데나가 지나치게 강하다는 생성 규칙은 이 테이블에 저장하지 않는다.
아데나의 실제 승률 보정값은 simulation 스키마에서만 관리한다.

4.2 ops.stages
메인 스테이지 1-1부터 1-10까지의 기준 정보를 저장한다.
컬럼	타입	제약조건	설명
stage_id	SMALLINT	PK	스테이지 식별자
stage_code	VARCHAR(20)	UNIQUE, NOT NULL	1-1, 1-2 등의 코드
stage_order	SMALLINT	UNIQUE, NOT NULL	순차 진행 순서
base_recommended_power	INTEGER	NOT NULL, CHECK	기본 권장 전투력
first_clear_gold	INTEGER	NOT NULL	최초 클리어 골드
repeat_clear_gold	INTEGER	NOT NULL	반복 클리어 골드
first_clear_material	INTEGER	NOT NULL	최초 클리어 성장 재료
repeat_clear_material	INTEGER	NOT NULL	반복 클리어 성장 재료
account_exp	INTEGER	NOT NULL	클리어 계정 경험치
retry_stamina_cost	SMALLINT	NOT NULL	재입장 시 스태미나
is_active	BOOLEAN	NOT NULL	활성화 여부
사건 발생 전후의 권장 전투력 차이는 전투 로그의 스냅샷으로 기록한다.
기준 정보인 base_recommended_power를 사건 발생 시 직접 변경하지 않는다.

4.3 ops.game_versions
플랫폼별 게임 클라이언트 버전을 저장한다.
컬럼	타입	제약조건	설명
game_version_id	SMALLINT	PK	버전 식별자
platform	VARCHAR(10)	NOT NULL, CHECK	iOS 또는 Android
version_name	VARCHAR(30)	NOT NULL	버전 문자열
released_at	TIMESTAMPTZ	NOT NULL	배포 일시
retired_at	TIMESTAMPTZ	NULL	사용 종료 일시
release_channel	VARCHAR(20)	NOT NULL	production 등
다음 조합은 중복될 수 없다.
platform + version_name
장애 버전 여부는 이 테이블에 직접 저장하지 않는다.
장애 여부는 실제 강제 종료 데이터와 운영 문서를 통해 분석한다.

4.4 ops.products
판매 상품의 기준 정보를 저장한다.
컬럼	타입	제약조건	설명
product_id	SMALLINT	PK	상품 식별자
product_code	VARCHAR(30)	UNIQUE, NOT NULL	상품 코드
name	VARCHAR(100)	NOT NULL	상품명
product_type	VARCHAR(30)	NOT NULL, CHECK	상품 유형
price_krw	INTEGER	NOT NULL, CHECK	원화 가격
grant_diamonds	INTEGER	NOT NULL	지급 다이아
grant_gold	INTEGER	NOT NULL	지급 골드
grant_material	INTEGER	NOT NULL	지급 성장 재료
grant_tickets	INTEGER	NOT NULL	지급 소환권
is_repeatable	BOOLEAN	NOT NULL	반복 구매 가능 여부
is_active	BOOLEAN	NOT NULL	판매 여부
허용되는 상품 유형:
monthly_pass
starter_pack
diamond
gacha_pack

5. 사용자 상태 테이블
5.1 ops.users
사용자 계정의 기본 정보와 분석 시작 시점 이후의 현재 상태를 저장한다.
컬럼	타입	제약조건	설명
user_id	BIGINT	PK	사용자 식별자
signup_at	TIMESTAMPTZ	NOT NULL	가입 일시
platform	VARCHAR(10)	NOT NULL, CHECK	iOS 또는 Android
account_level	SMALLINT	NOT NULL, CHECK	계정 레벨
current_power	INTEGER	NOT NULL, CHECK	현재 전투력
current_stage_id	SMALLINT	FK, NOT NULL	현재 진행 스테이지
last_login_at	TIMESTAMPTZ	NULL	마지막 접속 일시
created_at	TIMESTAMPTZ	NOT NULL	레코드 생성 일시
updated_at	TIMESTAMPTZ	NOT NULL	최종 변경 일시
계정 레벨 범위:
1 ~ 100
current_power, current_stage_id, last_login_at은 현재 상태 확인과 데이터 생성 속도를 위한 상태 컬럼이다.
이 값들은 이벤트 로그와 일치하는지 검증해야 한다.
다음 항목은 ops.users에 저장하지 않는다.
* 계정 연령
* 플레이 성향
* 결제 성향
* 결제 등급
* 이탈 위험 점수
플레이 성향과 목표 결제 성향은 simulation.user_profiles에서만 관리한다.

5.2 ops.user_characters
사용자가 보유한 캐릭터와 현재 돌파 상태를 저장한다.
컬럼	타입	제약조건	설명
user_character_id	BIGINT	PK	사용자 캐릭터 식별자
user_id	BIGINT	FK, NOT NULL	사용자
character_id	SMALLINT	FK, NOT NULL	캐릭터
acquired_at	TIMESTAMPTZ	NOT NULL	최초 획득 일시
acquisition_source	VARCHAR(30)	NOT NULL	획득 경로
breakthrough_level	SMALLINT	NOT NULL, CHECK	한계 돌파 단계
power_contribution	INTEGER	NOT NULL, CHECK	현재 전투력 기여도
updated_at	TIMESTAMPTZ	NOT NULL	최종 변경 일시
다음 조합은 중복될 수 없다.
user_id + character_id
중복 캐릭터를 소환하면 새로운 행을 생성하지 않고 breakthrough_level을 증가시킨다.
신규 획득은 0, 중복 획득마다 1 증가하며 최대값은 6이다. 실행 가능한
`db/schema.sql`의 CHECK도 0~6만 허용한다.
허용되는 획득 경로 예시:
tutorial
free_gacha
ticket_gacha
diamond_gacha
historical

5.3 ops.user_resources
사용자의 현재 재화 잔액을 저장한다.
컬럼	타입	제약조건	설명
user_id	BIGINT	PK, FK	사용자
resource_type	VARCHAR(20)	PK, CHECK	재화 유형
balance	INTEGER	NOT NULL, CHECK	현재 잔액
updated_at	TIMESTAMPTZ	NOT NULL	최종 변경 일시
허용되는 재화 유형:
gold
growth_material
stamina
gacha_ticket
diamond
모든 잔액은 0 이상이어야 한다.
user_resources.balance는 resource_transactions의 누적 결과와 일치해야 한다.

6. 세션 및 플레이 테이블
6.1 ops.sessions
사용자의 접속 세션을 저장한다.
컬럼	타입	제약조건	설명
session_id	BIGINT	PK	세션 식별자
user_id	BIGINT	FK, NOT NULL	사용자
game_version_id	SMALLINT	FK, NOT NULL	클라이언트 버전
platform	VARCHAR(10)	NOT NULL, CHECK	접속 플랫폼 스냅샷
started_at	TIMESTAMPTZ	NOT NULL	세션 시작
ended_at	TIMESTAMPTZ	NULL	세션 종료
end_reason	VARCHAR(20)	NULL, CHECK	세션 종료 원인
허용되는 종료 원인:
logout
inactive
crash
completed
세션 시간은 다음과 같이 계산한다.
ended_at - started_at
세션이 정상적으로 종료되지 않은 경우에도 강제 종료 시점을 ended_at으로 기록한다.

6.2 ops.stage_attempts
사용자의 스테이지 도전 및 전투 결과를 저장한다.
컬럼	타입	제약조건	설명
stage_attempt_id	BIGINT	PK	전투 시도 식별자
session_id	BIGINT	FK, NOT NULL	세션
stage_id	SMALLINT	FK, NOT NULL	스테이지
attempted_at	TIMESTAMPTZ	NOT NULL	전투 시작
ended_at	TIMESTAMPTZ	NOT NULL	전투 종료 또는 중단
result	VARCHAR(20)	NOT NULL, CHECK	전투 결과
user_power_snapshot	INTEGER	NOT NULL	전투 시작 시 전투력
recommended_power_snapshot	INTEGER	NOT NULL	당시 권장 전투력
is_first_attempt	BOOLEAN	NOT NULL	최초 도전 여부
retry_sequence	SMALLINT	NOT NULL	동일 스테이지 연속 도전 순서
stamina_spent	SMALLINT	NOT NULL	소비한 스태미나
허용되는 전투 결과:
win
loss
interrupted
사건으로 권장 전투력이 변경되더라도 과거 데이터가 변하지 않도록 recommended_power_snapshot을 저장한다.
같은 사용자가 같은 스테이지를 이전에 클리어하지 않았거나 이번 결과가 `interrupted`이면 stamina_spent는 0이어야 한다.
이전 클리어가 있는 스테이지의 `win`/`loss` 재플레이는 해당 스테이지의 retry_stamina_cost를 소비한다. MVP master data의 값은 20이다.

6.3 ops.stage_party_members
각 스테이지 전투에 편성된 캐릭터 3명을 저장한다.
컬럼	타입	제약조건	설명
stage_attempt_id	BIGINT	PK, FK	전투 시도
slot_number	SMALLINT	PK, CHECK	파티 슬롯
user_character_id	BIGINT	FK, NOT NULL	편성 캐릭터
character_power_snapshot	INTEGER	NOT NULL	편성 당시 기여 전투력
허용되는 슬롯 번호:
1, 2, 3
각 전투에는 정확히 3개의 파티 편성 행이 존재해야 한다.
동일 전투에 같은 user_character_id가 두 번 이상 포함될 수 없다.

7. 성장 및 재화 테이블
7.1 ops.growth_events
캐릭터 성장 행동과 전투력 변화를 저장한다.
컬럼	타입	제약조건	설명
growth_event_id	BIGINT	PK	성장 이벤트 식별자
user_id	BIGINT	FK, NOT NULL	사용자
user_character_id	BIGINT	FK, NOT NULL	성장 대상 캐릭터
session_id	BIGINT	FK, NULL	관련 세션
growth_type	VARCHAR(30)	NOT NULL, CHECK	성장 유형
power_before	INTEGER	NOT NULL	성장 전 전투력
power_after	INTEGER	NOT NULL	성장 후 전투력
power_delta	INTEGER	NOT NULL, CHECK	증가량
occurred_at	TIMESTAMPTZ	NOT NULL	발생 일시
허용되는 성장 유형:
character_level
equipment_upgrade
skill_upgrade
rarity_upgrade
breakthrough
다음 조건을 만족해야 한다.
power_after = power_before + power_delta
power_delta > 0

7.2 ops.resource_transactions
모든 재화 획득 및 소비 이력을 저장한다.
컬럼	타입	제약조건	설명
resource_transaction_id	BIGINT	PK	거래 식별자
user_id	BIGINT	FK, NOT NULL	사용자
session_id	BIGINT	FK, NULL	관련 세션
resource_type	VARCHAR(20)	NOT NULL, CHECK	재화 유형
amount_delta	INTEGER	NOT NULL, CHECK	증가 또는 감소량
balance_after	INTEGER	NOT NULL, CHECK	변경 후 잔액
transaction_type	VARCHAR(30)	NOT NULL	거래 유형
reference_type	VARCHAR(30)	NULL	관련 이벤트 종류
reference_id	BIGINT	NULL	관련 이벤트 ID
occurred_at	TIMESTAMPTZ	NOT NULL	거래 발생 일시
amount_delta는 0이 될 수 없다.
재화 소비는 음수, 재화 획득은 양수로 저장한다.
거래 유형 예시:
stage_cost
stage_reward
daily_mission_reward
growth_cost
gacha_cost
payment_grant
refund_revoke
daily_recovery
initial_balance
stage_cost는 stage 전투에 따른 stamina 소비, stage_reward는 stage 결과로 얻는 gold·growth_material,
growth_cost는 성장 행동에 따른 재화 소비를 의미한다.
reference_type과 reference_id는 여러 이벤트 테이블을 연결하기 위한 논리적 참조다.
이 연결의 정합성은 애플리케이션 테스트에서 검증한다.

8. 소환 및 미션 테이블
8.1 ops.gacha_pulls
한 번의 캐릭터 소환 결과를 한 행으로 저장한다.
컬럼	타입	제약조건	설명
gacha_pull_id	BIGINT	PK	소환 식별자
user_id	BIGINT	FK, NOT NULL	사용자
session_id	BIGINT	FK, NULL	관련 세션
pulled_at	TIMESTAMPTZ	NOT NULL	소환 일시
banner_code	VARCHAR(30)	NOT NULL	소환 배너
cost_resource_type	VARCHAR(20)	NOT NULL	사용 재화
cost_amount	INTEGER	NOT NULL	사용량
result_character_id	SMALLINT	FK, NOT NULL	획득 캐릭터
is_duplicate	BOOLEAN	NOT NULL	중복 여부
breakthrough_level_after	SMALLINT	NOT NULL	소환 후 돌파 단계
신규 획득은 0, 중복 획득은 1~6이며 `db/schema.sql`의 CHECK는 전체 범위
0~6만 허용한다.
무료 소환인 경우 다음과 같이 저장한다.
cost_resource_type = free
cost_amount = 0

8.2 ops.daily_mission_events
사용자의 날짜별 일일 미션 참여와 완료 여부를 저장한다.
컬럼	타입	제약조건	설명
daily_mission_event_id	BIGINT	PK	이벤트 식별자
user_id	BIGINT	FK, NOT NULL	사용자
mission_date	DATE	NOT NULL	미션 기준 날짜
status	VARCHAR(20)	NOT NULL, CHECK	진행 상태
completed_at	TIMESTAMPTZ	NULL	완료 일시
reward_gold	INTEGER	NOT NULL	골드 보상
reward_material	INTEGER	NOT NULL	성장 재료 보상
reward_ticket	INTEGER	NOT NULL	소환권 보상
account_exp	INTEGER	NOT NULL	계정 경험치
사용자별로 같은 날짜의 일일 미션 행은 하나만 존재한다.
허용되는 상태:
started
completed
abandoned

9. 결제 및 환불 테이블
9.1 ops.payments
사용자의 결제 시도 및 성공 여부를 저장한다.
컬럼	타입	제약조건	설명
payment_id	BIGINT	PK	결제 식별자
user_id	BIGINT	FK, NOT NULL	사용자
product_id	SMALLINT	FK, NOT NULL	상품
paid_at	TIMESTAMPTZ	NOT NULL	결제 시도 일시
amount_krw	INTEGER	NOT NULL, CHECK	결제 금액
status	VARCHAR(20)	NOT NULL, CHECK	결제 상태
provider_reference	VARCHAR(100)	UNIQUE, NOT NULL	외부 결제 식별자
허용되는 결제 상태:
succeeded
failed
cancelled
상품 가격과 실제 결제 금액은 정상 결제에서 일치해야 한다.

9.2 ops.refunds
성공한 결제에 대한 환불 요청과 결과를 저장한다.
컬럼	타입	제약조건	설명
refund_id	BIGINT	PK	환불 식별자
payment_id	BIGINT	FK, NOT NULL	원 결제
requested_at	TIMESTAMPTZ	NOT NULL	환불 요청 일시
completed_at	TIMESTAMPTZ	NULL	환불 완료 일시
amount_krw	INTEGER	NOT NULL, CHECK	환불 금액
reason	VARCHAR(30)	NOT NULL, CHECK	환불 사유
status	VARCHAR(20)	NOT NULL, CHECK	환불 상태
허용되는 환불 사유:
payment_error
balance_complaint
purchase_regret
허용되는 환불 상태:
requested
approved
rejected
completed
환불은 succeeded 상태인 결제에만 연결할 수 있다.
하나의 결제에 여러 환불이 연결될 수 있지만 누적 환불액은 결제 금액을 초과할 수 없다.

10. 장애 및 고객 문의 테이블
10.1 ops.crash_events
게임 클라이언트 강제 종료 이벤트를 저장한다.
컬럼	타입	제약조건	설명
crash_event_id	BIGINT	PK	강제 종료 식별자
user_id	BIGINT	FK, NOT NULL	사용자
session_id	BIGINT	FK, NOT NULL	강제 종료 세션
stage_attempt_id	BIGINT	FK, NULL	관련 전투
game_version_id	SMALLINT	FK, NOT NULL	클라이언트 버전
occurred_at	TIMESTAMPTZ	NOT NULL	발생 일시
crash_code	VARCHAR(50)	NOT NULL	오류 코드
reconnected_session_id	BIGINT	FK, NULL	재접속 세션
reconnected_at	TIMESTAMPTZ	NULL	재접속 일시
전투 중 강제 종료가 발생하면 다음 조건을 만족해야 한다.
* stage_attempt_id가 존재한다.
* 연결된 전투 결과가 interrupted다.
* 해당 세션의 end_reason이 crash다.
다음 날 미접속 여부는 컬럼으로 저장하지 않고 이후 세션 기록을 통해 계산한다.

10.2 ops.cs_tickets
사용자가 생성한 고객 문의를 저장한다.
컬럼	타입	제약조건	설명
cs_ticket_id	BIGINT	PK	문의 식별자
user_id	BIGINT	FK, NOT NULL	문의 사용자
created_at	TIMESTAMPTZ	NOT NULL	문의 생성 일시
category	VARCHAR(30)	NOT NULL, CHECK	문의 유형
subject	VARCHAR(200)	NOT NULL	문의 제목
content	TEXT	NOT NULL	문의 본문
status	VARCHAR(20)	NOT NULL, CHECK	처리 상태
related_stage_id	SMALLINT	FK, NULL	관련 스테이지
related_payment_id	BIGINT	FK, NULL	관련 결제
related_crash_event_id	BIGINT	FK, NULL	관련 강제 종료
허용되는 문의 유형:
difficulty
crash
payment
refund
balance
reward
other
허용되는 처리 상태:
open
in_progress
resolved
closed
CS 문의 본문은 향후 RAG 검색 대상이다. 현재 RAG View에는 포함되지 않으며 CS용 허용 필드·권한·로더는 별도 설계 단계다.

11. 운영 문서 테이블
11.1 ops.knowledge_documents
패치 노트, 장애 공지, 결제 및 환불 정책 등의 비정형 문서를 저장한다.
컬럼	타입	제약조건	설명
document_id	BIGINT	PK	문서 식별자
document_type	VARCHAR(30)	NOT NULL, CHECK	문서 유형
title	VARCHAR(200)	NOT NULL	문서 제목
content	TEXT	NOT NULL	문서 본문
created_at	TIMESTAMPTZ	NOT NULL	작성 일시
effective_at	TIMESTAMPTZ	NULL	적용 일시
game_version_id	SMALLINT	FK, NULL	관련 버전
platform	VARCHAR(10)	NULL	관련 플랫폼
stage_id	SMALLINT	FK, NULL	관련 스테이지
source_key	VARCHAR(200)	UNIQUE, NOT NULL	원본 문서 식별자
허용되는 문서 유형:
patch_note
incident_notice
refund_policy
operation_notice
기존 설계는 청크 분할·임베딩을 전제했으나, 현재 MVP의 기본 검색 단위는 **운영 문서 1행**이다.
청킹·임베딩·벡터 저장·Retriever·Re-ranker는 향후 구현 범위이며 현재 검색 기능은 없다.

### 11.2 ops.v_rag_knowledge_documents — 현재 구현과 출처 계약

6-2A-2에서 신규 DB용 schema.sql과 기존 DB용
`db/migrations/20261112_01_add_rag_knowledge_documents_view.sql`에 구현했다.
별도 tmpfs PostgreSQL 16.14의 신규 schema·기존 schema+Migration 경로를 검증한 기록이
있으며, **기존 로컬 gameops에는 Migration이 미적용**이다. 이번 문서 정리에서 재적용·재검증하지 않았다.

| 순서 | 컬럼 | PostgreSQL 자료형 | 원본 NULL 허용 | 의미 |
|---|---|---|---|---|
| 1 | document_id | BIGINT | 불가 | 원본 문서 ID |
| 2 | source_key | VARCHAR(200) | 불가 | 유일한 원본 문서 식별자 |
| 3 | document_type | VARCHAR(30) | 불가 | 문서 유형 |
| 4 | title | VARCHAR(200) | 불가 | 원문 제목 |
| 5 | content | TEXT | 불가 | 전체 본문 |
| 6 | created_at | TIMESTAMPTZ | 불가 | 작성 시각 |
| 7 | effective_at | TIMESTAMPTZ | 허용 | 적용 시각 |
| 8 | game_version_id | SMALLINT | 허용 | 관련 버전 |
| 9 | platform | VARCHAR(10) | 허용 | 관련 플랫폼 |
| 10 | stage_id | SMALLINT | 허용 | 관련 스테이지 |

원본 `ops.knowledge_documents`의 10개 컬럼을 위 순서대로 직접 선택한다. 필터·변환·NULL
대체·중복 제거·집계·정렬 없이 전체 행을 보존한다. `document_id`·`source_key`와 제목·본문,
작성/적용 시각·대상 메타데이터를 함께 보존해 검색 결과에서 원문 출처를 추적한다.
NULL은 미지정 값 그대로 유지하며 특정 버전·플랫폼·스테이지로 추측해 채우지 않는다.
표의 NULL 허용 여부는 원본 제약이며 일반 View에 NOT NULL 제약이 복제된다는 뜻은 아니다.

`security_invoker = false`로 원본 접근을 View 소유자 권한으로 검사한다. 향후 별도 RAG
Reader에는 DB CONNECT·ops USAGE와 **이 View의 SELECT만** 부여하고 원본 테이블 권한은
주지 않는다. 기존 SQL Reader의 두 분석 View 권한·Validator 허용 목록은 확대하지 않는다.
이 단순 View는 자동 갱신 가능하므로 View 자체를 읽기 전용 강제로 해석하지 않는다.
후속 권한 설정에서 소유자 분리 및 PUBLIC·역할 상속·기본 ACL을 통한 DML 유입 차단을 확인해야 한다.
RAG 전용 역할·권한·접속 검증과 Python Loader는 아직 없다.

현재 `src/rag/document.py`의 `RAGDocument`는 source type/ID/key·제목·본문·작성 시각·metadata를
담는 dataclass다. DB 행 정규화 함수는 없으며 적용 시각·버전 등의 metadata 매핑도 아직 구현되지 않았다.
`tests/rag/test_document.py`에 운영 문서·CS 생성/필드 보존 2개 사례가 있으나 이번에는 실행하지 않았다.
기존 View 검증 범위·한계는 [6-2A-2 보고서](RAG_KNOWLEDGE_VIEW_6-2A-2.md),
적용 절차는 [Migration 안내](../db/migrations/README.md)를 참고한다.

12. 내부 시뮬레이션 테이블
12.1 simulation.user_profiles
합성 사용자 행동을 결정하기 위한 내부 성향을 저장한다.
컬럼	타입	제약조건	설명
user_id	BIGINT	PK, FK	사용자
player_type	VARCHAR(20)	NOT NULL, CHECK	플레이 성향
payer_profile	VARCHAR(20)	NOT NULL, CHECK	목표 결제 성향
login_probability	NUMERIC(5,4)	NOT NULL	기본 접속 확률
failure_sensitivity	NUMERIC(5,4)	NOT NULL	패배 민감도
crash_sensitivity	NUMERIC(5,4)	NOT NULL	장애 민감도
random_seed	INTEGER	NOT NULL	사용자별 난수 시드
허용되는 플레이 성향:
light
normal
hardcore
churn_risk
허용되는 결제 성향:
non_payer
low
middle
high
이 테이블은 합성 데이터 생성기에서만 사용한다.
SQL Agent는 이 테이블을 조회할 수 없다.

12.2 simulation.incident_rules
운영 사건을 합성 데이터에 주입하기 위한 내부 설정을 저장한다.
컬럼	타입	제약조건	설명
incident_rule_id	SMALLINT	PK	사건 규칙 식별자
incident_code	VARCHAR(50)	UNIQUE, NOT NULL	사건 코드
starts_at	TIMESTAMPTZ	NOT NULL	사건 시작
ends_at	TIMESTAMPTZ	NULL	사건 종료
target_platform	VARCHAR(10)	NULL	대상 플랫폼
target_stage_id	SMALLINT	FK, NULL	대상 스테이지
target_version_id	SMALLINT	FK, NULL	대상 버전
parameter_config	JSONB	NOT NULL	생성기 내부 설정
parameter_config 예시:
{
  "crash_probability": 0.18,
  "recommended_power_multiplier": 1.2,
  "enemy_attack_multiplier": 1.25,
  "adēna_win_bonus_pp": 15
}
해당 설정은 운영 데이터에 직접 노출되지 않는다.

13. 평가 데이터 테이블
13.1 evaluation.incident_ground_truth
운영 사건의 실제 원인과 기대 결과를 저장한다.
컬럼	타입	제약조건	설명
ground_truth_id	SMALLINT	PK	정답 식별자
incident_code	VARCHAR(50)	UNIQUE, NOT NULL	사건 코드
expected_cause	TEXT	NOT NULL	실제 원인
expected_evidence	JSONB	NOT NULL	기대 근거
expected_metrics	JSONB	NOT NULL	목표 지표
evaluation_notes	TEXT	NULL	평가 참고사항
예상 사건:
stage_1_4_difficulty_spike
ios_stage_1_3_crash
adena_balance_issue
이 테이블은 자동 평가 코드에서만 접근한다.
SQL Agent 및 RAG Agent에는 접근 권한을 제공하지 않는다.

14. 주요 테이블 관계
erDiagram
    USERS ||--o{ SESSIONS : creates
    USERS ||--o{ USER_CHARACTERS : owns
    USERS ||--o{ USER_RESOURCES : has
    USERS ||--o{ PAYMENTS : makes
    USERS ||--o{ GACHA_PULLS : performs
    USERS ||--o{ GROWTH_EVENTS : performs
    USERS ||--o{ CS_TICKETS : submits

    CHARACTERS ||--o{ USER_CHARACTERS : acquired_as
    CHARACTERS ||--o{ GACHA_PULLS : result

    STAGES ||--o{ STAGE_ATTEMPTS : attempted
    STAGES ||--o{ CS_TICKETS : referenced_by

    GAME_VERSIONS ||--o{ SESSIONS : used_by
    GAME_VERSIONS ||--o{ CRASH_EVENTS : occurs_on
    GAME_VERSIONS ||--o{ KNOWLEDGE_DOCUMENTS : referenced_by

    SESSIONS ||--o{ STAGE_ATTEMPTS : contains
    SESSIONS ||--o{ GROWTH_EVENTS : contains
    SESSIONS ||--o{ GACHA_PULLS : contains
    SESSIONS ||--o{ CRASH_EVENTS : ends_with

    STAGE_ATTEMPTS ||--|{ STAGE_PARTY_MEMBERS : uses
    STAGE_ATTEMPTS ||--o| CRASH_EVENTS : interrupted_by

    USER_CHARACTERS ||--o{ STAGE_PARTY_MEMBERS : selected_as
    USER_CHARACTERS ||--o{ GROWTH_EVENTS : upgraded

    PRODUCTS ||--o{ PAYMENTS : purchased_as
    PAYMENTS ||--o{ REFUNDS : refunded_by

15. 저장하지 않는 파생 데이터
다음 값은 별도 컬럼으로 저장하지 않는다.
가입 후 경과 일수
analysis_date::date - signup_at::date
세션 시간
ended_at - started_at
전투력 비율
user_power_snapshot::numeric / recommended_power_snapshot
D1 리텐션
가입일 다음 날 세션 존재 여부로 계산한다.
결제 등급
분석 기간 또는 전체 누적 결제 금액을 기준으로 SQL에서 계산한다.
연속 패배 횟수
사용자와 스테이지 기준 전투 로그에 윈도 함수 등을 적용해 계산한다.
장기 체류 여부
동일 스테이지의 실패 횟수와 진행 정체 기간을 기준으로 계산한다.
다음 날 미접속 여부
다음 날짜의 세션 존재 여부로 계산한다.

16. 권장 인덱스
사용자
ops.users(signup_at)
ops.users(platform)
ops.users(current_stage_id)
세션
ops.sessions(user_id, started_at)
ops.sessions(game_version_id, started_at)
ops.sessions(platform, started_at)
스테이지 전투
ops.stage_attempts(stage_id, attempted_at)
ops.stage_attempts(result, attempted_at)
ops.stage_attempts(session_id)
파티 편성
ops.stage_party_members(user_character_id)
강제 종료
ops.crash_events(occurred_at)
ops.crash_events(game_version_id, occurred_at)
ops.crash_events(stage_attempt_id)
결제와 환불
ops.payments(user_id, paid_at)
ops.payments(product_id, paid_at)
ops.refunds(payment_id)
고객 문의
ops.cs_tickets(category, created_at)
ops.cs_tickets(related_stage_id, created_at)
운영 문서
ops.knowledge_documents(document_type, created_at)
ops.knowledge_documents(game_version_id)
ops.knowledge_documents(stage_id)
MVP에서는 테이블 파티셔닝을 사용하지 않는다.
사용자 10,000명·90일 규모로 확장한 뒤 stage_attempts, sessions, resource_transactions 등 대규모 이벤트 테이블의 날짜 파티셔닝을 검토한다.

17. 삭제 및 변경 규칙
기준 정보
캐릭터, 스테이지, 상품, 게임 버전은 이벤트 데이터에서 참조될 수 있으므로 물리적으로 삭제하지 않는다.
대신 다음과 같은 상태 컬럼을 사용한다.
is_active
retired_at
사용자
합성 사용자 데이터는 생성 단위로 전체 초기화할 수 있다.
개별 사용자를 삭제할 때 관련 이벤트가 함께 삭제되는 방식은 MVP에서 사용하지 않는다.
필요한 경우 데이터셋 전체를 재생성한다.
이벤트 데이터
전투, 결제, 환불, 장애 이벤트는 생성 후 직접 수정하지 않는다.
오류가 발견되면 생성 규칙을 수정하고 데이터셋 전체를 다시 생성한다.

18. SQL Agent 권한 — 현재 구현

기존 v0.1의 `gameops_readonly`·`SELECT ON ops.*`·안전한 WITH 허용은 과거 설계안이다.
현재 역할은 `gameops_sql_reader`이며 DB CONNECT·ops USAGE와 다음 두 View의 SELECT만 허용한다.

* `ops.v_user_payment_summary`
* `ops.v_stage_attempt_details`

ops 원본 테이블·RAG View와 simulation·evaluation은 조회 대상이 아니다.
Reader에 DML·DDL·DB CREATE/TEMP·ops CREATE 권한과 숨은 스키마 USAGE를 부여하지 않는다.
R1 프로비저닝과 R2 인증/HBA 구현·격리 검증은 완료했으며 기존 로컬 정상 환경에 재적용하지 않았다.
[R1 절차](READER_PROVISIONING_6-1G-R1.md), [R2 절차](READER_AUTH_6-1G-R2.md)

SQL Tool은 DB 권한 외에도 SQLGlot AST 허용 목록으로 다음을 적용한다.

* 단일 최상위 SELECT와 위 두 View만 허용. **일반·재귀 CTE(`WITH`) 모두 차단**
* DML·DDL·다중 문장·잠금·SELECT INTO·Cast·원본/숨은/카탈로그 테이블 및 목록 밖 함수/AST 차단
* 읽기 전용 트랜잭션, statement timeout 5초·lock timeout 2초
* 501행 수신 후 최대 500행 반환, JSON 측정 기준 1MiB 반환 제한. 수신 메모리 상한은 아님

RAG 전용 Reader는 11.2절의 별도 권한 경계로 구현할 예정이며 기존 SQL Tool을 확장해 문서를 조회하지 않는다.

19. MVP 구현 순서
PostgreSQL 테이블은 다음 순서로 구현한다.
1단계: 기준 정보
1. ops.characters
2. ops.stages
3. ops.game_versions
4. ops.products
2단계: 사용자 상태
1. ops.users
2. ops.user_characters
3. ops.user_resources
3단계: 핵심 플레이 로그
1. ops.sessions
2. ops.stage_attempts
3. ops.stage_party_members
4단계: 성장과 재화
1. ops.growth_events
2. ops.resource_transactions
3. ops.gacha_pulls
4. ops.daily_mission_events
5단계: 결제와 장애
1. ops.payments
2. ops.refunds
3. ops.crash_events
4. ops.cs_tickets
6단계: 문서와 내부 데이터
1. ops.knowledge_documents
2. simulation.user_profiles
3. simulation.incident_rules
4. evaluation.incident_ground_truth

20. MVP 범위에서 제외하는 테이블
다음 기능은 현재 스키마에 포함하지 않는다.
* 길드
* 친구
* PvP 전투 상세
* 랭킹 순위 이력
* 채팅
* 우편함
* 출석 보상
* 캐릭터별 세부 스킬 능력치
* 장비 아이템 개별 인벤토리
* 퀘스트 상세 진행도
* 소환 천장
* 광고 시청
* 푸시 알림
* 쿠폰
* 운영자 계정 및 권한
* 문서 청크 및 벡터 임베딩
하드코어 사용자의 랭킹 콘텐츠 참여는 필요할 경우 별도의 상세 시스템을 만들지 않고 간단한 행동 이벤트로만 확장한다.

21. 스키마 완료 기준
다음 조건을 만족하면 PostgreSQL 스키마 설계가 완료된 것으로 본다.
* 모든 운영 데이터가 특정 사용자와 연결된다.
* 전투는 세션과 스테이지에 연결된다.
* 전투별 파티 캐릭터 3명을 확인할 수 있다.
* 전투 시작 당시 전투력과 권장 전투력을 확인할 수 있다.
* 아데나 편성 여부를 SQL로 계산할 수 있다.
* 강제 종료를 플랫폼, 버전, 스테이지 기준으로 분석할 수 있다.
* 성장 전후 전투력 변화를 추적할 수 있다.
* 재화 잔액과 거래 이력을 검증할 수 있다.
* 결제와 환불이 연결된다.
* CS 문의를 장애·결제·스테이지 데이터와 연결할 수 있다.
* 패치 노트와 운영 공지를 RAG 문서로 사용할 수 있다.
* 사용자 성향과 Ground Truth가 Agent에게 노출되지 않는다.
* SQL Agent가 ops 스키마를 읽기 전용으로 조회할 수 있다.
* 사용자 100명·7일 데이터 생성에 필요한 모든 정보를 표현할 수 있다.
