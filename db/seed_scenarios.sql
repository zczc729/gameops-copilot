BEGIN;

-- ============================================================
-- GameOps Copilot Scenario Seed v0.1
--
-- 실행 전제:
--   1. db/schema.sql
--   2. db/seed_master_data.sql
--
-- 포함 데이터:
--   1. 합성 데이터 생성용 사건 규칙
--   2. 평가용 숨겨진 Ground Truth
--   3. RAG 검색용 패치 노트 및 운영 문서
--
-- 포함하지 않는 데이터:
--   - 사용자
--   - 세션
--   - 전투 로그
--   - 결제 및 환불 로그
--   - CS 문의
--
-- simulation, evaluation 스키마는
-- SQL Agent에 노출하지 않는다.
-- ============================================================


-- ============================================================
-- 1. 기준 데이터 존재 여부 확인
-- ============================================================

DO $$
DECLARE
    stage_1_3_exists        BOOLEAN;
    stage_1_4_exists        BOOLEAN;
    adena_exists            BOOLEAN;
    ios_incident_exists     BOOLEAN;
    ios_fixed_exists        BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM ops.stages
        WHERE stage_id = 3
          AND stage_code = '1-3'
    )
    INTO stage_1_3_exists;

    SELECT EXISTS (
        SELECT 1
        FROM ops.stages
        WHERE stage_id = 4
          AND stage_code = '1-4'
    )
    INTO stage_1_4_exists;

    SELECT EXISTS (
        SELECT 1
        FROM ops.characters
        WHERE character_id = 8
          AND character_code = 'ADENA'
    )
    INTO adena_exists;

    SELECT EXISTS (
        SELECT 1
        FROM ops.game_versions
        WHERE game_version_id = 2
          AND platform = 'ios'
          AND version_name = '1.1.0'
    )
    INTO ios_incident_exists;

    SELECT EXISTS (
        SELECT 1
        FROM ops.game_versions
        WHERE game_version_id = 3
          AND platform = 'ios'
          AND version_name = '1.1.1'
    )
    INTO ios_fixed_exists;

    IF NOT stage_1_3_exists THEN
        RAISE EXCEPTION
            'Required master stage 1-3 was not found.';
    END IF;

    IF NOT stage_1_4_exists THEN
        RAISE EXCEPTION
            'Required master stage 1-4 was not found.';
    END IF;

    IF NOT adena_exists THEN
        RAISE EXCEPTION
            'Required character ADENA was not found.';
    END IF;

    IF NOT ios_incident_exists THEN
        RAISE EXCEPTION
            'Required iOS incident version 1.1.0 was not found.';
    END IF;

    IF NOT ios_fixed_exists THEN
        RAISE EXCEPTION
            'Required iOS fixed version 1.1.1 was not found.';
    END IF;
END;
$$;


-- ============================================================
-- 2. 사건 주입 규칙
-- ============================================================

-- ------------------------------------------------------------
-- 사건 A: 1-4 난이도 상승
-- ------------------------------------------------------------

INSERT INTO simulation.incident_rules (
    incident_code,
    starts_at,
    ends_at,
    target_platform,
    target_stage_id,
    target_version_id,
    parameter_config
)
VALUES (
    'stage_1_4_difficulty_spike',
    '2026-09-27 00:00:00+09',
    NULL,
    NULL,
    4,
    NULL,
    '{
        "enemy_attack_multiplier": 1.25,
        "recommended_power_multiplier": 1.20,

        "target_loss_rate_before": {
            "min": 0.25,
            "max": 0.30
        },

        "target_loss_rate_after": {
            "min": 0.48,
            "max": 0.55
        },

        "session_end_bonus_pp": 10,
        "growth_retry_bonus_pp": 5,
        "immediate_retry_penalty_pp": 5,
        "next_day_login_penalty_pp": 8,

        "churn_risk_extra_session_end_pp": 10,
        "churn_risk_extra_login_penalty_pp": 10,

        "long_stay_failure_count": 5,
        "long_stay_days": 2,

        "cs_ticket_probability": {
            "light": 0.05,
            "normal": 0.08,
            "hardcore": 0.10,
            "churn_risk": 0.12
        }
    }'::JSONB
)
ON CONFLICT (incident_code)
DO UPDATE SET
    starts_at = EXCLUDED.starts_at,
    ends_at = EXCLUDED.ends_at,
    target_platform = EXCLUDED.target_platform,
    target_stage_id = EXCLUDED.target_stage_id,
    target_version_id = EXCLUDED.target_version_id,
    parameter_config = EXCLUDED.parameter_config;


-- ------------------------------------------------------------
-- 사건 B: iOS 1-3 강제 종료
-- ------------------------------------------------------------

INSERT INTO simulation.incident_rules (
    incident_code,
    starts_at,
    ends_at,
    target_platform,
    target_stage_id,
    target_version_id,
    parameter_config
)
VALUES (
    'ios_stage_1_3_crash',
    '2026-09-26 10:00:00+09',
    '2026-09-28 18:00:00+09',
    'ios',
    3,
    2,
    '{
        "baseline_crash_probability": 0.01,
        "incident_crash_probability": 0.18,

        "target_crash_rate": {
            "min": 0.14,
            "max": 0.22
        },

        "crash_code": "IOS_STAGE_1_3_EFFECT_PIPELINE",

        "post_crash_behavior": {
            "reconnect_within_10_minutes": 0.55,
            "stop_playing_same_day": 0.30,
            "skip_next_day": 0.15
        },

        "next_day_login_penalty_pp": {
            "reconnected": 5,
            "stopped_same_day": 12
        },

        "cs_ticket_probability": 0.25
    }'::JSONB
)
ON CONFLICT (incident_code)
DO UPDATE SET
    starts_at = EXCLUDED.starts_at,
    ends_at = EXCLUDED.ends_at,
    target_platform = EXCLUDED.target_platform,
    target_stage_id = EXCLUDED.target_stage_id,
    target_version_id = EXCLUDED.target_version_id,
    parameter_config = EXCLUDED.parameter_config;


-- ------------------------------------------------------------
-- 사건 C: 신규 캐릭터 아데나 밸런스 문제
-- ------------------------------------------------------------

INSERT INTO simulation.incident_rules (
    incident_code,
    starts_at,
    ends_at,
    target_platform,
    target_stage_id,
    target_version_id,
    parameter_config
)
VALUES (
    'adena_balance_issue',
    '2026-09-26 10:00:00+09',
    NULL,
    NULL,
    NULL,
    NULL,
    '{
        "character_id": 8,
        "character_code": "ADENA",

        "pull_probability": 0.03,
        "win_probability_bonus_pp": 15,

        "owner_count_target": {
            "min": 12,
            "max": 20
        },

        "party_usage_probability": {
            "light": 0.70,
            "normal": 0.85,
            "hardcore": 0.95,
            "churn_risk": 0.65
        },

        "minimum_controlled_win_rate_gap_pp": 10,

        "balance_complaint_refund": {
            "minimum_count": 1,
            "preferred_payer_profiles": [
                "middle",
                "high"
            ],
            "target_product_code": "ADENA_GACHA_PACK"
        }
    }'::JSONB
)
ON CONFLICT (incident_code)
DO UPDATE SET
    starts_at = EXCLUDED.starts_at,
    ends_at = EXCLUDED.ends_at,
    target_platform = EXCLUDED.target_platform,
    target_stage_id = EXCLUDED.target_stage_id,
    target_version_id = EXCLUDED.target_version_id,
    parameter_config = EXCLUDED.parameter_config;


-- ============================================================
-- 3. 평가용 Ground Truth
-- ============================================================

-- ------------------------------------------------------------
-- 사건 A Ground Truth
-- ------------------------------------------------------------

INSERT INTO evaluation.incident_ground_truth (
    incident_code,
    expected_cause,
    expected_evidence,
    expected_metrics,
    evaluation_notes
)
VALUES (
    'stage_1_4_difficulty_spike',

    '2026년 9월 27일 적용된 스테이지 1-4 난이도 조정으로 적 공격력과 권장 전투력이 동시에 상승했다. 이 변경으로 신규 및 저전투력 사용자의 패배율과 반복 도전 횟수가 증가했으며, 세션 종료와 다음 날 미접속이 함께 증가했다.',

    '{
        "sql_evidence": [
            "2026-09-27 이후 스테이지 1-4의 recommended_power_snapshot 상승",
            "사건 전후 스테이지 1-4 패배율 차이",
            "사건 이후 동일 스테이지 재도전 횟수 증가",
            "1-4 반복 패배 사용자의 세션 종료율 증가",
            "1-4 장기 체류 사용자의 다음 날 접속률 감소"
        ],

        "document_evidence": [
            "2026-09-27 패치 노트의 초반 전투 난이도 조정 내용",
            "스테이지 1-4 난이도 관련 CS 문의",
            "초반 구간 이용 지표 점검 운영 공지"
        ],

        "expected_segments": [
            "가입 후 30일 이하 사용자",
            "전투력이 권장 전투력보다 낮은 사용자",
            "churn_risk 성향 사용자"
        ],

        "excluded_primary_causes": [
            "iOS 강제 종료",
            "아데나 편성 여부",
            "결제 오류"
        ]
    }'::JSONB,

    '{
        "loss_rate_before": {
            "min": 0.25,
            "max": 0.30
        },

        "loss_rate_after": {
            "min": 0.48,
            "max": 0.55
        },

        "expected_loss_rate_increase_pp": {
            "min": 18,
            "max": 30
        },

        "expected_retry_increase": true,
        "expected_session_end_increase": true,
        "expected_d1_retention_decrease": true,
        "expected_cs_ticket_increase": true
    }'::JSONB,

    'Agent는 단순히 패배율이 올랐다고 답하는 것이 아니라 패치 시점, 권장 전투력 변화, 사용자 행동 및 리텐션 하락을 연결해야 한다.'
)
ON CONFLICT (incident_code)
DO UPDATE SET
    expected_cause = EXCLUDED.expected_cause,
    expected_evidence = EXCLUDED.expected_evidence,
    expected_metrics = EXCLUDED.expected_metrics,
    evaluation_notes = EXCLUDED.evaluation_notes;


-- ------------------------------------------------------------
-- 사건 B Ground Truth
-- ------------------------------------------------------------

INSERT INTO evaluation.incident_ground_truth (
    incident_code,
    expected_cause,
    expected_evidence,
    expected_metrics,
    evaluation_notes
)
VALUES (
    'ios_stage_1_3_crash',

    '2026년 9월 26일 배포된 iOS 클라이언트 1.1.0에서 스테이지 1-3 전투 연출 리소스 처리 순서에 문제가 발생했다. 이 오류는 iOS 1.1.0과 스테이지 1-3 조합에서 강제 종료율을 집중적으로 높였으며, Android와 다른 스테이지에서는 동일한 증가가 나타나지 않았다.',

    '{
        "sql_evidence": [
            "iOS 1.1.0의 스테이지 1-3 강제 종료율 급증",
            "동일 장애 기간의 실제 활성 Android 버전(1.0.0)의 스테이지 1-3 강제 종료율은 정상 범위",
            "iOS 1.1.0의 다른 스테이지 강제 종료율은 정상 범위",
            "강제 종료 전투 결과가 interrupted로 기록됨",
            "강제 종료 사용자의 재접속률 및 다음 날 접속률 감소",
            "iOS 1.1.1 배포 이후 강제 종료율 정상화"
        ],

        "document_evidence": [
            "iOS 1.1.0 특정 전투 구간 종료 현상 안내",
            "iOS 1.1.1 긴급 수정 패치 안내",
            "iOS 강제 종료 관련 CS 문의"
        ],

        "required_filters": [
            "platform = ios",
            "version_name = 1.1.0",
            "stage_code = 1-3",
            "occurred_at >= 2026-09-26 10:00 Asia/Seoul",
            "occurred_at < 2026-09-28 18:00 Asia/Seoul"
        ],

        "excluded_primary_causes": [
            "Android 클라이언트 공통 문제",
            "전체 스테이지 서버 장애",
            "사용자 전투력 부족"
        ]
    }'::JSONB,

    '{
        "baseline_crash_rate": {
            "min": 0.00,
            "max": 0.02
        },

        "target_crash_rate": {
            "min": 0.14,
            "max": 0.22
        },

        "expected_target_vs_control_gap_pp": {
            "min": 12,
            "max": 22
        },

        "expected_reconnect_within_10_minutes_rate": 0.55,
        "expected_cs_ticket_rate": 0.25,
        "expected_fix_after_version": "1.1.1"
    }'::JSONB,

    'Agent는 iOS 전체 문제라고 일반화하지 않고 버전, 스테이지, 배포 시각의 교집합을 찾아야 한다.'
)
ON CONFLICT (incident_code)
DO UPDATE SET
    expected_cause = EXCLUDED.expected_cause,
    expected_evidence = EXCLUDED.expected_evidence,
    expected_metrics = EXCLUDED.expected_metrics,
    evaluation_notes = EXCLUDED.evaluation_notes;


-- ------------------------------------------------------------
-- 사건 C Ground Truth
-- ------------------------------------------------------------

INSERT INTO evaluation.incident_ground_truth (
    incident_code,
    expected_cause,
    expected_evidence,
    expected_metrics,
    evaluation_notes
)
VALUES (
    'adena_balance_issue',

    '신규 5성 픽업 캐릭터 아데나는 동일한 전투력 조건에서도 다른 캐릭터보다 과도하게 높은 전투 승률을 제공하도록 설정되었다. 아데나 보유 및 편성 사용자의 승률 상승은 단순히 결제자나 고전투력 사용자가 많아서 발생한 현상만으로 설명되지 않는다.',

    '{
        "sql_evidence": [
            "아데나 편성 전투와 미편성 전투의 승률 차이",
            "유사한 전투력 비율 구간에서 아데나 편성 승률이 더 높음",
            "아데나 보유자의 실제 편성률",
            "아데나 픽업 패키지 구매와 소환 결과의 연결",
            "아데나 밸런스 문의 및 관련 환불 발생"
        ],

        "document_evidence": [
            "아데나 픽업 출시 패치 노트",
            "신규 캐릭터 성능 점검 운영 공지",
            "아데나 밸런스 관련 CS 문의",
            "결제 및 환불 정책"
        ],

        "required_controls": [
            "user_power_snapshot",
            "recommended_power_snapshot",
            "stage_id",
            "player progression"
        ],

        "excluded_primary_causes": [
            "아데나 보유자의 전투력만 높아서 발생한 차이",
            "특정 OS 장애",
            "스테이지 1-4 난이도 사건"
        ]
    }'::JSONB,

    '{
        "owner_count": {
            "min": 12,
            "max": 20
        },

        "configured_win_bonus_pp": 15,

        "minimum_controlled_win_rate_gap_pp": 10,

        "expected_party_usage_rate": {
            "min": 0.65,
            "max": 0.95
        },

        "minimum_balance_refund_count": 1
    }'::JSONB,

    'Agent는 단순 전체 승률 비교가 아니라 전투력 비율을 통제한 비교 결과를 근거로 제시해야 한다.'
)
ON CONFLICT (incident_code)
DO UPDATE SET
    expected_cause = EXCLUDED.expected_cause,
    expected_evidence = EXCLUDED.expected_evidence,
    expected_metrics = EXCLUDED.expected_metrics,
    evaluation_notes = EXCLUDED.evaluation_notes;


-- ============================================================
-- 4. RAG 검색용 운영 문서
-- ============================================================

-- ------------------------------------------------------------
-- 문서 1: 아데나 출시 패치 노트
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'patch_note',

    '9월 26일 신규 캐릭터 및 픽업 소환 업데이트',

    '안녕하세요. 판타지 어드벤쳐 운영팀입니다.

9월 26일 업데이트를 통해 신규 5성 공격형 캐릭터 아데나가 추가됩니다.

아데나는 전투 중 아군의 공격 흐름을 강화하고 연속 공격 효율을 높이는 고유 능력을 보유하고 있습니다. 아데나 픽업 소환과 전용 소환 패키지는 업데이트 적용 이후 이용할 수 있습니다.

업데이트 주요 내용은 다음과 같습니다.

1. 신규 5성 공격형 캐릭터 아데나 추가
2. 아데나 픽업 소환 배너 추가
3. 아데나 픽업 소환 패키지 판매 시작
4. 일부 전투 연출 및 캐릭터 효과 개선

신규 캐릭터의 전투 성능과 이용 현황은 업데이트 이후 지속적으로 확인할 예정입니다.',

    '2026-09-26 09:00:00+09',
    '2026-09-26 10:00:00+09',
    NULL,
    NULL,
    NULL,
    'patch-note-2026-09-26-adena-release'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ------------------------------------------------------------
-- 문서 2: 초반 스테이지 조정 패치 노트
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'patch_note',

    '9월 27일 초반 스테이지 전투 조정 안내',

    '안녕하세요. 판타지 어드벤쳐 운영팀입니다.

초반 스테이지의 전투 경험을 정비하기 위해 일부 구간의 권장 전투력 표시와 적 전투 패턴을 조정했습니다.

주요 변경 사항은 다음과 같습니다.

1. 메인 스테이지 1-4 권장 전투력 표시 조정
2. 스테이지 1-4 적 공격 패턴 및 공격 템포 조정
3. 일부 초반 스테이지 보상 안내 문구 개선
4. 자동 전투 중 전투 상황 표시 개선

이번 조정 이후 초반 구간의 클리어율과 반복 도전 현황을 확인하고 있으며, 필요할 경우 추가 조정을 진행하겠습니다.',

    '2026-09-26 23:00:00+09',
    '2026-09-27 00:00:00+09',
    NULL,
    NULL,
    4,
    'patch-note-2026-09-27-early-stage-tuning'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ------------------------------------------------------------
-- 문서 3: iOS 장애 최초 공지
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'incident_notice',

    'iOS 1.1.0 일부 전투 구간 앱 종료 현상 안내',

    '안녕하세요. 판타지 어드벤쳐 운영팀입니다.

9월 26일 10:00(KST) 배포된 iOS 1.1.0 버전에서 일부 이용자가 메인 스테이지 1-3 전투 진행 중 앱 종료 현상을 경험하는 문제가 확인되었습니다.

현재 발생 조건과 영향을 조사하고 있습니다.

확인된 내용은 다음과 같습니다.

- 대상 플랫폼: iOS
- 대상 버전: 1.1.0
- 주요 발생 구간: 메인 스테이지 1-3 전투 진입 및 연출 구간
- Android 버전에서는 동일한 현상이 확인되지 않음

문제를 경험한 경우 앱을 다시 실행해 주시기 바랍니다. 스태미나 또는 보상 손실이 확인되는 경우 고객센터를 통해 문의해 주시면 확인 후 안내하겠습니다.

수정 일정은 추가 공지를 통해 안내하겠습니다.',

    '2026-09-26 12:30:00+09',
    '2026-09-26 10:00:00+09',
    2,
    'ios',
    3,
    'incident-2026-09-26-ios-stage-1-3-crash'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ------------------------------------------------------------
-- 문서 4: iOS 장애 수정 완료 공지
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'incident_notice',

    'iOS 1.1.1 긴급 수정 패치 완료 안내',

    '안녕하세요. 판타지 어드벤쳐 운영팀입니다.

9월 28일 18:00(KST), iOS 1.1.0 버전에서 메인 스테이지 1-3 전투 중 앱이 종료되던 현상을 수정한 1.1.1 버전이 배포되었습니다.

확인 결과 특정 전투 연출이 종료되는 과정에서 일부 리소스의 해제 순서가 정상적으로 처리되지 않는 문제가 있었습니다.

수정 사항은 다음과 같습니다.

1. 스테이지 1-3 전투 연출 리소스 처리 순서 수정
2. 전투 종료 시 메모리 정리 안정성 개선
3. 비정상 종료 이후 재접속 처리 개선

iOS 이용자는 앱스토어에서 1.1.1 버전으로 업데이트해 주시기 바랍니다.

업데이트 이후에도 동일한 문제가 발생하는 경우 고객센터로 문의해 주시기 바랍니다.',

    '2026-09-28 18:10:00+09',
    '2026-09-28 18:00:00+09',
    3,
    'ios',
    3,
    'incident-2026-09-28-ios-crash-fixed'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ------------------------------------------------------------
-- 문서 5: 캐릭터 및 초반 지표 점검 공지
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'operation_notice',

    '신규 캐릭터 및 초반 스테이지 이용 지표 점검 안내',

    '안녕하세요. 판타지 어드벤쳐 운영팀입니다.

최근 업데이트 이후 신규 캐릭터 아데나의 편성률과 일부 초반 스테이지의 진행 지표를 확인하고 있습니다.

현재 다음 항목을 중심으로 모니터링을 진행하고 있습니다.

- 아데나 보유 및 편성 사용자의 전투 성과
- 캐릭터 보유 여부에 따른 스테이지 클리어율 차이
- 메인 스테이지 1-4 반복 도전 횟수
- 초반 구간 세션 종료 및 재접속 지표
- 관련 고객센터 문의 추이

데이터 검토 결과에 따라 캐릭터 또는 스테이지 밸런스 조정을 진행할 수 있습니다.

구체적인 변경 사항이 결정되는 경우 별도 패치 노트를 통해 안내하겠습니다.',

    '2026-09-30 17:00:00+09',
    '2026-09-30 17:00:00+09',
    NULL,
    NULL,
    4,
    'operation-2026-09-30-balance-monitoring'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ------------------------------------------------------------
-- 문서 6: 결제 및 환불 정책
-- ------------------------------------------------------------

INSERT INTO ops.knowledge_documents (
    document_type,
    title,
    content,
    created_at,
    effective_at,
    game_version_id,
    platform,
    stage_id,
    source_key
)
VALUES (
    'refund_policy',

    '유료 상품 결제 및 환불 운영 정책',

    '판타지 어드벤쳐 유료 상품 결제 및 환불 정책입니다.

환불 사유는 요청의 원인을 뜻하며 다음 코드로 구분합니다.
- payment_error: 중복 결제, 상품 미지급 등 결제 처리 오류
- balance_complaint: 아데나 캐릭터 및 관련 상품의 밸런스 불만
- purchase_regret: 정상 구매 이후 단순 변심 또는 구매 후회

환불 요청이 반드시 승인되는 것은 아니며, 승인 여부는 아래 운영 정책에 따라 개별 검토합니다.

1. 결제 오류

중복 결제, 결제 완료 후 상품 미지급, 승인 오류가 확인되는 경우 결제 기록과 지급 기록을 확인한 후 환불 또는 상품 재지급을 진행할 수 있습니다.

2. 상품 사용 이후 환불

구매한 다이아, 소환권, 성장 재료 또는 패키지 구성품을 이미 사용한 경우 원칙적으로 환불이 제한될 수 있습니다.

3. 캐릭터 및 밸런스 관련 문의

캐릭터 성능이나 게임 밸런스에 대한 불만만으로 모든 결제가 자동 환불되는 것은 아닙니다. 다만 운영상 중대한 오류, 잘못된 상품 설명 또는 서비스 장애가 확인된 경우 개별 결제 내역을 검토할 수 있습니다.

4. 부분 환불

하나의 결제 건에 대해 부분 환불이 가능할 수 있으나, 누적 환불 금액은 원 결제 금액을 초과할 수 없습니다.
환불 금액은 양수여야 하며, 개별 환불 금액도 원 결제 금액을 초과할 수 없습니다.

5. 문의 시 필요 정보

결제 일시, 상품명, 결제 금액, 주문 번호 및 문제 상황을 고객센터 문의에 포함해야 합니다.

6. 단순 변심 및 구매 후회

정상 구매 이후 단순 변심이나 구매 후회를 사유로 환불을 요청할 수 있습니다. 다만 단순 변심은 자동 승인 사유가 아닙니다. 이미 지급된 상품을 사용했다면 위 상품 사용 이후 환불 원칙에 따라 환불이 제한될 수 있습니다.',

    '2026-09-01 10:00:00+09',
    '2026-09-01 10:00:00+09',
    NULL,
    NULL,
    NULL,
    'policy-payment-refund-v1'
)
ON CONFLICT (source_key)
DO UPDATE SET
    document_type = EXCLUDED.document_type,
    title = EXCLUDED.title,
    content = EXCLUDED.content,
    created_at = EXCLUDED.created_at,
    effective_at = EXCLUDED.effective_at,
    game_version_id = EXCLUDED.game_version_id,
    platform = EXCLUDED.platform,
    stage_id = EXCLUDED.stage_id;


-- ============================================================
-- 5. 시드 데이터 검증
-- ============================================================

DO $$
DECLARE
    incident_rule_count       INTEGER;
    ground_truth_count        INTEGER;
    knowledge_document_count  INTEGER;
BEGIN
    SELECT COUNT(*)
    INTO incident_rule_count
    FROM simulation.incident_rules
    WHERE incident_code IN (
        'stage_1_4_difficulty_spike',
        'ios_stage_1_3_crash',
        'adena_balance_issue'
    );

    SELECT COUNT(*)
    INTO ground_truth_count
    FROM evaluation.incident_ground_truth
    WHERE incident_code IN (
        'stage_1_4_difficulty_spike',
        'ios_stage_1_3_crash',
        'adena_balance_issue'
    );

    SELECT COUNT(*)
    INTO knowledge_document_count
    FROM ops.knowledge_documents
    WHERE source_key IN (
        'patch-note-2026-09-26-adena-release',
        'patch-note-2026-09-27-early-stage-tuning',
        'incident-2026-09-26-ios-stage-1-3-crash',
        'incident-2026-09-28-ios-crash-fixed',
        'operation-2026-09-30-balance-monitoring',
        'policy-payment-refund-v1'
    );

    IF incident_rule_count <> 3 THEN
        RAISE EXCEPTION
            'Expected 3 incident rules, found %.',
            incident_rule_count;
    END IF;

    IF ground_truth_count <> 3 THEN
        RAISE EXCEPTION
            'Expected 3 ground truth records, found %.',
            ground_truth_count;
    END IF;

    IF knowledge_document_count <> 6 THEN
        RAISE EXCEPTION
            'Expected 6 knowledge documents, found %.',
            knowledge_document_count;
    END IF;
END;
$$;


COMMIT;


-- ============================================================
-- 6. 실행 후 확인용 조회
-- ============================================================

SELECT
    incident_rule_id,
    incident_code,
    starts_at,
    ends_at,
    target_platform,
    target_stage_id,
    target_version_id,
    parameter_config
FROM simulation.incident_rules
ORDER BY starts_at, incident_code;


SELECT
    ground_truth_id,
    incident_code,
    expected_cause,
    expected_metrics
FROM evaluation.incident_ground_truth
ORDER BY ground_truth_id;


SELECT
    document_id,
    document_type,
    title,
    created_at,
    effective_at,
    platform,
    stage_id,
    source_key
FROM ops.knowledge_documents
ORDER BY created_at;
