import hashlib
import heapq
import logging
import random
from random import Random as _AdditionalRefundRandom
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable, List, Literal, Optional, Sequence, cast

from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.database import engine
from src.models.analysis_refund_models import AnalysisRefundCompletionOutcome, PlannedAnalysisRefund
from src.models.character_models import CharacterConfig
from src.models.analysis_session_timeline_models import (
    AnalysisSessionTimelineResult,
    PlannedMissionCompletion,
    SavedTimelinePayment,
)
from src.models.refund_models import RefundPaymentContext
from src.models.payment_models import PreparedPaymentRecord
from src.services.analysis_session_timeline_service import (
    TIMELINE_PRIORITIES,
    _AnalysisTimelineCursor,
    _AnalysisTimelinePhase,
    _advance_analysis_timeline_once,
    _create_analysis_timeline_cursor,
    _create_incremental_analysis_timeline_cursor,
    _publish_analysis_timeline_events,
    _close_analysis_timeline_input,
    _finalize_analysis_timeline,
    save_analysis_session_timeline_with_connection,
)
from src.services.payment_service import prepare_payment_records_with_connection
from src.services.historical_payment_service import generate_and_save_historical_payments_with_connection
from src.services.diamond_gacha_service import decide_and_save_daily_diamond_gacha_with_connection
from src.services.free_gacha_service import decide_and_save_daily_free_gacha_with_connection
from src.services.refund_service import (
    complete_refund_with_connection,
    save_prepared_refund_request_with_connection,
)
from src.generators.refund_generator import (
    calculate_refund_revoke_resources,
    is_eligible_refund_payment,
    prepare_refund_request,
    select_required_refund_target_user_ids,
    should_generate_additional_refund,
)
from src.repositories.payment_repository import PAYMENT_GRANT_RESOURCE_TYPES, fetch_payment_product_for_save
from src.repositories.analysis_session_timeline_repository import (
    fetch_latest_timeline_resource_times, fetch_analysis_batch_resource_rows,
)
from src.repositories.resource_transaction_receipts import capture_resource_transaction_ids
from src.repositories.refund_repository import (
    fetch_analysis_refund_request_for_update,
    fetch_refund_payment_context,
    fetch_refund_resource_balances_for_update,
)
from src.generators.crash_generator import (
    determine_post_crash_next_day_login_probability,
    generate_reconnection_started_at,
    select_post_crash_behavior,
)
from src.generators.cs_generator import is_incident_c_cs_experience
from src.generators.stage_attempt_generator import (
    _StageSessionCursor, _StageSessionExecutionContext, _StageSessionPhase, _prepare_stage_attempt_step,
    _start_stage_attempt_step, _finish_stage_attempt_step, _finalize_stage_session,
    determine_account_level,
    _is_stage_difficulty_incident_target,
)
from src.generators.incident_a_generator import (
    validate_incident_a_behavior, incident_a_action_adjustments, incident_a_login_penalties,
    combine_incident_a_login_probability, should_generate_incident_a_cs,
    THREE_LOSS_LOGIN_PENALTY_PP,
)
from src.repositories.incident_a_repository import fetch_incident_a_experience, save_incident_a_difficulty_cs
from src.repositories.crash_repository import update_crash_event_reconnection
from src.services.gacha_service import (
    generate_and_save_gacha_pull_results_with_connection,
)
from src.generation_config import (
    ANALYSIS_START,
    DAILY_SESSION_COUNT_DISTRIBUTIONS,
    DEFAULT_GACHA_BANNER_CODE,
    GAME_TIMEZONE,
    PAYMENT_PRODUCT_AVAILABLE_FROM,
    PAYMENT_SESSION_COUNT_WEIGHTS,
    PAYMENT_SESSION_PROBABILITIES,
    POST_CRASH_BEHAVIORS,
    REFUND_COMPLETION_DELAY_HOURS_RANGE,
    REQUIRED_REFUND_PAYMENT_RULES,
    SESSION_DURATION_RANGES,
    USER_COUNT,
)
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id,
    fetch_required_exp_by_level,
    fetch_stage_configs_by_id,
)
from src.generators.resource_generator import (
    determine_daily_mission_gacha_ticket_reward,
    generate_daily_mission_completed_at,
)
from src.generators.mission_generator import MissionDecision, plan_mission_decision
from src.repositories.daily_mission_repository import insert_started_daily_mission, abandon_daily_mission
from src.services.resource_service import (
    generate_and_save_daily_stamina_recovery_with_connection,
    generate_and_save_initial_resources,
)
from src.models.session_models import GameVersion, SessionUserProfile
from src.generators.d1_generator import d1_date
from src.repositories.d1_repository import fetch_user_signup_at
from src.services.d1_service import decide_d1_login_with_connection
from src.services.general_login_service import prepare_general_login_decision_with_connection
from src.services.d1_bootstrap_service import generate_and_save_new_user_d1_history
from src.generators.session_generator import (
    MAX_SESSION_GENERATION_ATTEMPTS,
    build_session_record,
    calculate_session_end_time,
    determine_session_duration,
    does_session_timing_overlap_any,
    generate_session_records_for_user,
    generate_session_timing,
    select_game_version_id,
)
from src.repositories.session_repository import (
    fetch_game_versions,
    insert_session_records,
)
from src.services.session_service import (
    generate_and_save_initial_stage_history,
)
from src.services.stage_attempt_service import (
    _IncrementalStageRecordsCursor,
    _prepare_incremental_stage_session_with_connection,
    _create_incremental_stage_records_cursor,
    _save_incremental_stage_attempt,
    _sync_incremental_stage_resources,
    _close_incremental_stage_records,
    _fail_incremental_stage_storage,
    _check_incremental_stage_connection,
    prepare_stage_session_with_connection,
    save_stage_session_records_with_connection,
)
from src.models.stage_models import StageConfig
from src.models.stage_attempt_models import PreparedStageSession, SavedStageSessionRecords, StageSessionGenerationResult
from src.models.user_models import GeneratedUser
from src.generators.initial_user_generator import build_users
from src.generators.payment_generator import (
    determine_period_payment_budget,
    generate_payment_times_for_session,
)
from src.repositories.user_repository import (
    ensure_users_table_is_empty,
    fetch_user_payer_profile_with_connection,
    reset_generated_user_data,
    save_users,
    sync_user_last_login_with_connection,
)
from src.services.user_service import parse_arguments, print_generation_summary

from src.services.growth_action_service import (
    generate_and_save_daily_growth_action_with_connection,
)
from src.repositories.incident_repository import fetch_crash_incident_rule

from src.services.cs_service import (
    generate_and_save_crash_cs_ticket_with_connection,
    generate_and_save_required_refund_cs_ticket_with_connection,
    generate_and_save_incident_c_cs_ticket_with_connection,
)


def generate_initial_data(
    seed: int,
) -> List[GeneratedUser]:
    """사용자와 사용자별 historical bootstrap 데이터를 생성·저장한다.

    master data는 사용자 loop 전에 한 번 조회한다. 사용자와 프로필은
    ``save_users()``의 별도 transaction으로 먼저 저장한다. 이후 각 사용자에
    ``random_seed``로 만든 RNG 하나를 할당하고, historical data와 초기 재화를
    사용자별 하나의 transaction으로 저장한다. 전체 사용자 bootstrap을
    하나의 transaction으로 묶지는 않는다.

    Args:
        seed: 사용자 집합을 재현하는 전역 난수 seed.

    Returns:
        생성하고 저장한 사용자 목록.

    Raises:
        ValueError: 사용자, historical data 또는 초기 재화 입력이
            유효하지 않은 경우.
        RuntimeError: 데이터 생성 제약을 충족하지 못한 경우.
        SQLAlchemyError: master 조회나 bootstrap 저장이 실패한 경우.
    """
    required_exp_by_level = fetch_required_exp_by_level()

    stage_configs_by_id = fetch_stage_configs_by_id()

    characters_by_id = fetch_character_configs_by_id()

    game_versions = fetch_game_versions()

    users = build_users(
        seed=seed,
        required_exp_by_level=required_exp_by_level,
    )

    save_users(users)

    for user in users:
        generate_and_save_user_bootstrap(
            user=user,
            analysis_start=ANALYSIS_START,
            stage_configs_by_id=stage_configs_by_id,
            characters_by_id=characters_by_id,
            game_versions=game_versions,
        )

    return users


def generate_and_save_user_bootstrap(
    user: GeneratedUser,
    analysis_start: datetime,
    stage_configs_by_id: dict[int, StageConfig],
    characters_by_id: dict[int, CharacterConfig],
    game_versions: list[GameVersion],
) -> None:
    """한 사용자의 historical data와 초기 재화를 원자적으로 저장한다.

    사용자 seed로 생성한 RNG와 ``engine.begin()``의 connection을
    historical bootstrap과 resource bootstrap에 공유한다. RNG는 과거 도전,
    초기 캐릭터, 과거 파티, 초기 재화 생성 순서로 소비한다. 마지막 접속 동기화
    뒤 별도 결정적 RNG로 과거 결제/스냅샷을 저장하며 기존 RNG를 소비하지 않는다.
    어느 작업이든 실패하면 해당 사용자의 Bootstrap 전체를 rollback한다. 앞서 별도로
    저장한 사용자·프로필은 이 transaction에 포함되지 않는다.

    Args:
        user: bootstrap을 생성할 사용자.
        analysis_start: historical data와 초기 재화의 기준 시각.
        stage_configs_by_id: 스테이지 ID별 master data.
        characters_by_id: 캐릭터 ID별 master data.
        game_versions: historical session에 적용할 production 버전.
    """
    rng = random.Random(user.random_seed)

    with engine.begin() as connection:
        signup_day = user.signup_at.astimezone(GAME_TIMEZONE).date()
        age = (analysis_start.astimezone(GAME_TIMEZONE).date() - signup_day).days
        if 2 <= age <= 7:
            generate_and_save_new_user_d1_history(
                connection, user, analysis_start, stage_configs_by_id,
                characters_by_id, game_versions, rng,
            )
        else:
            generate_and_save_initial_stage_history(
                connection=connection,
                user_id=user.user_id,
                platform=user.platform,
                signup_at=user.signup_at,
                analysis_start=analysis_start,
                current_stage_id=user.current_stage_id,
                player_type=user.player_type,
                current_user_power=user.current_power,
                stage_configs_by_id=stage_configs_by_id,
                characters_by_id=characters_by_id,
                game_versions=game_versions,
                rng=rng,
            )

        generate_and_save_initial_resources(
            connection=connection,
            user_id=user.user_id,
            current_stage_id=user.current_stage_id,
            player_type=user.player_type,
            stage_configs_by_id=stage_configs_by_id,
            occurred_at=analysis_start,
            rng=rng,
        )

        sync_user_last_login_with_connection(connection, user.user_id)

        generate_and_save_historical_payments_with_connection(connection, user, analysis_start)


def group_session_records_by_date(
    session_list: list[tuple[int, dict[str, object]]],
    start_date: date,
    end_date: date,
) -> dict[date, list[tuple[int, dict[str, object]]]]:
    """Session을 시작 날짜와 분석 범위 안의 자정 통과 종료 날짜에 연결한다.

    시작 날짜는 그대로 포함하고, 다른 날짜의 종료 시각이 정확히 자정이면
    종료 날짜에는 포함하지 않는다. 입력 record의 timezone을 그대로 사용하며
    목록·record를 변경하거나 RNG/DB를 사용하지 않는다.

    Args:
        session_list: (실제 Session ID, 시작/종료 시각 record) 목록.
        start_date: 분석 시작 날짜(포함).
        end_date: 분석 종료 날짜(포함).

    Returns:
        시작일과 조건에 맞는 자정 통과 종료일별 Session 목록 dict.
    """
    session_records_by_date: dict[date, list[tuple[int, dict[str, object]]]] = {}

    for session_id, session_record in session_list:
        started_at = session_record["started_at"]
        ended_at = session_record["ended_at"]

        session_started_date = started_at.date()
        session_ended_date = ended_at.date()

        session_records_by_date.setdefault(
            session_started_date,
            [],
        ).append((session_id, session_record))

        if (
            session_started_date != session_ended_date
            and start_date <= session_ended_date <= end_date
            # 종료 경계는 exclusive이므로 자정 자체는 다음 날 활동이 아니다.
            and ended_at.time() != time.min
        ):
            session_records_by_date.setdefault(
                session_ended_date,
                [],
            ).append((session_id, session_record))

    return session_records_by_date


_ANALYSIS_CAUSAL_POLICY_VERSION = "mission-a2-required-payment-b2-v1"


@dataclass(eq=False)
class _PlannedAnalysisSession:
    """실행 전 후보 record와 INSERT 후 ID, 직접 연결할 Crash ID를 담는다.

    session_id와 reconnect_crash_event_id는 일반 후보에서는 None이다.
    후보 동일성은 record 값 비교가 아닌 객체 동일성으로 판단한다.
    실제 실행 중에만 Stage 기록 결과와 확정 결제를 보관하며 원장 성공 후 해제한다.
    """

    record: dict[str, object]
    reconnect_crash_event_id: Optional[int] = None
    session_id: Optional[int] = None
    stage_records: Optional[SavedStageSessionRecords] = None
    prepared_payments: tuple[PreparedPaymentRecord, ...] = ()
    natural_ended_at: Optional[datetime] = None
    diamond_gacha_at: Optional[datetime] = None
    free_gacha_at: Optional[datetime] = None


@dataclass(frozen=True)
class _AnalysisEconomicEventKey:
    """한 사용자·분석 실행 안의 경제 이벤트 식별 정보를 보관한다.

    occurred_at은 원본 논리 시각, event_kind는 Timeline의 payment/reward/mission/
    growth/stamina 또는 refund_request/refund_completion 등의 종류 문자열이다.
    source_order는 Payment의 payment_sequence, 나머지 Timeline 종류의 원본 입력
    index, 환불의 plan_sequence를 그대로 사용할 수 있으며 기준을 통일하지 않는다.

    session_scope는 기존 owner가 보유한 Session 후보 객체 참조이며 Session 없는
    이벤트는 None이다. 후보의 eq=False 동일성을 유지하므로 DB ID 저장이나 종료
    시각 변경으로 범위가 바뀌지 않는다. 전역 Session 순번·실행 간 영속 ID는 아니다.
    날짜 경계는 occurred_at에 남으며 별도 날짜 그룹이나 정렬 정책을 정하지 않는다.

    모든 필드를 명시하고 입력 검증·변환·복사·정렬·DB/RNG 접근은 수행하지 않는다.
    frozen은 필드 재할당만 막으며 Session 내부 상태를 동결하지 않는다. 기존 Timeline
    우선순위는 원래 tuple에 남긴다. 값 동등성은 전역 유일성·중복 실행 방지를 보장하지
    않으며 caller가 같은 Session 참조와 원본 순번을 유지해야 한다.
    환불 동시각 순위나 Session/날짜 경계의 실행 순서를 정의하지 않는다.
    """

    occurred_at: datetime
    event_kind: str
    source_order: int
    session_scope: Optional[_PlannedAnalysisSession]


@dataclass
class _AnalysisEconomicExecutionPosition:
    """한 사용자 실행의 처리 위치·미확정 이벤트 경계·전달 기록을 보관한다.

    last_processed_key는 거래 저장 여부와 별개로 처리 완료한 원본 Key 참조다.
    known_before는 그 시각 미만에 뒤늦게 나타날 이벤트가 없다는 경계이며 None은
    미확정이다. 두 필드는 독립적이며 동일 시각의 실행 허가를 뜻하지 않는다.

    dispatched_completion_sequences는 환불 plan_sequence를 수동 기록하는 집합이다.
    완료 결과별 추가·삭제나 재시도 규칙을 결정하지 않는다. 생략한 집합은 인스턴스마다
    새로 만들며, 명시한 객체는 복사하지 않으므로 caller가 사용자 간 공유를 피해야 한다.
    생성·필드 대입은 Key 비교·정렬·검증·시각 변환·DB/RNG·이벤트 실행을 하지 않는다.
    """

    last_processed_key: Optional[_AnalysisEconomicEventKey] = None
    known_before: Optional[datetime] = None
    dispatched_completion_sequences: set[int] = field(default_factory=set)


@dataclass
class _AnalysisEconomicBatch:
    """One closed D2 input, attached to its original root transaction.

    Keys/plan objects identify logical order; actual INSERT receipts prove ledger
    ownership. The latest batch is kept for duplicate detection and inspection,
    not as a global historical ledger. Failure poisons the enclosing Runtime.
    """

    occurred_at: datetime
    transaction: object
    timeline_keys: tuple[_AnalysisEconomicEventKey, ...]
    completion_plans: tuple[PlannedAnalysisRefund, ...]
    receipts: list[tuple[_AnalysisEconomicEventKey, tuple[int, ...]]] = field(default_factory=list)
    finished: bool = False

    @property
    def completion_sequences(self) -> tuple[int, ...]:
        return tuple(plan.plan_sequence for plan in self.completion_plans)


@dataclass
class _AnalysisEconomicRuntime:
    """같은 owner의 Connection과 현재 증명된 구간만 보관하는 경제 조정 상태.

    source_boundaries의 각 항목은 관련 발생원 전체를 닫은 구간 어댑터의 증거다.
    Session 시작/snapshot만으로 채우면 안 된다. 여러 증거를 요구하는 호출자는
    미확정 항목을 None으로 남겨야 하며, known_before는 모든 항목의 최솟값이다.
    previous_end는 이 지역 증명의 열린 하한이지 마지막 PostgreSQL 거래가 아니다.
    다음 구간에서는 이전 증거를 재사용하지 않고 해당 어댑터의 새 증거로 교체한다.

    completion_outcomes와 dispatched 집합은 전달 완료 기록이다. 실제 미승인
    SKIPPED도 재전달하지 않지만 plan의 완료 시도/성공 표식은 변경하지 않는다.
    Stage/Timeline은 기존 객체 참조다. Session에서는 active_session/storage와
    검증된 발생원 증거까지 연결해야 실행한다. 네 구간 어댑터는 이 참조를 비워 둔다.
    최종 Timeline 결과는 기존 Session 종료 집계가 한 번 소비한 뒤 참조를 해제한다.
    mission_events는 Timeline에 공개한 불변 DTO이며 계획 상태의 복제본이 아니다.
    mission_versions는 그 입력을 증명한 실제 날짜 계획의 버전이다. session_queue는
    현재 owner가 완성한 하루치 큐 참조만 보관하며 Session 소비 뒤 모두 해제한다.
    rollback/오류 뒤에는 State와 함께 폐기하며 RNG/플레이어 상태는 복제하지 않는다.
    """

    connection: Connection
    user_id: int
    position: _AnalysisEconomicExecutionPosition = field(default_factory=_AnalysisEconomicExecutionPosition)
    source_boundaries: dict[str, Optional[datetime]] = field(default_factory=dict)
    pending_completions: tuple[PlannedAnalysisRefund, ...] = ()
    previous_end: Optional[datetime] = None
    input_closed: bool = False
    stage_cursor: Optional[_StageSessionCursor] = None
    timeline_cursor: Optional[_AnalysisTimelineCursor] = None
    active_session: Optional[_PlannedAnalysisSession] = None
    stage_storage: Optional[_IncrementalStageRecordsCursor] = None
    session_timeline_result: Optional[AnalysisSessionTimelineResult] = None
    session_completion_block_reason: Optional[str] = None
    session_queue: tuple[_PlannedAnalysisSession, ...] = ()
    mission_events: dict[date, PlannedMissionCompletion] = field(default_factory=dict)
    mission_versions: dict[date, int] = field(default_factory=dict)
    mission_activity_at: Optional[datetime] = None
    discovering_required_payment: bool = False
    completion_outcomes: dict[int, AnalysisRefundCompletionOutcome] = field(default_factory=dict)
    blocked_completion_sequences: dict[int, str] = field(default_factory=dict)
    same_time_batch: Optional[_AnalysisEconomicBatch] = None
    wait_reason: Optional[str] = None
    phase: Literal["ready", "advancing", "failed"] = "ready"
    pending_natural_end: Optional[datetime] = None


@dataclass
class _DailyAnalysisEventPlan:
    """날짜별 미저장 계획과 이미 처리된 Mission/Growth/Gacha 상태를 보관한다.

    Optional 필드는 추첨 또는 대상 결정 전에는 None이다. processed 상태는
    participant가 이벤트를 만들지 않은 경우에도 재추첨을 막는다.
    mission_revision은 보상/대상/시각 변경 버전이며 저장 여부와 별개다.
    mission_known_before 미만에는 새 미확정 입력이 없다. 이미 계획/공개된 미실행
    Mission은 그 미만에도 존재할 수 있으며 실제 저장은 mission_saved로 구분한다.
    mission_planned_at은 A2 참여/최초 계획의 활동 진입 시각이며 완료 시각과 별개다.
    """

    mission_reward_ticket: Optional[int] = None
    mission_session: Optional[_PlannedAnalysisSession] = None
    mission_completed_at: Optional[datetime] = None
    mission_saved: bool = False
    mission_revision: int = 0
    mission_known_before: Optional[datetime] = None
    mission_planned_at: Optional[datetime] = None
    mission_decision: Optional[MissionDecision] = None
    mission_event_id: Optional[int] = None
    growth_session: Optional[_PlannedAnalysisSession] = None
    growth_processed: bool = False
    gacha_session: Optional[_PlannedAnalysisSession] = None
    gacha_processed: bool = False


@dataclass(frozen=True)
class _AnalysisNoLoginDayClosure:
    """Owner가 생성/요청 마감을 끝낸 연속 빈 날짜의 누적 증거. 원장 시각이 아니다."""

    closed_through: date
    session_economy: tuple[int, datetime]
    actual_session_count: int


@dataclass
class _AnalysisPeriodBarrier:
    """Owner control-flow evidence, not a timestamp inferred from an empty queue.

    Dates are advanced only after the real generation/runner call sites. An
    active crossing battle may certify the final prefix while the Session input
    stays open. Proof is scoped to the original root transaction and discarded
    with the user State on rollback.
    """

    connection: Connection
    transaction: object
    generated_through: Optional[date] = None
    drained_through: Optional[date] = None
    final_initial_queue: tuple[_PlannedAnalysisSession, ...] = ()
    extra_session_closed: bool = False
    final_runner_returned: bool = False
    mission_versions: dict[date, int] = field(default_factory=dict)
    phase: Literal["open", "draining", "passed", "failed"] = "open"
    reason: Optional[str] = None


@dataclass
class _AnalysisPeriodState:
    """사용자 한 명의 복구 날짜, 중단 날짜, 익일 보정과 실행 시간을 보관한다.

    Session 후보와 재접속을 보류하며, Crash 로그인 확률은 다음 날짜의
    최솟값으로 기록한다. 사건 A의 날짜별 조건 감점은 별도 dict에 한 번씩
    저장하고 실제 다음 날짜 생성에서 합산한다. crash_cs_ticket_checked는 이 owner 호출에서
    최초 Crash의 CS 판정을 마쳤는지 뜻하며 음성 판정도 포함한다. 사용자별
    새 owner 호출에서 초기화된다. transaction rollback은 이 메모리를 복원하지 않는다.

    payer_profile은 원본 결제 성향이다. target_payment_count가 None이면 기간의
    결제 횟수 정책 미정이며 0과 구분한다. actual_payment_count는 이번 owner가
    성공 저장한 횟수만 센다. next_payment_sequence는 모든 준비 대상 계획에
    선점하며 Crash 취소 뒤에도 되돌리지 않는다. required_refund_session_id는
    구매 가능 시각을 실제로 가진 Session ID이며 성공 결제나 commit을 뜻하지 않는다.
    required_refund_prepared_payment_sequence는 필수 준비 후보의 임시 순번이며,
    적격 저장 후에는 해당 결제의 대응 순번을 유지해 중복 강제를 막는다.
    required_payment_id만 실제 원장에 저장된 적격 결제를 식별한다. 두 값 모두
    commit 전 내부 상태이며 외부 성공이 아니다. 미저장/부적격 후보의 순번은 해제한다.

    refund_plans는 같은 결제의 복수 요청을 포함한 사용자별 계획 목록이다.
    caller는 next_refund_plan_sequence를 부여하고 증가시켜 계획 순번을 유지한다.
    목록은 추가 순서를 보존하며 시각 정렬, 동시각 우선순위, 재시도를 실행하지 않는다.
    required_refund_id는 필수 요청의 실제 저장 ID이며 required_payment_id와 별개다.
    계획 추가나 is_required 설정만으로 ID가 채워지지 않으며, 요청 저장 성공 후
    caller가 연결한다. 환불 상태 역시 commit 전 잠정 메모리이며 rollback으로 복원되지 않는다.
    required_refund_cs_ticket_id는 실제 필수 요청 뒤 저장한 CS ID다. CS 저장 성공 후에만
    기록하며 동일 owner의 재호출은 SQL/추첨 없이 반환한다. 실패한 State는 폐기한다.
    balance_cs_checked는 사건 C 최초 정상 아데나 편성 경험의 판정 완료(음성 포함)다.
    balance_cs_ticket_id는 별개 원인인 일반 CS ID이며 필수 환불 CS 캐시와 공유하지 않는다.

    last_completed_session_economy는 Timeline 최종 검증, Daily Growth/Gacha와 종료
    시각까지의 기존 요청 저장 경계가 성공한 실제 (Session ID, KST 종료 시각) snapshot이다.
    None은 이번 owner에서 아직 완료된 경제 경계가 없다는 뜻이다. Stage 기록 후
    먼저 갱신되는 last_session_ended_at과 별개이며 Session 객체 변경을 따라가지 않는다.
    미확정 발생원의 부재나 known_before를 증명하지 않으며 외부 rollback 후에는
    이 잠정 증거를 포함한 State 전체를 폐기한다.

    economic_runtime은 발생원 검사를 처음 통과한 구간에서만 지연 생성한다.
    지역 증거, 완료 전달 위치/결과를 사용자 owner 안에서 공유한다. 생성만으로
    Session 실행을 허가하거나 전역 known_before를 확정하지 않는다. 환불 없는 기존 경로는 None이다.
    pending_crash_effects는 아직 행동/CS/Mission 갱신이 끝나지 않은 (Crash ID, 시각)이다.
    last_resolved_crash_at은 그 발생원 처리 성공 근거이며 경제 저장 완료 snapshot이나
    마지막 원장 시각을 대신하지 않는다. 과거 Crash 이력만으로 새 정상 Session을 막지 않는다.
    last_completed_session은 snapshot과 같은 성공 위치의 실제 객체다. resolved_reconnection은
    후속 행동/CS/Mission 갱신이 끝난 Crash가 실제 큐에 넣은 객체이며 실행 전후에도 참조를 유지한다.
    C1의 원본/계획 인덱스는 사용자별 append-only 목록의 새 꼬리만 읽는다.
    unsaved_refund_reservations는 INSERT 전 비거절 예약이며 실제 ID 저장 후 제거한다.
    request/completion heap은 절대 시각 순서의 후보 검색용이고 동시각 정책이 아니다.
    request_frontier_active는 owner가 요청 저장을 다음 완료 경계까지 제한하는 모드다.
    독립 요청-only 내부 caller는 기본 False로 기존 전체 flush 계약을 유지한다.
    no_login_day_closure는 날짜 요청 마감 뒤 누적한 연속 빈 날짜의 증거다. 새 Session 큐가
    있거나 발생원 검사가 실패하면 폐기한다. 다음 빈 날은 당일 계획과 고정 anchor/활동 수만
    확인하며 전체 과거 이벤트를 재탐색하지 않는다. 모두 rollback 뒤 State와 함께 폐기한다.
    """

    recovered_dates: set[date] = field(default_factory=set)
    stopped_dates: set[date] = field(default_factory=set)
    next_day_login_probabilities: dict[date, float] = field(default_factory=dict)
    event_plans: dict[date, _DailyAnalysisEventPlan] = field(default_factory=dict)
    pending_reconnections: dict[date, list[_PlannedAnalysisSession]] = field(
        default_factory=dict,
    )
    actual_session_timings: list[tuple[datetime, datetime, int]] = field(
        default_factory=list,
    )
    last_session_ended_at: Optional[datetime] = None
    crash_cs_ticket_checked: bool = False
    difficulty_cs_checked: bool = False
    required_refund_cs_ticket_id: Optional[int] = None
    balance_cs_checked: bool = False
    balance_cs_ticket_id: Optional[int] = None
    d1_decisions: dict = field(default_factory=dict)
    d1_session_plans: dict = field(default_factory=dict)
    general_session_plans: dict = field(default_factory=dict)
    general_login_decisions: dict = field(default_factory=dict)
    diamond_gacha_decisions: dict = field(default_factory=dict)
    free_gacha_decisions: dict = field(default_factory=dict)
    difficulty_day_penalties: dict[date, dict[str, float]] = field(default_factory=dict)
    difficulty_long_stay_dates: set[date] = field(default_factory=set)
    difficulty_cancelled_mission_days: set[date] = field(default_factory=set)
    payer_profile: Optional[str] = None
    target_payment_count: Optional[int] = None
    actual_payment_count: int = 0
    next_payment_sequence: int = 1
    required_refund_session_id: Optional[int] = None
    required_refund_prepared_payment_sequence: Optional[int] = None
    required_payment_id: Optional[int] = None
    refund_plans: list[PlannedAnalysisRefund] = field(default_factory=list)
    next_refund_plan_sequence: int = 1
    required_refund_id: Optional[int] = None
    last_completed_session_economy: Optional[tuple[int, datetime]] = None
    economic_runtime: Optional[_AnalysisEconomicRuntime] = field(default=None, repr=False)
    pending_crash_effects: Optional[tuple[int, datetime]] = None
    last_resolved_crash_at: Optional[datetime] = None
    last_completed_session: Optional[_PlannedAnalysisSession] = field(default=None, repr=False)
    no_login_day_closure: Optional[_AnalysisNoLoginDayClosure] = None
    resolved_reconnection: Optional[_PlannedAnalysisSession] = field(default=None, repr=False)
    saved_refund_payments: dict[int, SavedTimelinePayment] = field(default_factory=dict, repr=False)
    payment_sequence_by_id: dict[int, int] = field(default_factory=dict, repr=False)
    additional_refund_decisions: dict[int, bool] = field(default_factory=dict)
    refund_plans_by_payment: dict[int, list[PlannedAnalysisRefund]] = field(default_factory=dict, repr=False)
    refund_plans_by_sequence: dict[int, PlannedAnalysisRefund] = field(default_factory=dict, repr=False)
    refund_plan_origins: dict[tuple[int, str, int], PlannedAnalysisRefund] = field(default_factory=dict, repr=False)
    unsaved_refund_reservations: dict[int, dict[int, int]] = field(default_factory=dict)
    refund_request_heap: list[tuple[datetime, int]] = field(default_factory=list, repr=False)
    refund_completion_heap: list[tuple[datetime, int]] = field(default_factory=list, repr=False)
    indexed_refund_plan_count: int = 0
    request_frontier_active: bool = False
    period_barrier: Optional[_AnalysisPeriodBarrier] = field(default=None, repr=False)

    @property
    def remaining_payment_count(self) -> Optional[int]:
        """미정이면 None, 그 외에는 추가 성공 저장 가능한 횟수를 반환한다.

        Returns:
            추가 성공 저장 가능한 횟수. 기간의 결제 목표가 미정이면 None.
        """
        if self.target_payment_count is None:
            return None
        return self.target_payment_count - self.actual_payment_count

    def record_successful_payment(self) -> None:
        """성공 저장한 단건만 집계한다. 미정/상한 도달 시 변경 없이 거부한다.

        owner가 같은 transaction의 통합 원장에서 반환받은 성공 결제만큼 호출한다.
        DB/RNG는 사용하지 않으며 rollback 때 메모리는 복원되지 않는다.

        Raises:
            RuntimeError: 기간 목표가 미정이거나 이미 목표 상한에 도달한 경우.
        """
        if self.target_payment_count is None:
            raise RuntimeError("payment target is undefined for this analysis period")
        if self.actual_payment_count >= self.target_payment_count:
            raise RuntimeError("payment target must not be exceeded")
        self.actual_payment_count += 1


@dataclass(frozen=True)
class _AnalysisPeriodContext:
    """하나의 외부 Connection/RNG와 분석 기간 및 조회한 사건 설정을 공유한다.

    transaction 소유자는 generate_and_save_user_analysis_period이며 participant는
    이 connection에서 별도 commit/rollback하지 않는다. required_refund_available_from이
    None이면 기존 접속 경로이며, 지정 시 필수 상품 구매 가능 시각의 하한이다.
    required_refund_source는 슬롯 예약과 첫 상품 제약에만 사용하며 성공 상태가 아니다.
    """

    connection: Connection
    user_profile: SessionUserProfile
    start_date: date
    end_date: date
    stage_configs_by_id: dict[int, StageConfig]
    required_exp_by_level: dict[int, int]
    characters_by_id: dict[int, CharacterConfig]
    game_versions: list[GameVersion]
    incident_rule: dict[str, object]
    behavior_probabilities: dict[str, float]
    next_day_login_penalty_pp: dict[str, int]
    rng: random.Random
    required_refund_available_from: Optional[datetime] = None
    required_refund_source: Optional[str] = None
    difficulty_incident_rule: Optional[dict[str, object]] = None
    balance_incident_rule: Optional[dict[str, object]] = None
    mission_policy_enabled: bool = False
    signup_at: Optional[datetime] = None


def _read_post_crash_parameters(
    incident_rule: dict[str, object],
) -> tuple[dict[str, float], dict[str, int]]:
    """사건 parameter_config에서 후속 행동 확률과 감점을 읽어 검증한다.

    JSONB 키 순서와 무관하게 POST_CRASH_BEHAVIORS 순서의 확률 dict와
    감점 dict를 반환한다. RNG/DB를 사용하지 않는다. 누락 키는 KeyError,
    잘못된 확률 합계/범위 또는 음수·비정수 감점은 ValueError로 전파한다.
    """
    parameter_config = cast(dict[str, object], incident_rule["parameter_config"])
    behavior_config = cast(dict[str, float], parameter_config["post_crash_behavior"])
    penalty_config = cast(dict[str, int], parameter_config["next_day_login_penalty_pp"])

    if set(behavior_config) != set(POST_CRASH_BEHAVIORS):
        raise ValueError("invalid post-crash behavior configuration")

    # JSONB key order must not change the seeded behavior selection order.
    probabilities = {
        behavior: float(behavior_config[behavior]) for behavior in POST_CRASH_BEHAVIORS
    }
    if any(not 0.0 <= value <= 1.0 for value in probabilities.values()):
        raise ValueError("post-crash probabilities must be between 0 and 1")
    if sum(probabilities.values()) != 1.0:
        raise ValueError("post-crash probabilities must sum to 1")

    penalties = {}
    for key in ("reconnected", "stopped_same_day"):
        value = penalty_config[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("post-crash login penalties must be non-negative integers")
        penalties[key] = value

    return probabilities, penalties


def _build_analysis_timeline_event_key(
    session: _PlannedAnalysisSession,
    event: tuple[datetime, int, int, str, object],
) -> _AnalysisEconomicEventKey:
    """검증·수집된 Timeline 이벤트의 식별 정보와 원본 Session 참조만 연결한다.

    기존 payment/reward/mission/growth/stamina의 시각·종류·원본 순번을 그대로
    보관한다. priority와 payload는 읽거나 복사하지 않으며 시각도 변환하지 않는다.
    입력 Tuple과 Session의 대응은 caller 책임이다. 추가 검증·정렬·위치 갱신·
    환불 우선순위 결정·이벤트 실행·DB/RNG 접근은 수행하지 않는다.
    """
    return _AnalysisEconomicEventKey(
        occurred_at=event[0],
        event_kind=event[3],
        source_order=event[2],
        session_scope=session,
    )


def _analysis_session_started_date(session: _PlannedAnalysisSession) -> date:
    """후보 record의 timezone-aware 시작 시각을 KST 접속 날짜로 반환한다."""
    return cast(datetime, session.record["started_at"]).astimezone(GAME_TIMEZONE).date()


def _analysis_session_timing(
    session: _PlannedAnalysisSession,
) -> tuple[datetime, datetime, int]:
    """후보의 시작·종료 datetime과 분 단위 지속시간 tuple을 반환한다.

    RNG/DB를 사용하지 않으며 실제 Crash 반영 후의 record 시간도 처리한다.
    """
    started_at = cast(datetime, session.record["started_at"])
    ended_at = cast(datetime, session.record["ended_at"])
    return started_at, ended_at, int((ended_at - started_at).total_seconds() // 60)


def _event_is_in_analysis_period(
    context: _AnalysisPeriodContext,
    occurred_at: datetime,
) -> bool:
    """occurred_at의 KST 날짜가 context의 양 끝 날짜를 포함하는지 반환한다."""
    return (
        context.start_date
        <= occurred_at.astimezone(GAME_TIMEZONE).date()
        <= context.end_date
    )


def _mission_session_time_range(
    session: _PlannedAnalysisSession,
    mission_date: date,
) -> Optional[tuple[datetime, datetime]]:
    """Session과 mission_date의 KST 달력 날짜가 겹치는 시간 범위를 반환한다.

    종료 경계는 exclusive이다. 교집합이 1초 미만이면 None을 반환하며
    자정 종료를 다음 날짜 활동으로 포함하지 않는다. RNG/DB는 사용하지 않는다.
    """
    day_start = datetime.combine(mission_date, time.min, tzinfo=GAME_TIMEZONE)
    started_at = max(cast(datetime, session.record["started_at"]), day_start)
    ended_at = min(
        cast(datetime, session.record["ended_at"]),
        day_start + timedelta(days=1),
    )
    if (ended_at - started_at).total_seconds() < 1:
        return None
    return started_at, ended_at


def _refresh_daily_mission_plan(
    context: _AnalysisPeriodContext,
    plan: _DailyAnalysisEventPlan,
    mission_date: date,
    sessions: list[_PlannedAnalysisSession],
    allow_executed_session: bool = False,
    *,
    not_before: Optional[datetime] = None,
) -> None:
    """A2 계획 변경 버전과 증명된 경계의 역행을 검사한다.

    known_before는 이미 알려진 미실행 Mission을 제외한 새 입력의 하한이다.
    그 하한 이전의 공개 입력 취소/새 계획은 소급 적용하지 않고 오류로 전파한다.
    오류 때 기존 부분 변경과 RNG는 복구하지 않는다.
    """
    before = (plan.mission_reward_ticket, plan.mission_session, plan.mission_completed_at, plan.mission_decision)
    bound = plan.mission_known_before
    try:
        if not_before is None:
            _replan_daily_analysis_mission(context, plan, mission_date, sessions, allow_executed_session)
        else:
            _replan_daily_analysis_mission(context, plan, mission_date, sessions, allow_executed_session,
                                          not_before=not_before)
    finally:
        after = (plan.mission_reward_ticket, plan.mission_session, plan.mission_completed_at, plan.mission_decision)
        if before != after:
            plan.mission_revision += 1
    if before != after and bound is not None:
        for at in (before[2], plan.mission_completed_at):
            if at is not None and at.astimezone(timezone.utc) < bound.astimezone(timezone.utc):
                raise ValueError("Mission replan would change input before its proved source boundary")


def _replan_daily_analysis_mission(
    context: _AnalysisPeriodContext,
    plan: _DailyAnalysisEventPlan,
    mission_date: date,
    sessions: list[_PlannedAnalysisSession],
    allow_executed_session: bool = False,
    *,
    not_before: Optional[datetime] = None,
) -> None:
    """미저장 Mission을 유효한 실제/예정 Session 시간 안에 계획한다.

    context의 RNG로 참여를 날짜마다 한 번 판정하고, 신규 결과·추가 보상은
    독립적인 결정적 RNG로 한 번만 정한다. 취소된 완료 시각만 현재 위치
    이후의 미실행 후보에 재배치한다. allow_executed_session은 A2의
    실제 날짜 진입에서 이미 INSERT된 진행 중 Session의 예정 구간을 쓰기 위한 값이다.
    미래 Crash로 잘라진 실제 종료에서 새 과거 시각을 추첨하는 용도로 쓰지 않는다.
    plan을 변경하고 None을 반환한다. 생성된 완료 시각에 대응하는 후보가
    없으면 RuntimeError를 발생시킨다. 실제 활동 진입이 확인된 참여자는
    started 행만 저장하며, 완료 보상 지급이나 결과 재추첨은 수행하지 않는다.
    """
    if plan.mission_saved or plan.mission_reward_ticket == 0:
        return

    candidates = [
        (session, time_range)
        for session in sessions
        for time_range in [_mission_session_time_range(session, mission_date)]
        if time_range is not None
    ]
    if plan.mission_reward_ticket is None and candidates:
        entry = min(a for _, (a, _) in candidates)
        plan.mission_planned_at = max(entry, not_before) if not_before is not None else entry
        plan.mission_reward_ticket = determine_daily_mission_gacha_ticket_reward(
            player_type=context.user_profile.player_type,
            rng=context.rng,
        )
        if plan.mission_reward_ticket and getattr(context, 'mission_policy_enabled', False):
            plan.mission_decision = plan_mission_decision(
                context.user_profile.player_type,context.user_profile.random_seed,mission_date)
            for actual, _ in candidates:
                if actual.session_id is not None:
                    _save_analysis_mission_participation(context,plan,mission_date,actual)
                    break
    if not plan.mission_reward_ticket:
        return

    if plan.mission_completed_at is not None and any(
        session is plan.mission_session
        and started_at <= plan.mission_completed_at < ended_at
        for session, (started_at, ended_at) in candidates
    ):
        return

    plan.mission_session = None
    plan.mission_completed_at = None
    # A cancelled completion must not be moved back into elapsed play time.
    candidates = [
        (session, (max(a, not_before) if not_before is not None else a, b))
        for session, (a, b) in candidates
        if session.session_id is None or allow_executed_session
    ]
    candidates = [(session, (a, b)) for session, (a, b) in candidates
                  if b-a >= timedelta(seconds=1)]
    if not candidates:
        if plan.mission_decision is not None and plan.mission_decision.outcome != 'completed':
            plan.mission_reward_ticket = 0
        return

    completed_at = generate_daily_mission_completed_at(
        mission_date=mission_date,
        session_time_ranges=[time_range for _, time_range in candidates],
        rng=context.rng,
    )
    if plan.mission_decision is not None and plan.mission_decision.outcome != 'completed':
        # Retain the original initial timing RNG trial; the new outcome stream
        # never shifts Stage/Payment draws merely by skipping that trial.
        plan.mission_reward_ticket = 0
        return
    for session, (started_at, ended_at) in candidates:
        if started_at <= completed_at < ended_at:
            plan.mission_session = session
            plan.mission_completed_at = completed_at
            return
    raise RuntimeError("daily mission completion has no matching session")


def _save_analysis_mission_participation(context, plan, day, session):
    """INSERT started only at actual activity entry, independently of eventual outcome."""
    if (not getattr(context,'mission_policy_enabled',False) or plan.mission_decision is None
            or plan.mission_event_id is not None or session.session_id is None
            or _mission_session_time_range(session,day) is None):
        return
    plan.mission_event_id = insert_started_daily_mission(context.connection,context.user_profile.user_id,day)


def _analysis_mission_payload(context, day, plan):
    decision = getattr(plan,'mission_decision',None)
    if decision is None:
        return PlannedMissionCompletion(context.user_profile.user_id,day,plan.mission_completed_at,plan.mission_reward_ticket)
    if decision.outcome != 'completed' or plan.mission_event_id is None:
        raise RuntimeError('Mission completion requires actual started participation')
    return PlannedMissionCompletion(context.user_profile.user_id,day,plan.mission_completed_at,1,
        decision.reward_gold,decision.reward_material,decision.account_exp,plan.mission_event_id)


def _analysis_mission_metadata_matches(plan, event):
    decision = getattr(plan,'mission_decision',None)
    expected = ((decision.reward_gold,decision.reward_material,decision.account_exp,plan.mission_event_id)
                if decision is not None and decision.outcome=='completed' else (0,0,0,None))
    return expected==(event.reward_gold,event.reward_material,event.account_exp,event.daily_mission_event_id)


def _resolve_analysis_mission_exit(context, state, session):
    """A selected abandonment happens only at a real natural exit within that Mission day."""
    if not getattr(context,'mission_policy_enabled',False) or session.record['end_reason']=='crash':
        return
    at = session.record['ended_at']
    if not _event_is_in_analysis_period(context,at):
        return
    plan = state.event_plans.get(at.astimezone(GAME_TIMEZONE).date())
    if (plan is not None and plan.mission_decision is not None and plan.mission_decision.outcome=='abandoned'
            and plan.mission_event_id is not None and not plan.mission_saved):
        abandon_daily_mission(context.connection,context.user_profile.user_id,plan.mission_event_id)
        plan.mission_saved = True


def _refresh_daily_event_plan(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    event_date: date,
    sessions: list[_PlannedAnalysisSession],
    allow_executed_mission: bool = False,
) -> None:
    """분석 기간 안의 event_date에 Mission/Growth/Gacha 미저장 계획을 갱신한다.

    sessions는 현재와 남은 후보다. Growth/Gacha는 접속 날짜가 같은 유효한
    후보 중 context.rng.choice로 각각 독립 선택한다. 저장 완료 또는 no-op
    처리된 계획을 유지한다. allow_executed_mission은 기본 False이며 확인된
    자정 통과 활동에만 적용한다. state의 계획을 변경하고 None을 반환한다.
    """
    if not context.start_date <= event_date <= context.end_date:
        return

    plan = state.event_plans.setdefault(event_date, _DailyAnalysisEventPlan())
    _refresh_daily_mission_plan(
        context,
        plan,
        event_date,
        sessions,
        allow_executed_mission,
        **({"not_before": max(state.last_session_ended_at, state.economic_runtime.position.last_processed_key.occurred_at)
            if state.economic_runtime is not None and state.economic_runtime.position.last_processed_key is not None
            else state.last_session_ended_at} if state.last_session_ended_at is not None else {}),
    )
    candidates = [
        session
        for session in sessions
        if _analysis_session_started_date(session) == event_date
        and session.record["end_reason"] != "crash"
        and _event_is_in_analysis_period(
            context,
            cast(datetime, session.record["ended_at"]),
        )
    ]
    pending_candidates = [
        session for session in candidates if session.session_id is None
    ]

    # Preserve the independent choice rule and lock even a no-op participant call.
    for target_attribute, processed_attribute in (
        ("gacha_session", "gacha_processed"),
        ("growth_session", "growth_processed"),
    ):
        if getattr(plan, processed_attribute):
            continue
        if getattr(plan, target_attribute) not in candidates:
            setattr(plan, target_attribute, None)
        if getattr(plan, target_attribute) is None and pending_candidates:
            setattr(plan, target_attribute, context.rng.choice(pending_candidates))


def _generate_daily_analysis_sessions(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session_date: date,
    reconnections: list[_PlannedAnalysisSession],
) -> list[_PlannedAnalysisSession]:
    """session_date의 일반 접속을 메모리에 생성하고 후보 목록을 반환한다.

    중단 날짜 또는 익일 확률 0이면 RNG/생성기를 호출하지 않는다. 그 외에는
    context의 RNG와 해당 날짜 확률을 기존 생성기에 넘긴다. actual timings,
    reconnections 및 이미 지난 시간은 중복 방지 범위로 전달한다. 시작은 같은
    달력 날짜에 두고 종료의 자정 통과는 허용한다. INSERT는 수행하지 않는다.
    기존 생성기의 ValueError/RuntimeError는 외부 transaction 소유자에게 전파한다.
    """
    if session_date in state.stopped_dates:
        return []
    known_decision = None
    is_d1 = context.signup_at is not None and session_date == d1_date(context.signup_at)
    session_plans = state.d1_session_plans if is_d1 else state.general_session_plans
    if session_date in session_plans:
        return [s for s in session_plans[session_date] if s.session_id is None]
    probability = state.next_day_login_probabilities.get(
        session_date,
        float(context.user_profile.login_probability),
    )
    if is_d1:
        decision = state.d1_decisions.get(session_date)
        if decision is None:
            decision = decide_d1_login_with_connection(
                context.connection, context.user_profile.user_id,
                context.signup_at, context.user_profile.player_type, context.rng,
                float(context.user_profile.login_probability), probability,
                state.difficulty_day_penalties.get(session_date - timedelta(days=1), {}),
                forced_no_login=state.next_day_login_probabilities.get(session_date) == 0.0,
            )
            state.d1_decisions[session_date] = decision
        probability, known_decision = decision.probability, decision.is_login
    else:
        general_decision = prepare_general_login_decision_with_connection(
            context.connection, context.user_profile.user_id, session_date,
            context.user_profile.player_type, float(context.user_profile.login_probability), probability,
            state.difficulty_day_penalties.get(session_date-timedelta(days=1), {}),
        )
        probability = general_decision.probability
    if session_date in state.stopped_dates or probability == 0.0:
        session_plans[session_date] = []
        if not is_d1:
            state.general_login_decisions[session_date] = replace(general_decision, is_login=False)
        return []

    occupied_timings = state.actual_session_timings.copy()
    occupied_timings.extend(
        _analysis_session_timing(session) for session in reconnections
    )
    frontier_times = [
        cast(datetime, session.record["ended_at"]) for session in reconnections
    ]
    if state.last_session_ended_at is not None:
        frontier_times.append(state.last_session_ended_at)
    day_start = datetime.combine(session_date, time.min, tzinfo=GAME_TIMEZONE)
    if frontier_times and max(frontier_times) > day_start:
        # Reserve elapsed time and the mandatory reconnect gap; neither is a DB session.
        occupied_timings.append((day_start, max(frontier_times), 0))

    records = generate_session_records_for_user(
        user_profile=context.user_profile,
        start_date=session_date,
        end_date=session_date,
        game_versions=context.game_versions,
        rng=context.rng,
        login_probability_override=probability,
        existing_session_timings=occupied_timings,
        calendar_day_only=True,
        **({'login_decision_override':known_decision} if is_d1 else {}),
    )
    plans = [_PlannedAnalysisSession(record) for record in records]
    session_plans[session_date] = plans
    if not is_d1:
        state.general_login_decisions[session_date] = replace(general_decision, is_login=bool(plans))
    return plans


def _resolve_required_refund_session_available_from(
    required_refund_source: str,
    start_date: date,
    end_date: date,
) -> datetime:
    """필수 사유와 연속 기간을 검증하고 상품을 구매할 수 있는 최초 KST 시각을 구한다.

    상품 코드의 기존 출시 설정을 재사용하며 DB/RNG를 사용하지 않는다.
    양 끝 날짜를 포함하며 역전 기간과 종료 자정 전 미출시 상품은 거부한다.
    반환값은 기간 시작과 출시 중 늦은 시각이다. 실제 Session의 구매 기회,
    자격·상한·필수 슬롯과 결제 이후 Q 이하의 요청은 기존 owner 경로가 검증한다.
    기간 길이만으로 구매·요청 성공이나 환불 완료를 보장하지 않는다.
    """
    if required_refund_source not in REQUIRED_REFUND_PAYMENT_RULES:
        raise ValueError(f"Unsupported required_refund_source: {required_refund_source}")
    if end_date < start_date:
        raise ValueError("start_date must not be later than end_date")
    period_start = datetime.combine(start_date, time.min, tzinfo=GAME_TIMEZONE)
    period_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    product_code = REQUIRED_REFUND_PAYMENT_RULES[required_refund_source]["product_code"]
    available_from = max(
        period_start,
        PAYMENT_PRODUCT_AVAILABLE_FROM.get(product_code, period_start),
    )
    if available_from >= period_end:
        raise ValueError(
            "required refund product is not released within the analysis period: "
            f"source={required_refund_source}, available_from={available_from.isoformat()}, "
            f"period_end={period_end.isoformat()}"
        )
    return available_from


def _has_required_refund_session_opportunity(
    context: _AnalysisPeriodContext,
    session: _PlannedAnalysisSession,
) -> bool:
    """실제로 실행한 Session에 기간 내 구매 가능 시각이 있는지 RNG/DB 없이 판정한다.

    출시를 가로지른 Session도 인정한다. 정상 종료 정각은 포함하고 Crash 정각과
    분석 종료 다음 날 자정은 제외한다. 준비 후보나 기간 밖 재접속은 인정하지 않는다.
    """
    if context.required_refund_available_from is None or session.session_id is None:
        return False
    started_at, ended_at, _ = _analysis_session_timing(session)
    if ended_at <= started_at or not _event_is_in_analysis_period(context, started_at):
        return False
    paid_at = max(started_at, context.required_refund_available_from)
    period_end = datetime.combine(
        context.end_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE,
    )
    return (
        paid_at < period_end
        and paid_at <= ended_at
        and (session.record["end_reason"] != "crash" or paid_at < ended_at)
    )


def _build_required_refund_session(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
) -> _PlannedAnalysisSession:
    """마지막 날의 미경과 시간에 기존 시간 정책으로 필수 Session 후보 한 건을 만든다.

    caller는 전체 기간의 기존 Session에 구매 기회가 없을 때만 호출한다.
    Crash 중단/익일 접속 금지, 일일 최대 횟수와 남은 최소 지속시간을 먼저 검사한다.
    이후 기존 시간대·시작 분·지속시간 RNG를 최대 100회 사용하며 출시 전, 과거,
    기간 밖 또는 실행/대기 재접속과 겹치는 후보는 버린다. 시각을 당기거나 줄이지 않는다.
    실제 INSERT/Stage/Crash는 기존 실행 경로가 담당한다. 안전한 후보가 없으면
    RuntimeError, 버전/플랫폼 설정 오류는 기존 ValueError를 전파해 rollback한다.
    """
    available_from = context.required_refund_available_from
    if available_from is None:
        raise ValueError("required refund session has no availability rule")
    session_date = context.end_date
    if (
        session_date in state.stopped_dates
        or state.next_day_login_probabilities.get(session_date) == 0.0
    ):
        raise RuntimeError("required refund session conflicts with Crash login restrictions")

    max_count = max(count for count, _ in DAILY_SESSION_COUNT_DISTRIBUTIONS[context.user_profile.player_type])
    existing_count = sum(
        started_at.astimezone(GAME_TIMEZONE).date() == session_date
        for started_at, _, _ in state.actual_session_timings
    )
    if existing_count >= max_count:
        raise RuntimeError("required refund session conflicts with the daily session limit")
    day_start = datetime.combine(session_date, time.min, tzinfo=GAME_TIMEZONE)
    period_end = day_start + timedelta(days=1)
    earliest_start = max(day_start, available_from, state.last_session_ended_at or day_start)
    minimum_duration = SESSION_DURATION_RANGES[context.user_profile.player_type][0]
    if earliest_start + timedelta(minutes=minimum_duration) > period_end:
        raise RuntimeError("required refund session has no remaining time; backdating is not allowed")

    occupied_timings = state.actual_session_timings.copy()
    occupied_timings.extend(
        _analysis_session_timing(session)
        for sessions in state.pending_reconnections.values()
        for session in sessions
    )
    for _ in range(MAX_SESSION_GENERATION_ATTEMPTS):
        timing = generate_session_timing(
            session_date=session_date,
            player_type=context.user_profile.player_type,
            rng=context.rng,
            calendar_day_only=True,
        )
        started_at, ended_at, _ = timing
        if (
            started_at < earliest_start
            or not day_start <= started_at < ended_at <= period_end
            or does_session_timing_overlap_any(timing, occupied_timings)
        ):
            continue
        version_id = select_game_version_id(
            platform=context.user_profile.platform,
            session_start=started_at,
            game_versions=context.game_versions,
        )
        record = build_session_record(
            user_id=context.user_profile.user_id,
            game_version_id=version_id,
            platform=context.user_profile.platform,
            session_timing=timing,
        )
        return _PlannedAnalysisSession(record)
    raise RuntimeError(
        "cannot safely generate a required refund session within the existing timing policy "
        f"after {MAX_SESSION_GENERATION_ATTEMPTS} attempts"
    )


def _build_reconnection_session(
    context: _AnalysisPeriodContext,
    crashed_at: datetime,
    crash_event_id: int,
) -> _PlannedAnalysisSession:
    """Crash와 직접 연결할 신규 재접속 후보를 로그인 재추첨 없이 생성한다.

    context의 RNG를 재접속 지연(1~600초), 기존 성향별 지속시간 순서로
    소비한다. 최초 종료 사유는 logout이며 별도 난수를 소비하지 않는다.
    버전은 새 시작 시각으로 선택한다. 기간 밖 시작도 허용하며
    INSERT는 실행 직전 호출자가 수행한다. delay 범위를 벗어나면 RuntimeError,
    시작 시각에 적용할 버전이 없으면 ValueError를 전파한다.
    """
    started_at = generate_reconnection_started_at(
        crashed_at=crashed_at, rng=context.rng
    )
    delay_seconds = (started_at - crashed_at).total_seconds()
    if not 1 <= delay_seconds <= 600:
        raise RuntimeError("reconnection must start 1 to 600 seconds after crash")

    duration_minutes = determine_session_duration(
        player_type=context.user_profile.player_type,
        rng=context.rng,
    )
    ended_at = calculate_session_end_time(started_at, duration_minutes)
    version_id = select_game_version_id(
        platform=context.user_profile.platform,
        session_start=started_at,
        game_versions=context.game_versions,
    )
    record = build_session_record(
        user_id=context.user_profile.user_id,
        game_version_id=version_id,
        platform=context.user_profile.platform,
        session_timing=(started_at, ended_at, duration_minutes),
    )
    return _PlannedAnalysisSession(record, reconnect_crash_event_id=crash_event_id)


def _apply_post_crash_behavior(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    crash_event_id: int,
    processing_date: date,
    remaining_sessions: list[_PlannedAnalysisSession],
) -> None:
    """후속 행동을 추첨해 일반 후보 취소·재접속·Crash 익일 보정을 반영한다.

    context의 사건 확률/감점과 공유 RNG를 사용한다. 세 행동 모두 실제 Crash
    날짜의 남은 일반 후보를 remaining_sessions에서 취소한다. 감점은 누적하지
    않고 같은 Crash 날짜의 결과 중 최솟값을 state에 기록한다. 재접속은
    processing_date와 같으면 현재 큐에, 이후 날짜면 보류 큐에 넣는다.
    None을 반환하며 재접속 생성 예외는 외부 transaction으로 전파한다.
    """
    crashed_at = cast(datetime, session.record["ended_at"])
    crash_date = crashed_at.astimezone(GAME_TIMEZONE).date()
    behavior = select_post_crash_behavior(
        behavior_probabilities=context.behavior_probabilities,
        rng=context.rng,
    )
    next_date = crash_date + timedelta(days=1)
    base_probability = float(context.user_profile.login_probability)
    probability = determine_post_crash_next_day_login_probability(
        base_login_probability=base_probability,
        post_crash_behavior=behavior,
        next_day_login_penalty_pp=context.next_day_login_penalty_pp,
    )
    state.next_day_login_probabilities[next_date] = min(
        state.next_day_login_probabilities.get(next_date, base_probability),
        probability,
    )
    state.stopped_dates.add(crash_date)
    remaining_sessions[:] = [
        candidate
        for candidate in remaining_sessions
        if candidate.reconnect_crash_event_id is not None
        or _analysis_session_started_date(candidate) != crash_date
    ]

    if behavior == "reconnect_within_10_minutes":
        reconnection = _build_reconnection_session(context, crashed_at, crash_event_id)
        reconnection_date = _analysis_session_started_date(reconnection)
        if reconnection_date == processing_date:
            remaining_sessions.append(reconnection)
            remaining_sessions.sort(
                key=lambda candidate: candidate.record["started_at"]
            )
        else:
            state.pending_reconnections.setdefault(reconnection_date, []).append(
                reconnection
            )


def _validate_analysis_stage_times(
    session: _PlannedAnalysisSession,
    result: StageSessionGenerationResult,
) -> None:
    """Stage 도전·보상·성장의 시각이 실제 Session 범위 안인지 검증한다.

    RNG/DB를 사용하지 않는다. 범위를 벗어나면 RuntimeError를 발생시켜
    외부 transaction의 전체 rollback을 유도한다. 성공하면 None을 반환한다.
    """
    started_at, ended_at, _ = _analysis_session_timing(session)
    for attempt in result.stage_attempt_records:
        if not started_at <= attempt["attempted_at"] <= attempt["ended_at"] <= ended_at:
            raise RuntimeError("stage attempt falls outside actual session time")
    for event in result.stage_reward_records + result.growth_retry_records:
        if not started_at <= event["occurred_at"] <= ended_at:
            raise RuntimeError(
                "stage resource or growth event falls outside actual session time"
            )


def _prepare_analysis_session_economy(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
    *,
    plan: Optional[PlannedAnalysisRefund] = None,
) -> Optional[str]:
    """완성된 owner 큐와 원본 결제 연결을 검증한 뒤 Session 후보들을 연결한다.

    호출자는 daily 계획 갱신/시작 요청 flush 후·Session INSERT 전에 호출한다.
    당일 Mission의 계획 또는 부재, 정상 단일 날짜, 이전 경제 경계, 닫힌 환불 대상과
    재접속 없는 전체 큐를 증명한다. 양의 미저장 Mission의 생존 prefix는 전투 준비
    후에만 확정한다. 과거 Crash는 후속 발생원이 해소됐어야 하며 이력 자체로 금지하지 않는다.
    등록 후보 부재로 미래 환불 부재를 증명하지 않는다. 미지원 경로는 기존
    request-only 일괄 경로에 남긴다. SQL/RNG/완료 시도는 수행하지 않는다.
    """
    if plan is None:
        if len(state.refund_plans) != 1:
            return "request_only_multiple_or_unsealed_plans"
        plan = state.refund_plans[0]
    request = plan.prepared_request
    began, ended, _ = _analysis_session_timing(session)
    candidate = request.completion_candidate_at
    if candidate is None or plan.completion_attempted:
        return "skipped_no_candidate_or_already_attempted"
    for at in (began, ended, candidate, request.requested_at):
        _validate_analysis_refund_completion_position(at, None)
    if not began < candidate < ended:
        return "request_only_session_candidate_outside"
    day = began.astimezone(GAME_TIMEZONE).date()
    if (not context.start_date <= day <= context.end_date
            or (day != ended.astimezone(GAME_TIMEZONE).date()
                and ended.astimezone(GAME_TIMEZONE).date() > context.end_date)
            or session.record["end_reason"] != "logout"):
        return "request_only_session_calendar"
    if state.pending_crash_effects is not None:
        return "request_only_crash_followups_unresolved"
    resolved_reconnect = (session is state.resolved_reconnection
                          and session.reconnect_crash_event_id is not None
                          and state.last_resolved_crash_at is not None)
    if ((day in state.stopped_dates and not resolved_reconnect) or ((state.stopped_dates or state.crash_cs_ticket_checked) and (
            state.last_resolved_crash_at is None or state.last_resolved_crash_at > began))):
        return "request_only_crash_history"
    if any(state.pending_reconnections.values()) or any(
            s.reconnect_crash_event_id is not None and not (resolved_reconnect and s is session)
            for s in upcoming_sessions):
        return "request_only_reconnection_source"
    snapshot = state.last_completed_session_economy
    if (snapshot is None or not state.actual_session_timings
            or snapshot[1] != state.last_session_ended_at
            or state.actual_session_timings[-1][1] != snapshot[1]
            or not snapshot[1] < began):
        return "request_only_unclosed_session"
    if state.last_resolved_crash_at is not None and state.last_resolved_crash_at > snapshot[1]:
        return "request_only_crash_followups_unresolved"
    if any(a.astimezone(GAME_TIMEZONE).date() != b.astimezone(GAME_TIMEZONE).date()
           or b > snapshot[1] for a, b, _ in state.actual_session_timings):
        return "request_only_session_calendar"
    if not upcoming_sessions or upcoming_sessions[0] is not session:
        return "request_only_session_queue_unsealed"
    frontier = began
    for queued in upcoming_sessions:
        a, b, _ = _analysis_session_timing(queued)
        if (queued.session_id is not None or queued.stage_records is not None or queued.prepared_payments
                or a < frontier or b <= a):
            return "request_only_session_queue_unsealed"
        frontier = b
    required_sealed = (
        context.required_refund_source in REQUIRED_REFUND_PAYMENT_RULES and plan.is_required
        and request.refund_source == context.required_refund_source
        and request.payment_id == state.required_payment_id
        and state.required_refund_prepared_payment_sequence is not None
        and state.required_refund_session_id is not None
    )
    # C1 additional은 실제 저장 원본/계획 인덱스를 대조한다. 이후 결제에서
    # 생길 수 있는 후보는 별도 discovery 하한으로 제한하고 부재를 추정하지 않는다.
    additional_sealed = (
        not plan.is_required and request.refund_source == "additional"
        and (_check_analysis_indexed_refund_source(context, state, plan, require_saved=False) is None
             or (context.required_refund_source is None and state.required_payment_id is None
                 and state.required_refund_prepared_payment_sequence is None and state.actual_payment_count > 0))
    )
    if request.user_id != context.user_profile.user_id or not (required_sealed or additional_sealed):
        return "request_only_unsealed_refund_source"
    if (plan.refund_id is None and plan.payment_sequence is None) or (plan.refund_id is not None
            and plan.is_required and state.required_refund_id != plan.refund_id):
        return "request_only_request_not_saved"
    if request.review_status != "approved" or not request.requested_at <= candidate:
        return "request_only_not_approved"
    daily = state.event_plans.get(day)
    if daily is None or daily.mission_reward_ticket is None:
        return "request_only_unresolved_mission"
    if not daily.mission_saved and daily.mission_reward_ticket != 0:
        target, completed = daily.mission_session, daily.mission_completed_at
        if (target is None or not any(target is queued for queued in upcoming_sessions)
                or completed is None or not _mission_session_time_range(target, day)
                or not _mission_session_time_range(target, day)[0] <= completed < _mission_session_time_range(target, day)[1]):
            return "request_only_unresolved_mission"
    for event_date, events in state.event_plans.items():
        if event_date < day and not events.mission_saved and events.mission_reward_ticket != 0:
            closed = (events.mission_known_before is not None and events.mission_session is None
                      and events.mission_known_before >= datetime.combine(event_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE))
            if not closed and (events.mission_reward_ticket is not None or any(a.astimezone(GAME_TIMEZONE).date() == event_date
                                                            for a, _, _ in state.actual_session_timings)):
                return "request_only_unresolved_mission"
        if event_date <= day:
            for target, processed in ((events.growth_session, events.growth_processed),
                                      (events.gacha_session, events.gacha_processed)):
                if not processed and not any(target is queued for queued in upcoming_sessions):
                    # 빈 과거 날짜는 생성 종료/활동 부재가 함께 증명된 경우만 허용한다.
                    cancelled_day_closed = (
                        target is None and event_date < day and event_date in state.stopped_dates
                        and state.last_resolved_crash_at is not None
                        and state.last_resolved_crash_at.astimezone(GAME_TIMEZONE).date() >= event_date
                    )
                    if not cancelled_day_closed and (target is not None or event_date == day or any(
                        a.astimezone(GAME_TIMEZONE).date() == event_date for a, _, _ in state.actual_session_timings
                    )):
                        return "request_only_unclosed_daily_action"
                if processed and target is not None and cast(datetime, target.record["ended_at"]) > began:
                    return "request_only_unclosed_daily_action"
    runtime = state.economic_runtime
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    if (runtime.phase != "ready" or runtime.active_session is not None
            or runtime.connection is not context.connection):
        raise RuntimeError("cannot replace an active or failed economic Session")
    if plan.plan_sequence in runtime.position.dispatched_completion_sequences:
        return "skipped_already_dispatched"
    runtime.active_session = session
    runtime.pending_completions = tuple(p for p in _analysis_refund_candidates(state, ended)
        if began < p.prepared_request.completion_candidate_at < ended)
    runtime.previous_end = snapshot[1]
    runtime.input_closed = False
    runtime.session_completion_block_reason = None
    runtime.session_queue = tuple(upcoming_sessions)
    runtime.mission_events.clear()
    runtime.mission_versions.clear()
    runtime.mission_activity_at = began
    runtime.discovering_required_payment = len(state.refund_plans) > 1 or plan.payment_sequence is not None and not plan.is_required
    runtime.source_boundaries = {
        "owner_queue_and_daily_actions": ended,
        "mission_calendar": (datetime.combine(day + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
                             if daily.mission_saved or daily.mission_reward_ticket == 0 else None),
        "payment_and_refund_discovery": None,  # 전체 Payment 준비가 끝난 뒤 확정한다.
        "stage_and_crash": None,
        "crash_followups": None,
    }
    runtime.position.known_before = None
    return None


def _analysis_incident_a_session_enabled(context, session):
    rule = context.difficulty_incident_rule
    began, ended, _ = _analysis_session_timing(session)
    return (rule is not None and ended > rule["starts_at"]
            and (rule["ends_at"] is None or began < rule["ends_at"])
            and _event_is_in_analysis_period(context,began))


def _arm_analysis_causal_session(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    queue: Sequence[_PlannedAnalysisSession],
) -> None:
    """A2 날짜 진입 또는 B2/C1 결제 발견을 위해 같은 증분 실행을 준비한다.

    후보 부재로 발생원을 닫지 않는다. 실제 결제 준비 뒤 하한을 계산하고,
    실제 결제 저장 뒤에만 필수/추가 계획을 공개한다. 미검증 기존 계획은 실행하지 않는다.
    """
    began, ended, _ = _analysis_session_timing(session)
    midnight = datetime.combine(began.astimezone(GAME_TIMEZONE).date()+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    crossing = (midnight < ended and midnight.date() <= context.end_date
                and _mission_session_time_range(session, midnight.date()) is not None)
    discovery = (state.payer_profile in {"low", "middle", "high"}
                 and _calculate_analysis_refund_completion_lower_bound(began, ended) is not None)
    runtime = state.economic_runtime
    if runtime is not None and runtime.active_session is session:
        return
    _, period_h = _analysis_period_bounds(context)
    period_crossing = (state.period_barrier is not None and began < period_h <= ended)
    mission_economy = (getattr(context,'mission_policy_enabled',False) and _event_is_in_analysis_period(context,began))
    if not crossing and not discovery and not period_crossing and not mission_economy and not _analysis_incident_a_session_enabled(context,session):
        return
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    if runtime.phase != "ready" or runtime.active_session is not None or runtime.connection is not context.connection:
        raise RuntimeError("cannot arm a causal Session on an active or failed runtime")
    runtime.active_session, runtime.session_queue = session, tuple(queue)
    runtime.mission_activity_at = began
    runtime.discovering_required_payment = discovery
    runtime.pending_completions = tuple(p for p in _analysis_refund_candidates(state, min(ended, period_h-timedelta(microseconds=1)))
        if began < p.prepared_request.completion_candidate_at <= ended) if period_crossing else ()
    runtime.input_closed = False
    runtime.mission_events.clear()
    runtime.mission_versions.clear()
    safe_discovery = ((discovery or period_crossing) and state.pending_crash_effects is None
                      and not any(state.pending_reconnections.values())
                      and not any(s.reconnect_crash_event_id is not None for s in queue)
                      and not any(d < began.astimezone(GAME_TIMEZONE).date()
                                  and p.mission_reward_ticket not in (None, 0) and not p.mission_saved
                                  and p.mission_known_before is None for d, p in state.event_plans.items()))
    runtime.session_completion_block_reason = None if safe_discovery else "request_only_unproven_causal_sources"
    runtime.source_boundaries = {"owner_queue_and_daily_actions": ended, "mission_calendar": None,
        "payment_and_refund_discovery": None, "stage_and_crash": None, "crash_followups": None}
    runtime.position.known_before = None


def _update_analysis_refund_discovery(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, runtime: _AnalysisEconomicRuntime,
) -> None:
    """미관찰 결제의 완료 하한을 유지한다. B2 확정 전에는 미래 후보 부재를 단정하지 않는다."""
    session = cast(_PlannedAnalysisSession, runtime.active_session)
    end = cast(datetime, session.record["ended_at"])
    if runtime.input_closed:
        runtime.source_boundaries["payment_and_refund_discovery"] = end
        return
    observed = {p.prepared.payment_sequence for p in cast(_AnalysisTimelineCursor, runtime.timeline_cursor).payments}
    bounds = [_calculate_analysis_refund_completion_lower_bound(p.paid_at, end)
              for p in session.prepared_payments if p.payment_sequence not in observed]
    runtime.source_boundaries["payment_and_refund_discovery"] = min([end]+[b for b in bounds if b is not None])


def _update_analysis_mission_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    runtime: _AnalysisEconomicRuntime,
    guaranteed_end: datetime,
) -> tuple[PlannedMissionCompletion, ...]:
    """실제 진입한 날짜들의 고정 전투 prefix만 공개한다. 추첨/재계획은 없다.

    미래 Crash/재접속은 guaranteed_end 이전에 발생하지 않는다.
    현재 Session의 M < guaranteed_end만 실제 생존이 증명된다. 이후의
    취소/재계획은 기존 executed-session 제외 규칙으로 이 경계를 거슬러 오지 못한다.
    아직 진입하지 않은 날짜에는 증명을 확장하지 않는다.
    """
    session = cast(_PlannedAnalysisSession, runtime.active_session)
    start_day = _analysis_session_started_date(session)
    entered_day = (runtime.mission_activity_at or cast(datetime, session.record["started_at"])).astimezone(GAME_TIMEZONE).date()
    bounds = []
    for offset in range((entered_day-start_day).days+1):
        day = start_day+timedelta(days=offset)
        horizon = datetime.combine(day+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
        if not context.start_date <= day <= context.end_date:
            continue
        daily = state.event_plans.get(day)
        if _mission_session_time_range(session, day) is None:
            # 원본 Generator의 최소 1초 활동 계약상 Mission이 발생할 수 없다.
            # 빈 계획이라는 사실 대신 고정된 예정 활동 교집합으로 부재를 증명한다.
            bounds.append(horizon)
            continue
        if daily is None or daily.mission_reward_ticket is None:
            runtime.source_boundaries["mission_calendar"] = None
            return tuple(runtime.mission_events.values())
        existing = runtime.mission_events.get(day)
        if existing is not None and (
            runtime.mission_versions.get(day) != daily.mission_revision
            or daily.mission_session is not session or daily.mission_completed_at != existing.completed_at
            or daily.mission_reward_ticket != existing.reward_ticket
            or not _analysis_mission_metadata_matches(daily,existing)
        ):
            raise ValueError("published Mission source changed after its proved boundary")
        if daily.mission_saved or daily.mission_reward_ticket == 0:
            bound = horizon
        elif daily.mission_session is session and daily.mission_completed_at is not None:
            completed = daily.mission_completed_at
            natural_end = (runtime.pending_natural_end if runtime.pending_natural_end is not None
                else runtime.stage_storage.natural_ended_at if runtime.stage_storage is not None else None)
            cancelled_future = natural_end is not None and completed > natural_end
            if not cancelled_future and not cast(datetime, session.record["started_at"]) <= completed < cast(datetime, session.record["ended_at"]):
                raise ValueError("Mission source lies outside its planned Session")
            bound = min(guaranteed_end, horizon)
            inclusive_exit = runtime.pending_natural_end == completed == bound
            if not cancelled_future and (completed < bound or inclusive_exit) and existing is None:
                runtime.mission_events[day] = _analysis_mission_payload(context,day,daily)
        elif (daily.mission_session is not None and daily.mission_completed_at is not None
              and any(daily.mission_session is s for s in runtime.session_queue)
              and cast(datetime, daily.mission_session.record["started_at"]) >= cast(datetime, session.record["ended_at"])):
            bound = min(guaranteed_end, horizon)
            if runtime.stage_storage is not None and runtime.stage_storage.natural_ended_at is not None:
                # T 정산 때 이미 증명한 미래 Session Mission의 부재 prefix는
                # 현재 Session을 T로 단축해도 유효하다. 새 경계는 만들지 않는다.
                bound = max(daily.mission_known_before or bound, bound)
        elif (daily.mission_session is None and daily.mission_completed_at is None
              and day in state.difficulty_cancelled_mission_days
              and (runtime.pending_natural_end is not None
                   or runtime.stage_storage is not None and runtime.stage_storage.natural_ended_at is not None)):
            bound = max(daily.mission_known_before or guaranteed_end,min(guaranteed_end,horizon))
        else:
            runtime.source_boundaries["mission_calendar"] = None
            return tuple(runtime.mission_events.values())
        if daily.mission_known_before is not None and bound < daily.mission_known_before:
            raise ValueError("Mission source proof must not move backwards")
        daily.mission_known_before = bound
        runtime.mission_versions[day] = daily.mission_revision
        bounds.append(bound)
    # 아직 진입하지 않은 날짜는 계획하지 않는다. 진입 시각까지의 prefix만 증명한다.
    next_day = datetime.combine(entered_day+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    current_bounds = [b for b in bounds if b > (runtime.mission_activity_at or cast(datetime, session.record["started_at"]))]
    runtime.source_boundaries["mission_calendar"] = min(current_bounds+[guaranteed_end, next_day])
    pending = state.pending_crash_effects
    runtime.source_boundaries["crash_followups"] = min(guaranteed_end, pending[1]) if pending is not None else guaranteed_end
    return tuple(runtime.mission_events.values())


def _resolve_analysis_crash_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    crash_event_id: int,
    remaining_sessions: Sequence[_PlannedAnalysisSession],
) -> None:
    """원래 후속 행동·CS·Mission 갱신이 끝난 위치에서만 Crash 발생원을 닫는다.

    당일 정상 후보는 취소됐고 신규 재접속은 실제 Crash보다 1초 이상 늦다.
    남은 활동이 없는 취소 Mission은 날짜의 배타적 상한까지 실제 미발생으로
    확정한다. 이미 기록된 경제 시각 이전의 새 Mission은 보정 없이 거부한다.
    """
    ended = cast(datetime, session.record["ended_at"])
    day = ended.astimezone(GAME_TIMEZONE).date()
    if state.pending_crash_effects != (crash_event_id, ended) or day not in state.stopped_dates:
        return  # 후속 효과의 실행 근거가 없으면 pending을 해제하지 않는다.
    future = list(remaining_sessions) + [s for queue in state.pending_reconnections.values() for s in queue]
    for mission_day, daily in state.event_plans.items():
        if mission_day > day:
            continue
        horizon = datetime.combine(mission_day + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
        if daily.mission_saved or daily.mission_reward_ticket == 0 or (
            mission_day in state.stopped_dates and daily.mission_session is None
            and not any(_mission_session_time_range(s, mission_day) is not None for s in future)
        ):
            daily.mission_known_before = horizon
    runtime = state.economic_runtime
    if runtime is not None and runtime.active_session is session:
        for mission_day in runtime.mission_versions:
            daily = state.event_plans[mission_day]
            if (not daily.mission_saved and daily.mission_completed_at is not None
                    and runtime.position.last_processed_key is not None):
                _validate_analysis_refund_completion_position(
                    daily.mission_completed_at, runtime.position.last_processed_key.occurred_at,
                )
            runtime.mission_versions[mission_day] = daily.mission_revision
        runtime.source_boundaries["crash_followups"] = ended
    _validate_analysis_refund_completion_position(ended, state.last_resolved_crash_at)
    state.last_resolved_crash_at = ended
    state.resolved_reconnection = next((s for s in future if s.reconnect_crash_event_id == crash_event_id), None)
    state.pending_crash_effects = None


def _block_analysis_session_completion(
    runtime: _AnalysisEconomicRuntime, reason: str,
    plans: Optional[Sequence[PlannedAnalysisRefund]] = None,
) -> None:
    """미지원 후보는 전달하지 않고 요청-only로 남기며 실행/부족으로 기록하지 않는다."""
    blocked = runtime.pending_completions if plans is None else plans
    cursor = runtime.stage_cursor
    crash_end = (cursor.result.stage_attempt_records[cursor.result.crash_attempt_index]["ended_at"]
        if cursor is not None and cursor.result.crash_attempt_index is not None else None)
    for plan in blocked:
        # Crash shortens this Session; a later candidate belongs to a future gap/reconnect.
        if crash_end is None or cast(datetime, plan.prepared_request.completion_candidate_at) <= crash_end:
            runtime.blocked_completion_sequences[plan.plan_sequence] = reason
    if plans is None:
        runtime.session_completion_block_reason = reason
    runtime.pending_completions = tuple(p for p in runtime.pending_completions
        if p.plan_sequence not in runtime.blocked_completion_sequences)
    logging.getLogger(__name__).warning(
        "Analysis session refund completion remains request-only: user_id=%s reason=%s", runtime.user_id, reason,
    )


def _drain_analysis_session_economy(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, runtime: _AnalysisEconomicRuntime,
) -> None:
    """확정된 prefix만 조정기로 실행하고 다음 Stage 입력을 기다리는 지점에서 반환한다."""
    while True:
        previous_block = runtime.session_completion_block_reason
        status = _advance_analysis_economy(context, state, runtime)
        if status == "progressed":
            continue
        if runtime.session_completion_block_reason != previous_block:
            continue  # 한 번 차단한 후보를 제외한 원본 Timeline만 계속 저장한다.
        timeline = cast(_AnalysisTimelineCursor, runtime.timeline_cursor)
        if status == "wait" and runtime.wait_reason == "d2_input_open":
            return
        if status == "wait" and timeline.phase is _AnalysisTimelinePhase.READY:
            raise RuntimeError("sealed Session timeline cannot advance: " + str(runtime.wait_reason))
        return


def _publish_analysis_causal_prefix(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, runtime: _AnalysisEconomicRuntime,
    through: datetime, through_kind: str = "stamina",
    *, guaranteed_end: Optional[datetime] = None,
) -> None:
    """A2: 자정 미만 원장을 먼저 실행하고 실제 날짜 진입에서만 새 Mission을 계획한다.

    전투의 Crash 여부나 실제 미래 종료를 읽지 않고 원본 예정 Session 구간을 쓴다.
    microsecond 배타 prefix는 조회 경계일 뿐 이벤트/후보 시각을 변경하지 않는다.
    """
    session = cast(_PlannedAnalysisSession, runtime.active_session)
    storage = cast(_IncrementalStageRecordsCursor, runtime.stage_storage)
    timeline = cast(_AnalysisTimelineCursor, runtime.timeline_cursor)
    entered = runtime.mission_activity_at or cast(datetime, session.record["started_at"])
    boundary = datetime.combine(entered.astimezone(GAME_TIMEZONE).date()+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    while boundary < through:
        prefix_end = boundary-timedelta(microseconds=1)
        published = timeline.published_through
        if published is None or (published[0],published[1]) < (prefix_end,TIMELINE_PRIORITIES['stamina']):
            missions = _update_analysis_mission_sources(context, state, runtime, boundary)
            _publish_analysis_timeline_events(context.connection, storage, timeline,
                                             prefix_end, mission_events=missions)
            _drain_analysis_session_economy(context, state, runtime)
        if context.start_date <= boundary.date() <= context.end_date:
            daily = state.event_plans.setdefault(boundary.date(), _DailyAnalysisEventPlan())
            _refresh_daily_mission_plan(context, daily, boundary.date(), [session], True, not_before=boundary)
        runtime.mission_activity_at = boundary
        boundary += timedelta(days=1)
    missions = _update_analysis_mission_sources(context, state, runtime, guaranteed_end or through)
    _publish_analysis_timeline_events(context.connection, storage, timeline, through, through_kind, missions)
    _drain_analysis_session_economy(context, state, runtime)


def _project_analysis_mission_settlement(context, state, runtime, session, step):
    """Prepare a fixed same-time Mission effect for post-loss choices, never write a wallet.

    The original Timeline still pays reward->Mission->growth in D2 order. Only a
    proved non-Crash battle end inside actual scheduled activity can project;
    finalization requires the exact Mission to be actually paid once.
    """
    if not getattr(context,'mission_policy_enabled',False) or step.crash_occurred:
        return
    at = step.attempt_record['ended_at']
    if at >= session.record['ended_at'] or not _event_is_in_analysis_period(context,at):
        return
    day = at.astimezone(GAME_TIMEZONE).date()
    day_start = datetime.combine(day,time.min,tzinfo=GAME_TIMEZONE)
    if (at-max(day_start,session.record['started_at']) < timedelta(seconds=1)
            and step.attempt_record['result']=='loss'):
        return  # 패배 뒤 선택될 자연 종료는 새 날짜의 1초 활동을 증명하지 않는다.
    if day not in state.event_plans or state.event_plans[day].mission_planned_at is None:
        daily = state.event_plans.setdefault(day,_DailyAnalysisEventPlan())
        _refresh_daily_mission_plan(context,daily,day,[session],True,not_before=at)
        runtime.mission_activity_at = at
    daily = state.event_plans[day]
    decision = daily.mission_decision
    if (daily.mission_session is not session or daily.mission_completed_at != at or daily.mission_saved
            or decision is None or decision.outcome!='completed'):
        return
    storage = runtime.stage_storage
    if daily.mission_event_id in storage.projected_missions:
        return
    bonus = (decision.reward_gold,decision.reward_material,decision.account_exp)
    player = storage.cursor.result.updated_player_state
    player.current_gold += bonus[0]
    player.current_growth_material += bonus[1]
    player.account_exp_total += bonus[2]
    player.account_level = determine_account_level(player.account_exp_total,context.required_exp_by_level)
    storage.projected_missions[daily.mission_event_id] = bonus


def _observe_analysis_incident_c(context, state, session, records, index):
    """실제 저장된 최초 정상 아데나 편성 전투 종료에서 일반 CS를 한 번 판정한다.

    저장된 ID의 종료 prefix만 사용하고 음성도 캐시한다. 미래 환불 대상/전투를
    조회하지 않으며 오류·rollback 뒤에는 기존 계약대로 owner State를 폐기한다.
    """
    rule = context.balance_incident_rule
    if state.balance_cs_checked or rule is None or rule.get('incident_code') != 'adena_balance_issue':
        return
    attempt = records.prepared.result.stage_attempt_records[index]
    at = attempt['ended_at']
    if (not _event_is_in_analysis_period(context,at)
            or not is_incident_c_cs_experience(attempt,records.prepared.party_character_ids,
                session.record['platform'],session.record['game_version_id'],rule)):
        return
    state.balance_cs_ticket_id = generate_and_save_incident_c_cs_ticket_with_connection(
        connection=context.connection, user_id=context.user_profile.user_id,
        stage_attempt_id=records.stage_attempt_ids[index], occurred_at=at,
        random_seed=context.user_profile.random_seed,
    )
    state.balance_cs_checked = True


def _observe_analysis_incident_a(context, state, session, storage, step):
    """실제 종료한 한 전투의 사건 경험·일일 감점·최초 CS를 갱신한다.

    미래 도전/예정 Session은 읽지 않는다. 실제 Stage/Session 종료 prefix 집계와
    조건별 dict가 재접속·여러 Session의 중복 감점을 막는다. CS는 실제 두 번째
    대상 패배에서만 별도 RNG로 판정하고 동일 사용자 transaction에 저장한다.
    """
    record = step.attempt_record
    at = record["ended_at"]
    if record["result"] != "loss" or not _event_is_in_analysis_period(context, at):
        return None
    day = at.astimezone(GAME_TIMEZONE).date()
    rule = context.difficulty_incident_rule
    affected = _is_stage_difficulty_incident_target(record["stage_id"],record["attempted_at"],
        session.record["platform"],session.record["game_version_id"],rule)
    streak = storage.cursor.consecutive_loss_count + 1
    if not affected:
        if day in state.difficulty_day_penalties and streak >= 3:
            state.difficulty_day_penalties[day]["three_losses"] = THREE_LOSS_LOGIN_PENALTY_PP[context.user_profile.player_type]
        return None
    validate_incident_a_behavior(rule)
    summary = fetch_incident_a_experience(context.connection,context.user_profile.user_id,rule,at)
    since = summary["known_uncleared_since"]
    long_stay = (summary["stage_losses"] >= rule["parameter_config"]["long_stay_failure_count"]
        or (rule["target_stage_id"] not in storage.cursor.result.updated_player_state.cleared_stage_ids
            and since is not None and (day-since.astimezone(GAME_TIMEZONE).date()).days
                >= rule["parameter_config"]["long_stay_days"]))
    if long_stay:
        state.difficulty_long_stay_dates.add(day)
    penalties = incident_a_login_penalties(rule,context.user_profile.player_type,streak,long_stay)
    state.difficulty_day_penalties.setdefault(day,{}).update(penalties)
    if summary["affected_losses"] == 2 and not state.difficulty_cs_checked:
        state.difficulty_cs_checked = True  # 음성 판정도 사건 기간 중 다시 하지 않는다.
        probability = rule["parameter_config"]["cs_ticket_probability"][context.user_profile.player_type]
        if should_generate_incident_a_cs(context.user_profile.random_seed,"stage_1_4_difficulty_spike",probability):
            save_incident_a_difficulty_cs(context.connection,context.user_profile.user_id,
                storage.records.stage_attempt_ids[-1],rule,at)
    return dict(adjustments=incident_a_action_adjustments(rule,context.user_profile.player_type,long_stay),
                affected_losses=summary["affected_losses"],long_stay=long_stay,occurred_at=at)


def _settle_analysis_natural_end(context, state, runtime, session, at):
    """실제 패배의 session_end T를 기존 D2로 정산하고 미래 미실행분만 취소한다.

    아직 열린 동시각 입력/미실행 지급은 강제로 완료하지 않는다. 정확한 T까지
    저장한 뒤 Session만 UPDATE하며 기존 원장이나 저장된 Mission은 변경하지 않는다.
    """
    storage, timeline = runtime.stage_storage, runtime.timeline_cursor
    runtime.pending_natural_end = at
    old_end = session.record["ended_at"]
    # 공개/지급되지 않은 T 이후 계획만 현재 T에서 취소한다. 이미 증명된
    # 경계보다 과거인 계획은 취소하지 않으며, 버전을 실제 취소와 함께 갱신한다.
    for day,daily in state.event_plans.items():
        if not daily.mission_saved and daily.mission_session is session and daily.mission_completed_at is not None and daily.mission_completed_at > at:
            if day in runtime.mission_events or (daily.mission_known_before is not None and daily.mission_completed_at < daily.mission_known_before):
                raise RuntimeError("natural end cannot cancel a published Mission source")
            daily.mission_session = None
            daily.mission_completed_at = None
            daily.mission_revision += 1
            runtime.mission_versions[day] = daily.mission_revision
            state.difficulty_cancelled_mission_days.add(day)
    midnight = datetime.combine(at.astimezone(GAME_TIMEZONE).date()+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)
    # 실제 생성된 당일 큐와 선택된 종료는 (T, min(원래 종료, 자정))에 이
    # Session의 새 전투/Crash/지급이 없음을 증명한다. 미래 전투는 추첨하지 않는다.
    proof_end = min(old_end,midnight)
    if at.astimezone(GAME_TIMEZONE).date() != _analysis_session_started_date(session) or proof_end <= at:
        tied = [plan for plan in runtime.pending_completions if plan.prepared_request.completion_candidate_at == at]
        if tied:
            _block_analysis_session_completion(runtime,"d2_input_open",tied)
        proof_end = at  # 다음 날짜 큐/같은 시각 입력을 임의로 닫지 않는다.
    runtime.source_boundaries["stage_and_crash"] = proof_end
    _publish_analysis_causal_prefix(context,state,runtime,at,guaranteed_end=proof_end)
    if (any(event[0] <= at for event in timeline.plan.events[timeline.next_event_index:])
            or storage.projected_missions):
        raise RuntimeError("natural end waits for existing D2 inputs: " + str(runtime.wait_reason))
    if any(saved.planned.completed_at > at for saved in timeline.missions) or any(p.prepared.paid_at > at for p in timeline.payments):
        raise RuntimeError("natural end cannot cancel already executed future economics")
    context.connection.execute(text("""
        UPDATE ops.sessions SET ended_at=:at,end_reason='logout'
        WHERE session_id=:sid AND user_id=:uid AND ended_at=:old AND end_reason='logout'
        RETURNING session_id
    """),dict(at=at,sid=session.session_id,uid=context.user_profile.user_id,old=old_end)).scalar_one()
    session.record["ended_at"] = at
    session.natural_ended_at = at
    storage.natural_ended_at = at
    # 미래 Mission은 이 종료 경계 이후 공개하지 않는다. 기존 runner의 A2
    # 갱신이 미실행 계획만 앞으로 재배치하며 참여/결과/보상을 유지한다.
    for day,daily in state.event_plans.items():
        for target,processed in (("growth_session","growth_processed"),("gacha_session","gacha_processed")):
            if old_end > at and getattr(daily,target) is session and not getattr(daily,processed):
                setattr(daily,target,None)
    runtime.source_boundaries = {key: min(value,at) if value is not None else None
                                 for key,value in runtime.source_boundaries.items()}
    runtime.pending_natural_end = None


def _close_analysis_natural_mission_sources(context,state,processing_date):
    """실제 날짜 runner·필수 fallback 종료 뒤 취소 Mission의 미발생만 증명한다.

    날짜를 소모하기 전이나 아직 가능한 재접속/fallback이 있을 때는 닫지 않는다.
    completed/abandoned 전환이나 지급은 하지 않으며 기존 E1 검증을 완화하지 않는다.
    """
    future = [s for queue in state.pending_reconnections.values() for s in queue]
    for day in state.difficulty_cancelled_mission_days:
        daily=state.event_plans[day]
        if (day<=processing_date and not daily.mission_saved and daily.mission_session is None
                and daily.mission_completed_at is None
                and not any(_mission_session_time_range(s,day) is not None for s in future)):
            daily.mission_known_before=datetime.combine(day+timedelta(days=1),time.min,tzinfo=GAME_TIMEZONE)


def _execute_incremental_analysis_stage(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    prepared: PreparedStageSession,
    stage_context: _StageSessionExecutionContext,
    stage_cursor: _StageSessionCursor,
) -> SavedStageSessionRecords:
    """실제 같은 transaction에서 준비/시작/저장 → 시간순 경제 → 종료를 실행한다."""
    runtime = cast(_AnalysisEconomicRuntime, state.economic_runtime)
    runtime.pending_natural_end = None
    storage = _create_incremental_stage_records_cursor(context.connection, prepared.user_id,
        stage_context, stage_cursor, prepared.user_character_id_by_character_id, session.prepared_payments)
    runtime.stage_storage, runtime.stage_cursor = storage, stage_cursor
    runtime.timeline_cursor = _create_incremental_analysis_timeline_cursor(context.connection, storage)
    runtime.source_boundaries["payment_and_refund_discovery"] = stage_context.session_ended_at
    try:
        while stage_cursor.phase is _StageSessionPhase.READY:
            step = _prepare_stage_attempt_step(stage_context, stage_cursor)
            if step is None:
                break
            a, b = step.attempt_record["attempted_at"], step.attempt_record["ended_at"]
            if state.period_barrier is not None and a >= _analysis_period_bounds(context)[1]:
                runtime.source_boundaries["stage_and_crash"] = a
                _pass_analysis_period_barrier(context, state, runtime)
            blocked = [p for p in runtime.pending_completions
                       if p.prepared_request.completion_candidate_at < a
                       and (not stage_cursor.result.stage_attempt_records
                            or p.prepared_request.completion_candidate_at != stage_cursor.result.stage_attempt_records[-1]["ended_at"])]
            if blocked:
                _block_analysis_session_completion(runtime, "request_only_battle_boundary", blocked)
            # A prepared next battle proves all prior settlement inputs without drawing again.
            if any(p.prepared_request.completion_candidate_at < a for p in runtime.pending_completions):
                runtime.source_boundaries["stage_and_crash"] = a
                _publish_analysis_causal_prefix(context, state, runtime, a - timedelta(microseconds=1), guaranteed_end=a)
            end_payments = [p for p in runtime.pending_completions if p.prepared_request.completion_candidate_at == b
                and not step.crash_occurred and any(payment.paid_at == b for payment in session.prepared_payments)]
            if end_payments:
                _block_analysis_session_completion(runtime, "request_only_unclosed_stage_payment_boundary", end_payments)
            _start_stage_attempt_step(stage_context, stage_cursor)
            _save_incremental_stage_attempt(context.connection, storage, len(stage_cursor.result.stage_attempt_records) - 1)
            runtime.previous_end = a
            runtime.source_boundaries["stage_and_crash"] = b
            if state.period_barrier is not None and b >= _analysis_period_bounds(context)[1]:
                _pass_analysis_period_barrier(context, state, runtime)
            _publish_analysis_causal_prefix(context, state, runtime, b, "payment")
            _observe_analysis_incident_c(context, state, session, storage.records, len(storage.records.stage_attempt_ids)-1)
            _project_analysis_mission_settlement(context,state,runtime,session,step)
            experience = _observe_analysis_incident_a(context,state,session,storage,step)
            _finish_stage_attempt_step(stage_context, stage_cursor,
                **({"probability_adjustments": experience["adjustments"]} if experience is not None else {}))
            if (step.attempt_record["result"] == "loss" and not step.crash_occurred
                    and stage_cursor.last_post_loss_action == "session_end"):
                _settle_analysis_natural_end(context,state,runtime,session,b)
        if runtime.pending_completions and not runtime.discovering_required_payment:
            ended = stage_cursor.result.stage_attempt_records[-1]["ended_at"] if stage_cursor.result.stage_attempt_records else stage_context.session_started_at
            blocked = [p for p in runtime.pending_completions if p.prepared_request.completion_candidate_at != ended]
            if blocked:
                _block_analysis_session_completion(runtime, "request_only_no_active_battle", blocked)
        result = stage_cursor.result
        actual_end = (result.stage_attempt_records[result.crash_attempt_index]["ended_at"]
                      if result.crash_attempt_index is not None
                      else storage.natural_ended_at if storage.natural_ended_at is not None else stage_context.session_ended_at)
        runtime.source_boundaries["stage_and_crash"] = actual_end
        if state.period_barrier is not None and actual_end >= _analysis_period_bounds(context)[1]:
            _pass_analysis_period_barrier(context, state, runtime)
        _publish_analysis_causal_prefix(context, state, runtime, actual_end)
        missions = tuple(runtime.mission_events.values())
        _finalize_stage_session(stage_context, stage_cursor,
            **({"natural_ended_at": storage.natural_ended_at} if storage.natural_ended_at is not None else {}))
        records = _close_incremental_stage_records(context.connection, storage,
            game_version_id=cast(int, session.record["game_version_id"]), incident_rule=context.incident_rule)
        _close_analysis_timeline_input(context.connection, storage, runtime.timeline_cursor, missions)
        runtime.input_closed = True
        _drain_analysis_session_economy(context, state, runtime)
        runtime.session_timeline_result = _finalize_analysis_timeline(
            connection=context.connection, stage_records=records, cursor=runtime.timeline_cursor,
        )
        return records
    except Exception:
        runtime.phase = "failed"
        _fail_incremental_stage_storage(storage)
        raise


def _execute_analysis_session(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
) -> tuple[StageSessionGenerationResult, Optional[int]]:
    """후보 한 건 INSERT 후 Payment/Stage를 준비하고 Stage 기록만 저장한다.

    context의 Connection/RNG를 공유하며 날짜별 최초 시작에만 Recovery를
    호출한다. 직접 재접속이면 parent Crash Event를 INSERT한 Session에 연결한다.
    실제 ID에만 결제 기회를 판정하고 모든 준비 대상 순번을 성공 수와 별개로 선점한다.
    비과금/미정/상한/기간 밖은 결제 RNG·상품 조회 없이 건너뛴다. 같은 확정 결제로
    Stage를 준비하고 기록 저장 결과를 session에 보관한다. 경제 저장은 뒤의 원장 책임이다.
    기록 participant가 DB에 저장한 Crash 시각/사유를 메모리 record에도 반영하고
    실제 실행 시간을 state에 등록한다. (Stage 결과, Optional Crash ID)를 반환한다.
    시간 중복, 잘못된 ID 수, Crash 연결/시각 불일치는 RuntimeError이며 DB 예외도
    전파한다. commit/rollback은 이 함수가 수행하지 않는다.

    필수 준비 후보가 없으면 일반 결제가 마지막 슬롯을 소진하지 않게 한 건을 예약한다.
    구매 가능한 예정 구간에서는 max(시작, 출시 시각)부터 기존 계획을 생성하고 첫 건을
    필수 상품으로 전환한다. 계획이 없거나 구매 가능한 시각이 종료 정각뿐이면 한 건을
    준비한다. 준비 순번은 성공 표시가 아니며 실제 Crash 정각/이후 후보는 원장에 그대로
    넘겨 취소하게 하고 임시 표식만 해제한다. 기존 상한과 저장/성공 집계는 바꾸지 않는다.
    """
    started_at, ended_at, _ = _analysis_session_timing(session)
    session.diamond_gacha_at = ended_at
    session.free_gacha_at = ended_at
    if ended_at <= started_at:
        raise RuntimeError("analysis session must have positive duration")
    if (
        state.last_session_ended_at is not None
        and started_at < state.last_session_ended_at
    ):
        raise RuntimeError(
            "analysis session starts before previously executed play ends"
        )
    if does_session_timing_overlap_any(
        _analysis_session_timing(session), state.actual_session_timings
    ):
        raise RuntimeError("analysis sessions overlap")

    if state.period_barrier is not None and started_at >= _analysis_period_bounds(context)[1]:
        barrier = _assert_analysis_period_barrier(context, state)
        if barrier.phase != "passed" or session.reconnect_crash_event_id is None:
            raise RuntimeError("E1 outside Session requires a passed barrier and direct reconnection")
    session_ids = insert_session_records(context.connection, [session.record])
    if len(session_ids) != 1:
        raise RuntimeError("one executed session must return exactly one session ID")
    session.session_id = session_ids[0]
    if getattr(context,'mission_policy_enabled',False) and _event_is_in_analysis_period(context,started_at):
        day = started_at.astimezone(GAME_TIMEZONE).date()
        if day in state.event_plans:
            _save_analysis_mission_participation(context,state.event_plans[day],day,session)
    if session.reconnect_crash_event_id is not None:
        update_crash_event_reconnection(
            connection=context.connection,
            crash_event_id=session.reconnect_crash_event_id,
            reconnected_session_id=session.session_id,
            reconnected_at=started_at,
        )

    session_date = _analysis_session_started_date(session)
    if session_date not in state.recovered_dates:
        generate_and_save_daily_stamina_recovery_with_connection(
            connection=context.connection,
            user_id=context.user_profile.user_id,
            session_id=session.session_id,
            occurred_at=started_at,
        )
        state.recovered_dates.add(session_date)

    required_payment_at: Optional[datetime] = None
    required_payment_sequence: Optional[int] = None
    required_product_constraints: dict[str, Optional[str]] = {}
    needs_required_payment = (
        context.required_refund_source is not None
        and state.required_refund_prepared_payment_sequence is None
    )
    if (
        needs_required_payment
        and _event_is_in_analysis_period(context, started_at)
        and (state.remaining_payment_count is None or state.remaining_payment_count <= 0)
    ):
        raise RuntimeError("required refund payment has no available weekly slot")

    if (
        state.payer_profile != "non_payer"
        and state.remaining_payment_count not in (None, 0)
        and _event_is_in_analysis_period(context, started_at)
    ):
        payment_budget = cast(int, state.remaining_payment_count)
        planning_started_at = started_at
        if needs_required_payment:
            available_from = context.required_refund_available_from
            if available_from is None:
                raise RuntimeError("required refund payment has no availability rule")
            candidate_at = max(started_at, available_from)
            if candidate_at <= ended_at and _event_is_in_analysis_period(context, candidate_at):
                required_payment_at = candidate_at
                # 모든 계획이 필수 시각 이후여야 시각순 첫 건에 상품 제약을 적용할 수 있다.
                planning_started_at = candidate_at
                rule = REQUIRED_REFUND_PAYMENT_RULES[context.required_refund_source]
                required_product_constraints = {
                    "required_first_product_type": rule["product_type"],
                    "required_first_product_code": rule["product_code"],
                }
            else:
                payment_budget -= 1

        if payment_budget == 0 or (required_payment_at is not None and required_payment_at == ended_at):
            payment_times = []
        else:
            payment_times = generate_payment_times_for_session(
                payer_profile=cast(str, state.payer_profile),
                remaining_payment_count=payment_budget,
                session_timing=(planning_started_at, ended_at, session.session_id),
                analysis_start_date=context.start_date,
                analysis_end_date=context.end_date,
                payment_probability=PAYMENT_SESSION_PROBABILITIES[cast(str, state.payer_profile)],
                payment_count_weights=PAYMENT_SESSION_COUNT_WEIGHTS,
                rng=context.rng,
            )
        if required_payment_at is not None:
            payment_times = [(required_payment_at, session.session_id)] + payment_times[1:]
        if payment_times:
            # 취소된 참조값과 다음 재접속의 참조값이 겹치지 않게 성공 수와 따로 선점한다.
            sequence_start = state.next_payment_sequence
            state.next_payment_sequence += len(payment_times)
            if required_payment_at is not None:
                required_payment_sequence = sequence_start
            session.prepared_payments = tuple(prepare_payment_records_with_connection(
                connection=context.connection,
                user_id=context.user_profile.user_id,
                payer_profile=cast(str, state.payer_profile),
                payment_times=payment_times,
                payment_sequence_start=sequence_start,
                rng=context.rng,
                **required_product_constraints,
            ))
            if required_payment_sequence is not None:
                state.required_refund_prepared_payment_sequence = required_payment_sequence

    runtime = state.economic_runtime
    incremental = runtime is not None and runtime.active_session is session
    if (incremental and not getattr(context,'mission_policy_enabled',False) and runtime.discovering_required_payment and not runtime.pending_completions
            and not _analysis_incident_a_session_enabled(context,session)
            and started_at.astimezone(GAME_TIMEZONE).date() == ended_at.astimezone(GAME_TIMEZONE).date()
            and _calculate_analysis_session_refund_completion_floor(session, ended_at) is None):
        runtime.active_session = None
        runtime.source_boundaries.clear()
        runtime.session_queue = ()
        runtime.discovering_required_payment = False
        incremental = False  # 후보가 생길 수 없는 일반 경로의 SQL/RNG 순서를 그대로 둔다.
    if (not incremental and context.required_refund_source is not None
            and state.required_payment_id is None and session.prepared_payments
            and _calculate_analysis_session_refund_completion_floor(session, ended_at) is not None):
        # 등록 후보가 없다는 이유로 완료 부재를 단정하지 않는다. 아직 선택되지 않은
        # 첫 결제/자연 결제 fallback은 이 단계의 Session 완료 범위 밖이다.
        logging.getLogger(__name__).warning(
            "Analysis session refund completion remains request-only: user_id=%s reason=%s",
            context.user_profile.user_id, "request_only_refund_discovery_unsealed",
        )
    prepare_stage = _prepare_incremental_stage_session_with_connection if incremental else prepare_stage_session_with_connection
    generated = prepare_stage(
        connection=context.connection,
        user_id=context.user_profile.user_id,
        session_id=session.session_id,
        player_type=context.user_profile.player_type,
        session_started_at=started_at,
        session_ended_at=ended_at,
        stage_configs_by_id=context.stage_configs_by_id,
        required_exp_by_level=context.required_exp_by_level,
        characters_by_id=context.characters_by_id,
        interrupted_attempt_number=None,
        rng=context.rng,
        platform=cast(str, session.record["platform"]),
        game_version_id=cast(int, session.record["game_version_id"]),
        incident_rule=context.incident_rule,
        allow_stage_deferral=True,
        **({"difficulty_incident_rule": context.difficulty_incident_rule}
           if context.difficulty_incident_rule is not None else {}),
        **({"prepared_payments": session.prepared_payments} if session.prepared_payments else {}),
    )
    if incremental and isinstance(generated, tuple):
        prepared, stage_context, stage_cursor = generated
        session.stage_records = _execute_incremental_analysis_stage(
            context, state, session, prepared, stage_context, stage_cursor,
        )
    else:
        prepared = generated
        if (incremental and state.period_barrier is not None
                and state.period_barrier.phase != "passed"
                and started_at < _analysis_period_bounds(context)[1] <= ended_at
                and any(attempt["ended_at"] >= _analysis_period_bounds(context)[1]
                        for attempt in prepared.result.stage_attempt_records)):
            raise RuntimeError("e1_crossing_battle_requires_incremental_context")
        if incremental:
            _block_analysis_session_completion(runtime, "request_only_stage_deferred")
            runtime.active_session = None
            runtime.input_closed = True
            runtime.source_boundaries.clear()
            runtime.position.known_before = None
        session.stage_records = save_stage_session_records_with_connection(
            connection=context.connection,
            user_id=context.user_profile.user_id,
            session_id=session.session_id,
            prepared=prepared,
            game_version_id=cast(int, session.record["game_version_id"]),
            incident_rule=context.incident_rule,
        )
        for index in range(len(prepared.result.stage_attempt_records)):
            _observe_analysis_incident_c(context, state, session, session.stage_records, index)
    result, crash_event_id = prepared.result, session.stage_records.crash_event_id
    if (result.crash_attempt_index is None) != (crash_event_id is None):
        raise RuntimeError("crash event and stage crash index must be present together")
    if crash_event_id is not None:
        crash_index = cast(int, result.crash_attempt_index)
        if crash_index != len(result.stage_attempt_records) - 1:
            raise RuntimeError("crash must be the final stage attempt in a session")
        crash_record = result.stage_attempt_records[crash_index]
        if crash_record["result"] != "interrupted":
            raise RuntimeError("crash attempt must be interrupted")
        if not started_at < crash_record["ended_at"] <= ended_at:
            raise RuntimeError("crash falls outside planned session time")
        session.record["ended_at"] = crash_record["ended_at"]
        session.record["end_reason"] = "crash"
        if (
            required_payment_sequence is not None
            and required_payment_at is not None
            and required_payment_at >= crash_record["ended_at"]
        ):
            # 원장에는 원본 계획을 전달한다. 이 표식 해제는 취소이며 성공 판정이 아니다.
            state.required_refund_prepared_payment_sequence = None

    _validate_analysis_stage_times(session, result)
    state.actual_session_timings.append(_analysis_session_timing(session))
    state.last_session_ended_at = cast(datetime, session.record["ended_at"])
    return result, crash_event_id


def _confirm_required_refund_payment(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    payments: Sequence[SavedTimelinePayment],
    *,
    session_complete: bool = True,
) -> Optional[SavedTimelinePayment]:
    """실제 저장 결과를 원본 계획과 대조하고 최초 적격 결제를 반환한다.

    B2에 따라 실제 저장 순서의 최초 적격 결제를 확정한다. 상품은
    호출 안에서 ID별로 한 번만 조회하며 RNG, INSERT, transaction 관리는 없다.
    기본 완료 모드는 이미 확인한 결제를 건너뛰고 이번 Session의 미충족 후보를
    해제한다. 부분 모드는 누적 저장 결과를 받으며 미래 미저장 후보를 기다리지 않는다.
    미충족 순번은 완료 전 해제하지 않는다. 이미 확정했어도 부분 목록의 계획·ID·
    중복 검증은 수행하되 다시 선정하거나 상품을 조회하지 않는다.
    대상이 아니거나 이미 확인했거나 아직 확정할 수 없으면 None을 반환한다.
    """
    if session_complete and (state.required_payment_id is not None or context.required_refund_source is None):
        return None

    session_id = session.session_id
    prepared_by_sequence = {
        payment.payment_sequence: payment for payment in session.prepared_payments
    }
    if len(prepared_by_sequence) != len(session.prepared_payments):
        raise RuntimeError("required refund payment plans have duplicate sequences")
    saved_by_sequence = {}
    saved_payment_ids = set()
    for saved in payments:
        prepared = saved.prepared
        if (
            prepared.user_id != context.user_profile.user_id
            or prepared.session_id != session_id
            or prepared_by_sequence.get(prepared.payment_sequence) != prepared
        ):
            raise RuntimeError("saved refund payment does not match the session payment plan")
        if (
            prepared.payment_sequence in saved_by_sequence
            or saved.payment_id in saved_payment_ids
            or isinstance(saved.payment_id, bool)
            or not isinstance(saved.payment_id, int)
            or saved.payment_id <= 0
        ):
            raise RuntimeError("saved refund payments require unique sequences and positive IDs")
        saved_by_sequence[prepared.payment_sequence] = saved
        saved_payment_ids.add(saved.payment_id)

    if state.required_payment_id is not None or context.required_refund_source is None:
        return None

    pending_sequence = state.required_refund_prepared_payment_sequence
    # B2: 목록은 실제 원장 저장 순서다. 미래 미저장 후보는 선정에 관여하지 않는다.
    candidates = payments
    products_by_id: dict[int, dict[str, object]] = {}
    for saved in candidates:
        prepared = saved.prepared
        if not _event_is_in_analysis_period(context, prepared.paid_at) or (
            context.required_refund_available_from is not None
            and prepared.paid_at < context.required_refund_available_from
        ):
            continue
        if prepared.product_id not in products_by_id:
            products_by_id[prepared.product_id] = fetch_payment_product_for_save(
                connection=context.connection, product_id=prepared.product_id,
            )
        product = products_by_id[prepared.product_id]
        # 원장은 succeeded 결제와 지급 INSERT가 모두 성공한 뒤에만 이 결과를 반환한다.
        if is_eligible_refund_payment(
            payment_status="succeeded",
            product_type=cast(str, product["product_type"]),
            product_code=cast(str, product["product_code"]),
            payer_profile=cast(str, state.payer_profile),
            refund_source=context.required_refund_source,
        ):
            state.required_payment_id = saved.payment_id
            state.required_refund_prepared_payment_sequence = prepared.payment_sequence
            return saved
    if session_complete and state.required_payment_id is None and pending_sequence in prepared_by_sequence:
        # 이 Session에서 처리한 후보가 취소되거나 부적격이면 다음 Session에서 재시도한다.
        state.required_refund_prepared_payment_sequence = None
    return None


def _index_analysis_refund_plans(state: _AnalysisPeriodState) -> None:
    """새로 등록된 꼬리만 인덱싱한다. 순번은 식별자이며 동시각 실행 순위를 정하지 않는다."""
    if len(state.refund_plans) < state.indexed_refund_plan_count:
        # 기존 내부 caller가 잠정 계획 목록을 되돌린 경우의 호환 경로. owner는
        # rollback 후 State를 폐기하며 정상 생성에서는 이 재구축을 사용하지 않는다.
        state.refund_plans_by_payment.clear()
        state.refund_plans_by_sequence.clear()
        state.refund_plan_origins.clear()
        state.unsaved_refund_reservations.clear()
        state.refund_request_heap.clear()
        state.refund_completion_heap.clear()
        state.indexed_refund_plan_count = 0
    for plan in state.refund_plans[state.indexed_refund_plan_count:]:
        sequence = plan.plan_sequence
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0 or sequence in state.refund_plans_by_sequence:
            raise ValueError("refund plans require unique positive logical sequences")
        if plan.payment_sequence is not None:
            origin = (plan.payment_sequence, plan.prepared_request.refund_source, plan.request_ordinal)
            if origin in state.refund_plan_origins:
                raise ValueError("duplicate logical refund request origin")
            state.refund_plan_origins[origin] = plan
        state.refund_plans_by_sequence[sequence] = plan
        payment_id = plan.prepared_request.payment_id
        state.refund_plans_by_payment.setdefault(payment_id, []).append(plan)
        if plan.refund_id is None:
            heapq.heappush(state.refund_request_heap, (plan.prepared_request.requested_at.astimezone(timezone.utc), sequence))
            if plan.prepared_request.review_status != "rejected":
                state.unsaved_refund_reservations.setdefault(payment_id, {})[sequence] = plan.prepared_request.amount_krw
        if plan.prepared_request.completion_candidate_at is not None:
            heapq.heappush(state.refund_completion_heap, (plan.prepared_request.completion_candidate_at.astimezone(timezone.utc), sequence))
        state.indexed_refund_plan_count += 1


def _analysis_refund_candidates(state: _AnalysisPeriodState, before: datetime) -> list[PlannedAnalysisRefund]:
    """시간 heap의 해당 prefix만 방문한다. 이미 전달/차단된 과거 후보는 재탐색하지 않는다."""
    _index_analysis_refund_plans(state)
    runtime = state.economic_runtime
    def active(sequence):
        plan = state.refund_plans_by_sequence[sequence]
        return not plan.completion_attempted and (runtime is None or (
            sequence not in runtime.position.dispatched_completion_sequences
            and sequence not in runtime.blocked_completion_sequences))
    queue = state.refund_completion_heap
    while queue and not active(queue[0][1]): heapq.heappop(queue)
    indices, found = ([0] if queue else []), []
    while indices:
        index = indices.pop()
        if index >= len(queue): continue
        at, sequence = queue[index]
        if at > before: continue
        if active(sequence): found.append(state.refund_plans_by_sequence[sequence])
        indices.extend((index*2+1, index*2+2))
    return sorted(found, key=lambda plan: (cast(datetime, plan.prepared_request.completion_candidate_at).astimezone(timezone.utc), plan.plan_sequence))


def _analysis_refund_planning_context(context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
                                      payment: SavedTimelinePayment) -> RefundPaymentContext:
    """실제 DB 예약 + 동일 결제의 미저장 비거절 예약을 합친다. 회수량은 계산하지 않는다."""
    _index_analysis_refund_plans(state)
    actual = fetch_refund_payment_context(connection=context.connection,
        user_id=context.user_profile.user_id, payment_id=payment.payment_id)
    p = payment.prepared
    if (actual.user_id, actual.payment_id, actual.product_id, actual.amount_krw, actual.paid_at) != (
            p.user_id, payment.payment_id, p.product_id, p.amount_krw, p.paid_at):
        raise RuntimeError("refund context does not match the saved payment")
    reservations = {plan.plan_sequence: plan.prepared_request.amount_krw
        for plan in state.refund_plans_by_payment.get(payment.payment_id, ())
        if plan.refund_id is None and plan.prepared_request.review_status != "rejected"}
    state.unsaved_refund_reservations[payment.payment_id] = reservations
    reserved = actual.reserved_refund_amount_krw + sum(reservations.values())
    if reserved > actual.amount_krw:
        raise ValueError("planned refund reservations exceed payment amount")
    return replace(actual, paid_at=actual.paid_at.astimezone(GAME_TIMEZONE), reserved_refund_amount_krw=reserved)


def _plan_additional_analysis_refund(context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
                                     payment: SavedTimelinePayment) -> Optional[PlannedAnalysisRefund]:
    """C1: 실제 결제마다 전용 RNG로 한 번 판정한다. rejected 해제 후에도 다시 뽑지 않는다."""
    sequence = payment.prepared.payment_sequence
    old = state.saved_refund_payments.get(sequence)
    if old is not None and (old.payment_id != payment.payment_id or old.prepared != payment.prepared):
        raise ValueError("observed payment sequence changed its saved payment")
    if payment.payment_id in state.payment_sequence_by_id and state.payment_sequence_by_id[payment.payment_id] != sequence:
        raise ValueError("saved payment ID is already linked to another sequence")
    state.saved_refund_payments[sequence] = payment
    state.payment_sequence_by_id[payment.payment_id] = sequence
    if sequence in state.additional_refund_decisions:
        return None
    if state.payer_profile == "non_payer" or not _event_is_in_analysis_period(context, payment.prepared.paid_at):
        state.additional_refund_decisions[sequence] = False
        return None
    seed = (f"gameops:additional-analysis-refund:v1:{context.user_profile.random_seed}:"
            f"{context.start_date.isoformat()}:{context.end_date.isoformat()}:additional:{sequence}:1")
    rng = _AdditionalRefundRandom(int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest(), "big"))
    decision = should_generate_additional_refund(cast(str, state.payer_profile), rng)
    state.additional_refund_decisions[sequence] = decision
    if not decision:
        return None
    actual = _analysis_refund_planning_context(context, state, payment)
    if actual.reserved_refund_amount_krw == actual.amount_krw:
        return None
    limit = datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    prepared = prepare_refund_request(context=actual, refund_source="additional", request_limit=limit,
                                      completion_limit=limit, rng=rng)
    plan = PlannedAnalysisRefund(prepared, state.next_refund_plan_sequence, payment_sequence=sequence)
    state.refund_plans.append(plan)
    state.next_refund_plan_sequence += 1
    _index_analysis_refund_plans(state)
    return plan


def _observe_saved_analysis_payment(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    payment: SavedTimelinePayment,
    saved_payments: Sequence[SavedTimelinePayment],
) -> Optional[PlannedAnalysisRefund]:
    """누적 성공 목록의 마지막 결제를 관찰하고 확정된 대상만 메모리에 계획한다.

    새 payment는 목록의 마지막 객체 자체여야 한다. 부분 확인 뒤 B2 필수 계획을
    먼저 예약하고 C1 추가 판정을 한 번 수행한다. 반환은 필수 계획 우선이며 두
    계획 모두 State에 등록된다. 직접 집계·후보 해제·요청/완료 실행은 하지 않는다.
    시각·RNG seed·transaction 경계를 바꾸거나 예외·부분 상태를 복구하지 않는다.
    """
    if (
        not isinstance(payment, SavedTimelinePayment)
        or not saved_payments
        or saved_payments[-1] is not payment
    ):
        raise ValueError("observed payment must be the last saved payment object")
    confirmed_payment = _confirm_required_refund_payment(
        context, state, session, saved_payments, session_complete=False,
    )
    required = None if confirmed_payment is None else _plan_required_analysis_refund(context, state, confirmed_payment)
    additional = _plan_additional_analysis_refund(context, state, payment)
    return required if required is not None else additional


def _plan_required_analysis_refund(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    payment: SavedTimelinePayment,
) -> PlannedAnalysisRefund:
    """확인된 실제 필수 결제에서 환불 요청 한 건을 메모리에 계획한다.

    같은 필수 결제의 기존 계획은 조회/추첨 없이 반환한다. 실제 결제와 지급은
    owner의 Connection에서 읽고 KST 시각으로 기존 Generator에 전달한다.
    마지막 분석 날짜 끝을 요청/완료 상한으로 사용하며 지연을 줄이거나 재추첨하지 않는다.

    SHA-256으로 사용자 seed, 분석 날짜, 경로, 결제 예약 순번을 구분한 전용 RNG를
    만든다. DB 생성 ID나 Python hash(), 기존 context.rng 및 전역 RNG에 의존하지 않는다.
    계획 성공 후에만 목록/다음 순번을 갱신하고 refund_id/required_refund_id는 쓰지 않는다.
    SQL은 기존 Repository의 SELECT뿐이며 예외는 사용자 transaction으로 전파한다.
    """
    source = context.required_refund_source
    if source is None or source not in REQUIRED_REFUND_PAYMENT_RULES:
        raise ValueError(f"Unsupported required_refund_source: {source}")
    if (
        state.required_payment_id != payment.payment_id
        or payment.prepared.user_id != context.user_profile.user_id
        or state.required_refund_prepared_payment_sequence != payment.prepared.payment_sequence
    ):
        raise RuntimeError("required refund planning requires the confirmed payment")

    for plan in state.refund_plans_by_payment.get(payment.payment_id, ()):
        if plan.is_required:
            return plan
    _index_analysis_refund_plans(state)
    for plan in state.refund_plans_by_payment.get(payment.payment_id, ()):
        if plan.is_required and plan.prepared_request.payment_id == payment.payment_id:
            return plan

    refund_context = _analysis_refund_planning_context(context, state, payment)
    prepared_payment = payment.prepared
    if (
        refund_context.user_id != prepared_payment.user_id
        or refund_context.payment_id != payment.payment_id
        or refund_context.product_id != prepared_payment.product_id
        or refund_context.amount_krw != prepared_payment.amount_krw
        or refund_context.paid_at != prepared_payment.paid_at
    ):
        raise RuntimeError("refund context does not match the saved payment")
    refund_context = replace(
        refund_context, paid_at=refund_context.paid_at.astimezone(GAME_TIMEZONE),
    )
    period_limit = datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    seed_material = (
        f"gameops:required-analysis-refund:v1:{context.user_profile.random_seed}:"
        f"{context.start_date.isoformat()}:{context.end_date.isoformat()}:"
        f"{source}:{prepared_payment.payment_sequence}"
    ).encode("utf-8")
    refund_rng = random.Random(int.from_bytes(hashlib.sha256(seed_material).digest(), "big"))
    prepared_request = prepare_refund_request(
        context=refund_context,
        refund_source=source,
        request_limit=period_limit,
        completion_limit=period_limit,
        rng=refund_rng,
    )
    plan = PlannedAnalysisRefund(
        prepared_request=prepared_request,
        plan_sequence=state.next_refund_plan_sequence,
        is_required=True,
        payment_sequence=prepared_payment.payment_sequence,
    )
    state.refund_plans.append(plan)
    state.next_refund_plan_sequence += 1
    _index_analysis_refund_plans(state)
    return plan


def _save_analysis_refund_request_if_due(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    plan: PlannedAnalysisRefund,
    as_of: datetime,
) -> Optional[int]:
    """요청 시각에 도달한 등록 계획을 기존 Service로 한 번 저장한다.

    시각은 timezone-aware여야 하고 계획은 같은 사용자 상태의 원본 객체여야 한다.
    필수 계획은 확인된 결제/경로와 일치해야 하며 다른 필수 요청 ID를 덮어쓰지 않는다.
    유효한 계획의 요청 전에는 None, 요청 시각 이후에는 실제 신규/기존 ID를 반환한다.
    기저장 필수 계획의 상태 ID가 비어 있으면 같은 ID로 연결한다.

    같은 Connection을 사용하며 Service 성공 후에만 ID를 기록한다. 예외를 전파하고
    필수 요청 저장 직후 같은 요청 시각으로 CS를 한 번 저장한다. CS 실패도 전파한다.
    자체 transaction/commit/rollback, RNG, 완료/회수 또는 재시도는 수행하지 않는다.
    반환 ID는 owner commit 전 잠정 상태다. 이후 외부 rollback은 메모리를 복원하지
    않으므로 실패한 owner의 상태를 버려야 한다.
    """
    request = plan.prepared_request
    times = [("as_of", as_of), ("requested_at", request.requested_at)]
    if request.completion_candidate_at is not None:
        times.append(("completion_candidate_at", request.completion_candidate_at))
    for name, value in times:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")
    if request.user_id != context.user_profile.user_id:
        raise ValueError("refund plan does not belong to the analysis user")
    if not any(candidate is plan for candidate in state.refund_plans):
        raise ValueError("refund plan must be registered in the analysis state")
    for name, value in (("refund_id", plan.refund_id), ("required_refund_id", state.required_refund_id)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
            raise ValueError(f"{name} must be a positive integer or None")
    if plan.is_required:
        if (
            request.payment_id != state.required_payment_id
            or request.refund_source != context.required_refund_source
        ):
            raise RuntimeError("required refund plan does not match the confirmed payment and source")
        if state.required_refund_id is not None and state.required_refund_id != plan.refund_id:
            raise RuntimeError("required refund request ID conflicts with the plan")

    if as_of < request.requested_at:
        return None
    if plan.refund_id is not None:
        if plan.is_required:
            state.required_refund_id = plan.refund_id
            _save_required_analysis_refund_cs(context, state, plan)
        return plan.refund_id

    refund_id = save_prepared_refund_request_with_connection(
        connection=context.connection,
        prepared_request=request,
    )
    if isinstance(refund_id, bool) or not isinstance(refund_id, int) or refund_id <= 0:
        raise RuntimeError("saved refund request must return a positive integer ID")
    plan.refund_id = refund_id
    pending = state.unsaved_refund_reservations.get(request.payment_id)
    if pending is not None:
        pending.pop(plan.plan_sequence, None)
    if plan.is_required:
        state.required_refund_id = refund_id
        _save_required_analysis_refund_cs(context, state, plan)
    return refund_id


def _save_required_analysis_refund_cs(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    plan: PlannedAnalysisRefund,
) -> None:
    """저장 성공한 필수 요청의 CS만 연결한다. 재호출은 SQL/RNG 없이 반환한다.

    ID는 사용자 transaction commit 전 잠정 상태이며 오류/rollback 후 State를
    폐기한다. 기존 요청 ID를 받은 경로도 실제 DB를 재검증한 뒤 CS를 연결한다.
    """
    if state.required_refund_cs_ticket_id is None:
        cs_ticket_id = generate_and_save_required_refund_cs_ticket_with_connection(
            connection=context.connection, prepared_request=plan.prepared_request,
            refund_id=plan.refund_id,
        )
        if isinstance(cs_ticket_id, bool) or not isinstance(cs_ticket_id, int) or cs_ticket_id <= 0:
            raise RuntimeError("saved required refund CS must return a positive integer ID")
        state.required_refund_cs_ticket_id = cs_ticket_id


def _calculate_analysis_refund_completion_lower_bound(
    paid_at: datetime,
    completion_limit: datetime,
) -> Optional[datetime]:
    """기존 Analysis owner의 KST 계약으로 결제 한 건의 이론적 완료 하한을 구한다.

    두 aware 입력을 GAME_TIMEZONE으로 정규화하고, 요청 시각 >= 결제 시각이라는
    계약에 따라 Generator와 같은 설정의 최소 지연을 결제 시각에 더한다. 절대
    시각 기준으로 상한 이하이면 KST 하한, 넘으면 None이다. 실제 요청/완료의
    발생을 보장하지 않으며 None도 요청 자체의 불가능을 뜻하지 않는다.

    _plan_required_analysis_refund()처럼 KST에서 계산한다. Generator에 DST
    timezone을 직접 넘겼을 때의 벽시계 덧셈은 재현하거나 수정하지 않는다.
    KST 변환/덧셈의 datetime 범위 초과는 그대로 전파한다. 입력·known_before를
    변경하거나 RNG, Generator 추첨, DB, 환불 실행을 사용하지 않는다.
    """
    for name, value in (("paid_at", paid_at), ("completion_limit", completion_limit)):
        if not isinstance(value, datetime):
            raise TypeError(f"{name} must be a datetime")
        if value.utcoffset() is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")

    normalized_paid_at = paid_at.astimezone(GAME_TIMEZONE)
    normalized_limit = completion_limit.astimezone(GAME_TIMEZONE)
    lower_bound = normalized_paid_at + timedelta(hours=REFUND_COMPLETION_DELAY_HOURS_RANGE[0])
    if (
        lower_bound.replace(tzinfo=None) - normalized_limit.replace(tzinfo=None)
        <= lower_bound.utcoffset() - normalized_limit.utcoffset()
    ):
        return lower_bound
    return None


def _calculate_analysis_session_refund_completion_floor(
    session: _PlannedAnalysisSession,
    completion_limit: datetime,
) -> Optional[datetime]:
    """완성된 원본 결제 계획 전체에서 가능한 완료 하한의 절대 시각 최솟값을 구한다.

    caller는 Session의 Payment 준비 분기를 마쳤고 원장 후 계획 정리 전임을 보장한다.
    모델에는 완성 표식이 없어 빈 tuple만으로 미준비·결제 없음·정리 완료를 구별할 수
    없다. 각 원본 paid_at을 기존 단건 함수에 넘기며 자격·필수 순번·Crash 취소·성공
    저장 여부로 제외하지 않는다. KST 정규화·최소 지연·상한·예외는 단건 계약을 따른다.

    빈 계획 또는 모든 단건 결과가 None이면 None이다. 실제 환불 발생을 보장하거나
    기등록 후보를 대체하지 않는다. 미래 Session·환불 요청·다른 경제 발생원은 다루지
    않으므로 전역 known_before로 사용할 수 없다. 입력·State 변경, 정렬·복사,
    RNG·SQL·계획 생성·환불 실행은 하지 않는다.
    """
    floor: Optional[datetime] = None
    for payment in session.prepared_payments:
        lower_bound = _calculate_analysis_refund_completion_lower_bound(
            payment.paid_at, completion_limit,
        )
        if lower_bound is not None and (
            floor is None
            or lower_bound.replace(tzinfo=None) - floor.replace(tzinfo=None)
            < lower_bound.utcoffset() - floor.utcoffset()
        ):
            floor = lower_bound
    return floor


def _validate_analysis_refund_completion_position(
    completion_candidate_at: datetime,
    last_processed_at: Optional[datetime],
) -> None:
    """aware 완료 후보가 이미 처리한 경제 시각보다 과거인지 검사한다.

    후보를 먼저 검증하며 이전 처리 시각이 None이면 비교를 생략한다.
    잘못된 타입은 TypeError, naive 시각과 시간 역행은 ValueError다.
    동일 절대 시각은 통과하지만 이벤트 우선순위나 실제 실행 허가를 뜻하지 않는다.
    입력 보정, DB/RNG 접근, 완료 실행이나 다른 시간순 정합성 판단은 하지 않는다.
    """
    if not isinstance(completion_candidate_at, datetime):
        raise TypeError("completion_candidate_at must be a datetime")
    candidate_offset = completion_candidate_at.utcoffset()
    if candidate_offset is None:
        raise ValueError("completion_candidate_at must be a timezone-aware datetime")
    if last_processed_at is None:
        return
    if not isinstance(last_processed_at, datetime):
        raise TypeError("last_processed_at must be a datetime or None")
    processed_offset = last_processed_at.utcoffset()
    if processed_offset is None:
        raise ValueError("last_processed_at must be a timezone-aware datetime")

    # UTC datetime을 만들지 않고 절대 시각을 비교해 fold와 날짜 범위 경계를 보존한다.
    if (
        completion_candidate_at.replace(tzinfo=None) - last_processed_at.replace(tzinfo=None)
        < candidate_offset - processed_offset
    ):
        raise ValueError("completion_candidate_at must not precede last_processed_at")


def _select_next_analysis_economic_event(
    position: _AnalysisEconomicExecutionPosition,
    timeline_key: Optional[_AnalysisEconomicEventKey],
    completion_key: Optional[_AnalysisEconomicEventKey],
) -> Literal["timeline", "refund_completion", "wait", "empty"]:
    """현재 후보의 절대 시각과 확정 경계만 검사하며 실행·상태 변경은 하지 않는다.

    aware/역행/배타적 known_before를 검증한다. D2 동시각에는 원본 Timeline
    priority/source order 뒤 환불 plan_sequence 순서만 허용한다. 다른 Session,
    미정의 종류/Recovery/Daily 행동의 순위를 만들지 않는다. 실제 묶음의 입력
    봉인과 INSERT ID 소유권 검증은 Runtime의 책임이며 이 반환만으로 저장하지 않는다.
    empty는 현재 후보 부재일 뿐이며 반환값은 DB 실행 허가나 완료 자격 검증이 아니다.
    """
    if timeline_key is None and completion_key is None:
        return "empty"

    last_processed_at = (
        position.last_processed_key.occurred_at
        if position.last_processed_key is not None else None
    )
    if position.last_processed_key is not None and last_processed_at is None:
        raise TypeError("last_processed_key.occurred_at must be a datetime")
    for key in (timeline_key, completion_key):
        if key is not None:
            _validate_analysis_refund_completion_position(key.occurred_at, last_processed_at)

    known_before = position.known_before
    if known_before is not None:
        if not isinstance(known_before, datetime):
            raise TypeError("known_before must be a datetime or None")
        if known_before.utcoffset() is None:
            raise ValueError("known_before must be a timezone-aware datetime")

    selection: Literal["timeline", "refund_completion"]
    if timeline_key is not None and completion_key is not None:
        timeline_at, completion_at = timeline_key.occurred_at, completion_key.occurred_at
        # 같은 tzinfo의 fold도 구별하며 UTC 변환의 날짜 범위 초과·float 반올림을 피한다.
        difference = (
            timeline_at.replace(tzinfo=None) - completion_at.replace(tzinfo=None)
            - (timeline_at.utcoffset() - completion_at.utcoffset())
        )
        if difference == timedelta(0):
            if timeline_key.event_kind not in TIMELINE_PRIORITIES or completion_key.event_kind != "refund_completion":
                return "wait"
            # D2: the caller must prove a closed batch before any actual write.
            selected_key, selection = timeline_key, "timeline"
        elif difference < timedelta(0):
            selected_key, selection = timeline_key, "timeline"
        else:
            selected_key, selection = completion_key, "refund_completion"
    elif timeline_key is not None:
        selected_key, selection = timeline_key, "timeline"
    else:
        selected_key = cast(_AnalysisEconomicEventKey, completion_key)
        selection = "refund_completion"

    selected_at = selected_key.occurred_at
    if last_processed_at is not None and (
        selected_at.replace(tzinfo=None) - last_processed_at.replace(tzinfo=None)
        == selected_at.utcoffset() - last_processed_at.utcoffset()
    ):
        last = cast(_AnalysisEconomicEventKey, position.last_processed_key)
        if selected_key.session_scope is not last.session_scope:
            return "wait"
        if last.event_kind in TIMELINE_PRIORITIES:
            if selected_key.event_kind in TIMELINE_PRIORITIES:
                if ((TIMELINE_PRIORITIES[selected_key.event_kind], selected_key.source_order)
                        <= (TIMELINE_PRIORITIES[last.event_kind], last.source_order)):
                    return "wait"
            elif selected_key.event_kind != "refund_completion":
                return "wait"
        elif not (last.event_kind == selected_key.event_kind == "refund_completion"
                  and selected_key.source_order > last.source_order):
            return "wait"
    if known_before is None:
        return "wait"
    if (
        selected_at.replace(tzinfo=None) - known_before.replace(tzinfo=None)
        >= selected_at.utcoffset() - known_before.utcoffset()
    ):
        return "wait"
    return selection


def _complete_analysis_refund_if_due(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    plan: PlannedAnalysisRefund,
    as_of: datetime,
) -> AnalysisRefundCompletionOutcome:
    """등록된 완료 후보를 기존 Service로 한 번만 시도한다. 스케줄러는 호출하지 않는다.

    후보 없음/미도래/미승인/기시도는 SKIPPED이며 기존 메모리를 유지한다.
    실제 요청은 결제 → 요청 → resource_type 순으로 잠그고 최신 누적 회수량을
    기존 Generator로 계산한다. 필요한 잔액 중 하나라도 부족하면 Service 없이
    INSUFFICIENT_RESOURCES를 기록한다. 성공한 경우만 COMPLETED로 표시한다.

    같은 외부 READ COMMITTED transaction에서 잠금을 보유한 채 기존 완료 Service의
    SAVEPOINT를 재사용한다. DB/검증 오류는 메모리 결과를 바꾸지 않고 전파한다.
    별도 transaction, commit/rollback, RNG, 재시도 시각은 만들지 않는다.
    caller는 후보 시각 전후의 경제 원장을 올바른 순서로 실행해야 한다. 이 함수는
    과거 잔액을 복원하지 않는다. 외부 rollback 시 owner의 잠정 메모리는 버려야 한다.
    """
    request = plan.prepared_request
    if not any(candidate is plan for candidate in state.refund_plans):
        raise ValueError("refund plan must be registered in the analysis state")
    for name, value in (
        ("user_id", request.user_id), ("payment_id", request.payment_id),
        ("plan_sequence", plan.plan_sequence), ("amount_krw", request.amount_krw),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    if request.user_id != context.user_profile.user_id:
        raise ValueError("refund plan does not belong to the analysis user")
    if sum(candidate.plan_sequence == plan.plan_sequence for candidate in state.refund_plans) != 1:
        raise ValueError("refund plan_sequence must be unique in the analysis state")
    if plan.refund_id is not None and (
        isinstance(plan.refund_id, bool) or not isinstance(plan.refund_id, int) or plan.refund_id <= 0
    ):
        raise ValueError("refund_id must be a positive integer or None")
    if plan.refund_id is not None and sum(
        candidate.refund_id == plan.refund_id for candidate in state.refund_plans
    ) != 1:
        raise ValueError("saved refund_id must be unique in the analysis state")
    if plan.is_required and (
        request.payment_id != state.required_payment_id
        or request.refund_source != context.required_refund_source
        or state.required_refund_id != plan.refund_id
    ):
        raise RuntimeError("required refund plan conflicts with the saved payment or request")
    if (
        not isinstance(plan.completion_attempted, bool)
        or (plan.completion_succeeded is not None and not isinstance(plan.completion_succeeded, bool))
        or plan.completion_attempted != (plan.completion_succeeded is not None)
    ):
        raise RuntimeError("inconsistent refund completion attempt state")

    candidate_at = request.completion_candidate_at
    times = [("as_of", as_of), ("requested_at", request.requested_at)]
    if candidate_at is not None:
        times.append(("completion_candidate_at", candidate_at))
    for name, value in times:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{name} must be a timezone-aware datetime")
    if request.review_status not in {"requested", "approved", "rejected"}:
        raise ValueError("invalid planned refund review status")
    if candidate_at is not None and candidate_at < request.requested_at:
        raise ValueError("refund completion candidate cannot precede request")
    if plan.completion_attempted and (
        candidate_at is None or plan.refund_id is None or request.review_status != "approved"
    ):
        raise RuntimeError("attempted refund completion requires a candidate and saved request")
    if candidate_at is None or as_of < candidate_at:
        return AnalysisRefundCompletionOutcome.SKIPPED
    if plan.refund_id is None:
        raise RuntimeError("due refund completion requires a saved refund_id")
    if plan.completion_attempted or request.review_status != "approved":
        return AnalysisRefundCompletionOutcome.SKIPPED

    saved_request = fetch_analysis_refund_request_for_update(
        connection=context.connection, user_id=request.user_id,
        payment_id=request.payment_id, refund_id=plan.refund_id,
    )
    if (
        saved_request["requested_at"] != request.requested_at
        or saved_request["amount_krw"] != request.amount_krw
        or saved_request["reason"] != request.reason
    ):
        raise ValueError("saved refund request does not match the analysis plan")
    if saved_request["status"] != "approved":
        return AnalysisRefundCompletionOutcome.SKIPPED

    payment_context = fetch_refund_payment_context(
        connection=context.connection, user_id=request.user_id, payment_id=request.payment_id,
    )
    if request.requested_at < payment_context.paid_at:
        raise ValueError("refund request cannot precede payment")
    revoked_resources = calculate_refund_revoke_resources(
        context=payment_context, refund_amount_krw=request.amount_krw,
    )
    balances = fetch_refund_resource_balances_for_update(
        connection=context.connection, user_id=request.user_id,
        resource_types=list(revoked_resources),
    )
    if any(balances[resource] < amount for resource, amount in revoked_resources.items()):
        plan.completion_attempted = True
        plan.completion_succeeded = False
        return AnalysisRefundCompletionOutcome.INSUFFICIENT_RESOURCES

    refund_id = complete_refund_with_connection(
        connection=context.connection, refund_id=plan.refund_id, completed_at=candidate_at,
    )
    if isinstance(refund_id, bool) or not isinstance(refund_id, int) or refund_id != plan.refund_id:
        raise RuntimeError("completed refund ID does not match the analysis plan")
    plan.completion_attempted = True
    plan.completion_succeeded = True
    return AnalysisRefundCompletionOutcome.COMPLETED


def _run_due_analysis_refund_requests(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    until: datetime,
) -> int:
    """기간 안의 미저장 요청을 (요청 시각, 계획 순번)으로 저장하고 건수를 반환한다.

    until은 aware 시각이며 분석 마지막 날 KST 끝까지만 처리한다. 기간 밖 계획은
    시각을 변경하지 않고 제외한다. 목록 순서를 바꾸거나 기존 요청을 재저장하지 않는다.
    실제 INSERT는 같은 Connection의 기존 저장 헬퍼가 담당하고 예외는 전파한다.
    SQL 실행 시점은 Session/날짜의 처리 지점이며 원본 requested_at은 유지한다.
    현재 잔액을 쓰지 않는 요청 저장 전용이다. 완료/회수의 시간순 경제 실행은 아니다.
    RNG, 내부 transaction, 재시도 및 경제 이벤트 간 동시각 우선순위는 추가하지 않는다.
    """
    if not isinstance(until, datetime) or until.tzinfo is None or until.utcoffset() is None:
        raise ValueError("until must be a timezone-aware datetime")
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    period_limit = datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    cutoff = min(until, period_limit)
    # 일반 request-only caller의 기존 계약은 유지한다. owner의 다중 계획에서는
    # 다음 미전달 완료 시각까지 요청만 저장하고, 완료 이후 다음 요청을 flush한다.
    if state.request_frontier_active and len(state.refund_plans) > 1:
        candidates = _analysis_refund_candidates(state, cutoff)
        if candidates:
            cutoff = min(cutoff, candidates[0].prepared_request.completion_candidate_at)
    for plan in state.refund_plans[state.indexed_refund_plan_count:]:
        if (not isinstance(plan.prepared_request.requested_at, datetime)
                or plan.prepared_request.requested_at.utcoffset() is None):
            raise ValueError("requested_at must be a timezone-aware datetime")
    _index_analysis_refund_plans(state)
    count = 0
    while state.refund_request_heap and state.refund_request_heap[0][0] <= cutoff:
        at, sequence = heapq.heappop(state.refund_request_heap)
        plan = state.refund_plans_by_sequence[sequence]
        if plan.refund_id is None and period_start <= at:
            _save_analysis_refund_request_if_due(context, state, plan, cutoff)
            count += 1
    return count


def _check_analysis_indexed_refund_source(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, plan: PlannedAnalysisRefund,
    *, require_saved: bool = True,
) -> Optional[str]:
    """C1 합성 데이터의 실제 결제·원본 요청 연결을 검증한다. DB/RNG/입력 변경은 없다."""
    if (plan.payment_sequence is None or state.refund_plans_by_sequence.get(plan.plan_sequence) is not plan
            or isinstance(plan.plan_sequence, bool) or not 0 < plan.plan_sequence < state.next_refund_plan_sequence
            or plan.request_ordinal != 1 or plan.prepared_request.user_id != context.user_profile.user_id):
        return "refund_plan_unconfirmed"
    payment = state.saved_refund_payments.get(plan.payment_sequence)
    request = plan.prepared_request
    if (payment is None or payment.payment_id != request.payment_id
            or state.refund_plan_origins.get((plan.payment_sequence, request.refund_source, 1)) is not plan):
        return "unresolved_refund_fallback"
    if plan.is_required:
        if (request.refund_source != context.required_refund_source or request.payment_id != state.required_payment_id
                or plan.payment_sequence != state.required_refund_prepared_payment_sequence):
            return "unresolved_refund_fallback"
    elif request.refund_source != "additional":
        return "refund_plan_unconfirmed"
    if require_saved and (isinstance(plan.refund_id, bool) or not isinstance(plan.refund_id, int)
            or plan.refund_id <= 0 or (plan.is_required and state.required_refund_id != plan.refund_id)):
        return "refund_request_unconfirmed"
    return None


def _check_analysis_cross_day_refund_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
    *,
    plan: Optional[PlannedAnalysisRefund] = None,
) -> Optional[str]:
    """전날 정상 종료 뒤 E < KST 자정 D < 후보 C < 다음 시작 S의 발생원만 검사한다.

    caller는 당일 일반 Session 생성·재접속 병합·정렬이 끝난 전체 큐를, 최초
    Session INSERT 전에 전달해야 한다. 큐 완성 표식은 현재 모델에 없으므로 이
    호출 전제 자체는 증명하지 못한다. 빈 prepared_payments는 미래 결제 부재의
    증거가 아니다. B2로 과거 결제 fallback은 닫혔어야 하며, 검증한 미래 큐의
    새 결제/추가 환불은 다음 Session 시작 이후에만 발생할 수 있어야 한다.

    차단 순서는 snapshot/실행 timing, Crash/재접속, 보관된 이전 Session 참조,
    당일 큐, 필수 계획/fallback/요청, 열린 시각 구간, Mission, Daily 행동이다.
    같은 범주의 첫 실패는 아래 안정적인 사유 코드를 반환한다. timing에는 ID가
    없으므로 기존 Daily 계획이 보관한 실제 Session 참조로 ID/정상 종료를 대조한다.
    참조가 사라진 경우 추정하거나 Session을 재구성하지 않고 차단한다.

    None은 이 제한 범위의 State·계획 검사 통과일 뿐이다. 실제 DB 승인/요청,
    이미 저장된 다섯 재화 원장의 최대 시각, 단일 owner transaction 유효성은
    후속 실행기가 확인해야 한다. known_before나 실행 허가를 반환하지 않는다.
    입력 변경, SQL/RNG, 계획 재생성, 완료 시도/소모는 하지 않는다.
    """
    snapshot = state.last_completed_session_economy
    if snapshot is None:
        return "missing_economy_snapshot"
    if (
        len(snapshot) != 2 or isinstance(snapshot[0], bool)
        or not isinstance(snapshot[0], int) or snapshot[0] <= 0
        or not state.actual_session_timings
    ):
        return "economy_snapshot_mismatch"
    session_id, completed_at = snapshot
    last_start, last_end, _ = state.actual_session_timings[-1]
    for at in (completed_at, state.last_session_ended_at, last_start, last_end):
        if not isinstance(at, datetime) or at.utcoffset() is None:
            return "economy_snapshot_mismatch"
    end = completed_at.astimezone(GAME_TIMEZONE)
    start = last_start.astimezone(GAME_TIMEZONE)
    if (
        last_end.astimezone(GAME_TIMEZONE) != end
        or state.last_session_ended_at.astimezone(GAME_TIMEZONE) != end
    ):
        return "economy_snapshot_mismatch"
    history_end: Optional[datetime] = None
    for actual_start, actual_end, _ in state.actual_session_timings:
        if any(not isinstance(at, datetime) or at.utcoffset() is None
               for at in (actual_start, actual_end)):
            return "economy_snapshot_mismatch"
        actual_start = actual_start.astimezone(GAME_TIMEZONE)
        actual_end = actual_end.astimezone(GAME_TIMEZONE)
        if actual_start >= actual_end or actual_end > end or (
            history_end is not None and actual_start < history_end
        ):
            return "economy_snapshot_mismatch"
        history_end = actual_end

    # stopped_dates는 owner 전체에서 유지되며 Crash 이후 제거되지 않는다.
    if state.stopped_dates or state.crash_cs_ticket_checked:
        return "crash_history_present"
    if any(state.pending_reconnections.values()) or any(
        session.reconnect_crash_event_id is not None for session in upcoming_sessions
    ):
        return "reconnection_possible"

    previous_refs = []
    for daily in state.event_plans.values():
        for session in (daily.mission_session, daily.growth_session, daily.gacha_session):
            if session is not None and not any(session is ref for ref in previous_refs):
                previous_refs.append(session)
    previous_matches = [session for session in previous_refs if session.session_id == session_id]
    if not previous_matches:
        if any(session.record.get("started_at") == last_start
               and session.record.get("ended_at") == last_end for session in previous_refs):
            return "economy_snapshot_mismatch"
        return "previous_session_unverifiable"
    if len(previous_matches) != 1:
        return "economy_snapshot_mismatch"
    previous = previous_matches[0]
    previous_start = previous.record.get("started_at")
    previous_end = previous.record.get("ended_at")
    if any(not isinstance(at, datetime) or at.utcoffset() is None
           for at in (previous_start, previous_end)):
        return "economy_snapshot_mismatch"
    if (
        previous_start.astimezone(GAME_TIMEZONE) != start
        or previous_end.astimezone(GAME_TIMEZONE) != end
        or previous.record.get("user_id") != context.user_profile.user_id
        or previous.stage_records is not None or previous.prepared_payments
    ):
        return "economy_snapshot_mismatch"
    if previous.reconnect_crash_event_id is not None:
        return "reconnection_possible"
    if previous.record.get("end_reason") != "logout":
        return "previous_session_unverifiable"
    if (
        not isinstance(processing_date, date) or isinstance(processing_date, datetime)
        or not context.start_date < processing_date <= context.end_date
    ):
        return "cross_day_time_window_invalid"
    midnight = datetime.combine(processing_date, time.min, tzinfo=GAME_TIMEZONE)
    previous_date = processing_date - timedelta(days=1)
    if start.date() != previous_date or end.date() != previous_date:
        return "cross_day_time_window_invalid"

    if not upcoming_sessions:
        return "upcoming_sessions_unavailable"
    if processing_date in state.recovered_dates:
        return "upcoming_session_frontier_invalid"
    next_start: Optional[datetime] = None
    queue_end = end
    for session in upcoming_sessions:
        began, ended = session.record.get("started_at"), session.record.get("ended_at")
        if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
            return "upcoming_session_frontier_invalid"
        began, ended = began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)
        if (
            session.record.get("user_id") != context.user_profile.user_id
            or session.record.get("end_reason") != "logout"
            or session.session_id is not None or session.stage_records is not None
            or session.prepared_payments or began.date() != processing_date
            or began >= ended or began < queue_end
        ):
            return "upcoming_session_frontier_invalid"
        if next_start is None:
            next_start = began
        queue_end = ended

    if plan is None:
        if len(state.refund_plans) != 1:
            return "refund_plan_unconfirmed"
        plan = state.refund_plans[0]
    indexed_additional = not plan.is_required and plan.payment_sequence is not None
    if indexed_additional:
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
    request = plan.prepared_request
    if not indexed_additional:
        if (
            not plan.is_required or context.required_refund_source not in REQUIRED_REFUND_PAYMENT_RULES
            or request.refund_source != context.required_refund_source
            or request.user_id != context.user_profile.user_id
            or isinstance(plan.plan_sequence, bool) or not isinstance(plan.plan_sequence, int)
            or not 0 < plan.plan_sequence < state.next_refund_plan_sequence
            or plan.completion_attempted or plan.completion_succeeded is not None
            or request.review_status != "approved"
        ):
            return "refund_plan_unconfirmed"
        for value in (state.required_payment_id, state.required_refund_prepared_payment_sequence,
                      state.required_refund_session_id):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "unresolved_refund_fallback"
        if (
            isinstance(request.payment_id, bool) or not isinstance(request.payment_id, int)
            or state.required_payment_id != request.payment_id
            or state.required_refund_prepared_payment_sequence >= state.next_payment_sequence
        ):
            return "unresolved_refund_fallback"
        for value in (plan.refund_id, state.required_refund_id):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "refund_request_unconfirmed"
        if state.required_refund_id != plan.refund_id:
            return "refund_request_unconfirmed"
    if indexed_additional and (plan.completion_attempted or plan.completion_succeeded is not None
                               or request.review_status != "approved"):
        return "refund_plan_unconfirmed"
    candidate, requested = request.completion_candidate_at, request.requested_at
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (candidate, requested)):
        return "refund_plan_unconfirmed"
    candidate, requested = candidate.astimezone(GAME_TIMEZONE), requested.astimezone(GAME_TIMEZONE)
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    if not end < midnight < candidate < next_start or not period_start <= requested <= candidate:
        return "cross_day_time_window_invalid"

    # 과거 미확정 계획은 보류한다. 미래의 빈 계획도 당일 완료 증거로 쓰지 않는다.
    if previous_date not in state.event_plans or processing_date not in state.event_plans:
        return "unresolved_mission_source"
    for event_date, daily in state.event_plans.items():
        if daily.mission_reward_ticket == 0:
            continue
        target, at = daily.mission_session, daily.mission_completed_at
        if (
            not isinstance(daily.mission_reward_ticket, int)
            or isinstance(daily.mission_reward_ticket, bool) or daily.mission_reward_ticket < 1
            or target is None or not isinstance(at, datetime) or at.utcoffset() is None
        ):
            if (
                event_date > processing_date and daily.mission_reward_ticket is None
                and target is None and at is None and not daily.mission_saved
            ):
                continue
            return "unresolved_mission_source"
        began, ended = target.record.get("started_at"), target.record.get("ended_at")
        if any(not isinstance(t, datetime) or t.utcoffset() is None for t in (began, ended)):
            return "unresolved_mission_source"
        at = at.astimezone(GAME_TIMEZONE)
        if not began.astimezone(GAME_TIMEZONE) <= at < ended.astimezone(GAME_TIMEZONE) or at.date() != event_date:
            return "unresolved_mission_source"
        if daily.mission_saved:
            if target.session_id is None or ended.astimezone(GAME_TIMEZONE) > end:
                return "unresolved_mission_source"
        elif not any(target is session for session in upcoming_sessions) or at < next_start:
            return "unresolved_mission_source"
    for event_date, daily in state.event_plans.items():
        for target, processed in ((daily.growth_session, daily.growth_processed),
                                  (daily.gacha_session, daily.gacha_processed)):
            if processed:
                if target is None:
                    return "unresolved_daily_action_source"
                began, ended = target.record.get("started_at"), target.record.get("ended_at")
                if (
                    any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended))
                    or target.session_id is None or event_date >= processing_date
                    or began.astimezone(GAME_TIMEZONE).date() != event_date
                    or ended.astimezone(GAME_TIMEZONE) > end
                ):
                    return "unresolved_daily_action_source"
            elif target is not None:
                if not any(target is session for session in upcoming_sessions) or (
                    target.record["started_at"].astimezone(GAME_TIMEZONE).date() != event_date
                ):
                    return "unresolved_daily_action_source"
            elif event_date <= processing_date:
                return "unresolved_daily_action_source"
    return None


def _check_analysis_period_tail_refund_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    *,
    plan: Optional[PlannedAnalysisRefund] = None,
) -> Optional[str]:
    """마지막 날 정상 Session 뒤 E < C <= Q < H의 발생원만 검사한다.

    caller는 owner의 날짜 루프·마지막 날 추가 Session 분기·최종 요청 저장·필수
    ID 검증이 모두 성공한 뒤, rollback되지 않은 동일 owner State를 전달해야 한다.
    processing_date는 그 루프의 실제 변수이며 Crash 없는 종료에서는 end_date의
    다음 날짜다. 날짜 값/계획 목록만으로 생성 종료나 미보관 지역 큐의 부재를
    증명할 수 없으므로 위 호출 위치는 별도의 전제다. 이번에는 연결하지 않는다.

    검사는 종료 날짜, snapshot/timing, Crash/재접속, 실제 마지막 Session 참조,
    추가 Session 기회, 필수 계획/fallback/요청, 시각, 날짜별 Mission/Daily 순이다.
    ID 없는 timing은 기존 Daily 계획의 Session 참조와 대조한다. 필수 결제의 원본
    Session/예약 순번 대조는 기존 confirm/plan 성공 계약을 전제로 하고, 남아 있는
    기회 Session 참조와 확정 ID·순번을 확인한다. 해제된 Payment DTO를 재구성하지 않는다.

    빈 날짜의 None/미처리는 생성 종료 전제와 실제 활동/대상 가능 구간의 부재를
    함께 확인해야만 허용한다. 양의 미저장 Mission이나 미처리 대상은 차단한다.
    None은 State·계획 검사 통과일 뿐 DB 원장/승인/실행 허가가 아니다. 실제 최신
    거래는 후속 ledger 검사 책임이다. 시각·참조·표식·known_before 변경, SQL,
    RNG, 생성/재계획/완료 실행은 하지 않는다.
    """
    if (
        not isinstance(processing_date, date) or isinstance(processing_date, datetime)
        or context.start_date > context.end_date
        or processing_date != context.end_date + timedelta(days=1)
    ):
        return "period_tail_not_finalized"
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    limit = datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    horizon = datetime.combine(processing_date, time.min, tzinfo=GAME_TIMEZONE)
    snapshot = state.last_completed_session_economy
    if snapshot is None:
        return "missing_economy_snapshot"
    if (
        not isinstance(snapshot, tuple) or len(snapshot) != 2
        or isinstance(snapshot[0], bool) or not isinstance(snapshot[0], int) or snapshot[0] <= 0
        or not state.actual_session_timings
    ):
        return "economy_snapshot_mismatch"
    session_id, completed_at = snapshot
    if any(not isinstance(at, datetime) or at.utcoffset() is None
           for at in (completed_at, state.last_session_ended_at)):
        return "economy_snapshot_mismatch"
    end = completed_at.astimezone(GAME_TIMEZONE)
    if state.last_session_ended_at.astimezone(GAME_TIMEZONE) != end:
        return "economy_snapshot_mismatch"
    timings: list[tuple[datetime, datetime]] = []
    for timing in state.actual_session_timings:
        if len(timing) != 3:
            return "economy_snapshot_mismatch"
        began, ended, minutes = timing
        if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
            return "economy_snapshot_mismatch"
        began, ended = began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)
        if (
            not period_start <= began < ended <= end
            or (timings and began < timings[-1][1])
            or isinstance(minutes, bool) or not isinstance(minutes, int)
            or minutes != int((ended - began).total_seconds() // 60)
        ):
            return "economy_snapshot_mismatch"
        timings.append((began, ended))
    if timings[-1][1] != end:
        return "economy_snapshot_mismatch"
    if state.stopped_dates or state.crash_cs_ticket_checked:
        return "crash_history_present"
    # owner 루프 종료 조건도 pending dict 자체의 부재를 요구한다.
    if state.pending_reconnections:
        return "reconnection_possible"

    refs: list[_PlannedAnalysisSession] = []
    for daily in state.event_plans.values():
        for session in (daily.mission_session, daily.growth_session, daily.gacha_session):
            if session is not None and not any(session is ref for ref in refs):
                refs.append(session)
    if any(session.reconnect_crash_event_id is not None for session in refs):
        return "reconnection_possible"
    last_refs = [session for session in refs if session.session_id == session_id]
    if not last_refs:
        if any(session.record.get("started_at") == state.actual_session_timings[-1][0]
               and session.record.get("ended_at") == state.actual_session_timings[-1][1] for session in refs):
            return "economy_snapshot_mismatch"
        return "last_session_unverifiable"
    if len(last_refs) != 1:
        return "economy_snapshot_mismatch"
    last = last_refs[0]
    start = last.record.get("started_at")
    last_end = last.record.get("ended_at")
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (start, last_end)):
        return "economy_snapshot_mismatch"
    start, last_end = start.astimezone(GAME_TIMEZONE), last_end.astimezone(GAME_TIMEZONE)
    if (
        (start, last_end) != timings[-1] or last.record.get("user_id") != context.user_profile.user_id
        or last.stage_records is not None or last.prepared_payments
    ):
        return "economy_snapshot_mismatch"
    if last.record.get("end_reason") != "logout":
        return "last_session_unverifiable"
    if start.date() != context.end_date or end.date() != context.end_date:
        return "last_session_not_in_final_day"

    closed: dict[_PlannedAnalysisSession, tuple[datetime, datetime]] = {}
    for session in refs:
        began, ended = session.record.get("started_at"), session.record.get("ended_at")
        if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
            continue
        began, ended = began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)
        if (
            isinstance(session.session_id, int) and not isinstance(session.session_id, bool)
            and session.session_id > 0 and session.record.get("user_id") == context.user_profile.user_id
            and session.record.get("end_reason") == "logout"
            and session.stage_records is None and not session.prepared_payments
            and (began, ended) in timings
        ):
            closed[session] = (began, ended)
    if plan is None or plan.is_required:
        available = context.required_refund_available_from
        opportunity_id = state.required_refund_session_id
        if (
            not isinstance(available, datetime) or available.utcoffset() is None
            or isinstance(opportunity_id, bool) or not isinstance(opportunity_id, int) or opportunity_id <= 0
        ):
            return "period_tail_not_finalized"
        available = available.astimezone(GAME_TIMEZONE)
        if not period_start <= available <= limit or not any(
            session.session_id == opportunity_id and max(began, available) <= ended <= limit
            for session, (began, ended) in closed.items()
        ):
            return "period_tail_not_finalized"
    
    if plan is None:
        if len(state.refund_plans) != 1:
            return "refund_plan_unconfirmed"
        plan = state.refund_plans[0]
    indexed_additional = not plan.is_required and plan.payment_sequence is not None
    if indexed_additional:
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
    request = plan.prepared_request
    if not indexed_additional:
        if (
            context.required_refund_source not in REQUIRED_REFUND_PAYMENT_RULES or not plan.is_required
            or request.refund_source != context.required_refund_source
            or request.user_id != context.user_profile.user_id
            or isinstance(plan.plan_sequence, bool) or not isinstance(plan.plan_sequence, int)
            or not 0 < plan.plan_sequence < state.next_refund_plan_sequence
            or request.review_status != "approved" or plan.completion_attempted
            or plan.completion_succeeded is not None
        ):
            return "refund_plan_unconfirmed"
        for value in (request.payment_id, state.required_payment_id, state.required_refund_prepared_payment_sequence):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "unresolved_refund_fallback"
        if (
            request.payment_id != state.required_payment_id
            or state.required_refund_prepared_payment_sequence >= state.next_payment_sequence
            or state.actual_payment_count < 1
        ):
            return "unresolved_refund_fallback"
        for value in (plan.refund_id, state.required_refund_id):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "refund_request_unconfirmed"
        if plan.refund_id != state.required_refund_id:
            return "refund_request_unconfirmed"
    if indexed_additional and (plan.completion_attempted or plan.completion_succeeded is not None
                               or request.review_status != "approved"):
        return "refund_plan_unconfirmed"
    candidate, requested = request.completion_candidate_at, request.requested_at
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (candidate, requested)):
        return "refund_plan_unconfirmed"
    candidate, requested = candidate.astimezone(GAME_TIMEZONE), requested.astimezone(GAME_TIMEZONE)
    if not end < candidate <= limit < horizon or not period_start <= requested <= candidate:
        return "period_tail_time_window_invalid"

    dates = [context.start_date + timedelta(days=i) for i in range((context.end_date - context.start_date).days + 1)]
    if set(state.event_plans) != set(dates):
        return "period_tail_not_finalized"
    for day in dates:
        daily = state.event_plans[day]
        day_start = datetime.combine(day, time.min, tzinfo=GAME_TIMEZONE)
        day_end = day_start + timedelta(days=1)
        mission_possible = any(min(ended, day_end) - max(began, day_start) >= timedelta(seconds=1)
                               for began, ended in timings)
        reward, target, at = daily.mission_reward_ticket, daily.mission_session, daily.mission_completed_at
        if daily.mission_saved:
            if (
                isinstance(reward, bool) or not isinstance(reward, int) or reward < 1
                or target not in closed or not isinstance(at, datetime) or at.utcoffset() is None
            ):
                return "unresolved_mission_source"
            began, ended = closed[target]
            at = at.astimezone(GAME_TIMEZONE)
            if not max(began, day_start) <= at < min(ended, day_end) or (
                min(ended, day_end) - max(began, day_start) < timedelta(seconds=1)
            ):
                return "unresolved_mission_source"
        elif reward is None or (isinstance(reward, int) and not isinstance(reward, bool) and reward == 0):
            if target is not None or at is not None or (reward is None and mission_possible):
                return "unresolved_mission_source"
        else:
            return "unresolved_mission_source"
    for day in dates:
        daily = state.event_plans[day]
        daily_possible = any(began.date() == day and ended <= limit for began, ended in timings)
        for target, processed in ((daily.growth_session, daily.growth_processed),
                                  (daily.gacha_session, daily.gacha_processed)):
            if processed:
                if target not in closed or closed[target][0].date() != day or closed[target][1] > limit:
                    return "unresolved_daily_action_source"
            elif target is not None or daily_possible:
                return "unresolved_daily_action_source"
    return None


def _check_analysis_no_login_day_refund_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    initial_session_queue: tuple[_PlannedAnalysisSession, ...],
    *,
    plan: Optional[PlannedAnalysisRefund] = None,
) -> Optional[str]:
    """닫힌 날짜 발생원을 확인한 뒤 원본 필수/추가 요청 한 건을 검사한다."""
    reason = _check_analysis_no_login_day_activity_sources(context, state, processing_date, initial_session_queue)
    if reason is not None:
        return reason
    end = cast(tuple[int, datetime], state.last_completed_session_economy)[1].astimezone(GAME_TIMEZONE)
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    if plan is None:
        if len(state.refund_plans) != 1:
            return "refund_plan_unconfirmed"
        plan = state.refund_plans[0]
    indexed_additional = not plan.is_required and plan.payment_sequence is not None
    if indexed_additional:
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
    request = plan.prepared_request
    if not indexed_additional:
        if (
            context.required_refund_source not in REQUIRED_REFUND_PAYMENT_RULES or not plan.is_required
            or request.refund_source != context.required_refund_source
            or request.user_id != context.user_profile.user_id
            or isinstance(plan.plan_sequence, bool) or not isinstance(plan.plan_sequence, int)
            or not 0 < plan.plan_sequence < state.next_refund_plan_sequence
            or request.review_status != "approved" or plan.completion_attempted
            or plan.completion_succeeded is not None
        ):
            return "refund_plan_unconfirmed"
        for value in (request.payment_id, state.required_payment_id, state.required_refund_session_id,
                      state.required_refund_prepared_payment_sequence):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "unresolved_refund_fallback"
        if (
            request.payment_id != state.required_payment_id
            or state.required_refund_prepared_payment_sequence >= state.next_payment_sequence
            or state.actual_payment_count < 1
        ):
            return "unresolved_refund_fallback"
        for value in (plan.refund_id, state.required_refund_id):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                return "refund_request_unconfirmed"
        if plan.refund_id != state.required_refund_id:
            return "refund_request_unconfirmed"
    if indexed_additional and (plan.completion_attempted or plan.completion_succeeded is not None
                               or request.review_status != "approved"):
        return "refund_plan_unconfirmed"
    candidate, requested = request.completion_candidate_at, request.requested_at
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (candidate, requested)):
        return "refund_plan_unconfirmed"
    candidate, requested = candidate.astimezone(GAME_TIMEZONE), requested.astimezone(GAME_TIMEZONE)
    midnight = datetime.combine(processing_date, time.min, tzinfo=GAME_TIMEZONE)
    horizon = midnight + timedelta(days=1)
    if not end < midnight < candidate < horizon or not period_start <= requested <= candidate:
        return "no_login_day_time_window_invalid"

    return None


def _check_analysis_no_login_day_activity_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    initial_session_queue: tuple[_PlannedAnalysisSession, ...],
) -> Optional[str]:
    """Owner 날짜 마감 위치에서만 쓰는 순수 발생원 검사. 환불 후보 도래와 독립적이다.

    첫 날은 실제 정상 Session/전체 과거 계획을 검증한다. 이후에는 동일 snapshot과
    활동 수에 결박된 직전 날짜 마감 증거 및 당일 빈 계획을 검증해 연속성을 확장한다.
    소비된 큐가 아닌 생성/병합 직후 원본 큐, runner 성공, 요청 마감은 호출 전제다.
    """
    if (
        not isinstance(processing_date, date) or isinstance(processing_date, datetime)
        or not context.start_date < processing_date < context.end_date
    ):
        return "no_login_day_time_window_invalid"
    if not isinstance(initial_session_queue, tuple):
        return "initial_session_queue_unconfirmed"
    if any(session.reconnect_crash_event_id is not None for session in initial_session_queue):
        return "reconnection_possible"
    if initial_session_queue or processing_date in state.recovered_dates:
        return "initial_session_queue_not_empty"

    snapshot = state.last_completed_session_economy
    if snapshot is None:
        return "missing_economy_snapshot"
    if (
        not isinstance(snapshot, tuple) or len(snapshot) != 2
        or isinstance(snapshot[0], bool) or not isinstance(snapshot[0], int) or snapshot[0] <= 0
        or not state.actual_session_timings
    ):
        return "economy_snapshot_mismatch"
    session_id, completed_at = snapshot
    if any(not isinstance(at, datetime) or at.utcoffset() is None
           for at in (completed_at, state.last_session_ended_at)):
        return "economy_snapshot_mismatch"
    end = completed_at.astimezone(GAME_TIMEZONE)
    if state.last_session_ended_at.astimezone(GAME_TIMEZONE) != end:
        return "economy_snapshot_mismatch"
    closure = state.no_login_day_closure
    if (closure is not None and closure.closed_through == processing_date - timedelta(days=1)
            and closure.session_economy == snapshot
            and closure.actual_session_count == len(state.actual_session_timings)):
        if state.pending_crash_effects is not None or state.stopped_dates or state.crash_cs_ticket_checked:
            return "crash_history_present"
        if any(state.pending_reconnections.values()):
            return "reconnection_possible"
        if state.actual_session_timings[-1][1] != completed_at:
            return "economy_snapshot_mismatch"
        daily = state.event_plans.get(processing_date)
        if (daily is None or daily.mission_saved or isinstance(daily.mission_reward_ticket, bool)
                or daily.mission_reward_ticket not in (None, 0)
                or daily.mission_session is not None or daily.mission_completed_at is not None):
            return "unresolved_mission_source"
        if (daily.growth_session is not None or daily.gacha_session is not None
                or daily.growth_processed or daily.gacha_processed):
            return "unresolved_daily_action_source"
        return None
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    timings: list[tuple[datetime, datetime]] = []
    for timing in state.actual_session_timings:
        if len(timing) != 3:
            return "economy_snapshot_mismatch"
        began, ended, minutes = timing
        if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
            return "economy_snapshot_mismatch"
        began, ended = began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)
        if (
            not period_start <= began < ended <= end
            or (timings and began < timings[-1][1])
            or isinstance(minutes, bool) or not isinstance(minutes, int)
            or minutes != int((ended - began).total_seconds() // 60)
        ):
            return "economy_snapshot_mismatch"
        timings.append((began, ended))
    if timings[-1][1] != end:
        return "economy_snapshot_mismatch"
    if state.stopped_dates or state.crash_cs_ticket_checked or state.pending_crash_effects is not None:
        return "crash_history_present"
    if any(state.pending_reconnections.values()):
        return "reconnection_possible"

    refs: list[_PlannedAnalysisSession] = []
    for daily in state.event_plans.values():
        for session in (daily.mission_session, daily.growth_session, daily.gacha_session):
            if session is not None and not any(session is ref for ref in refs):
                refs.append(session)
    if any(session.reconnect_crash_event_id is not None for session in refs):
        return "reconnection_possible"
    previous_refs = [session for session in refs if session.session_id == session_id]
    if not previous_refs:
        if any(session.record.get("started_at") == state.actual_session_timings[-1][0]
               and session.record.get("ended_at") == state.actual_session_timings[-1][1] for session in refs):
            return "economy_snapshot_mismatch"
        return "previous_session_unverifiable"
    if len(previous_refs) != 1:
        return "economy_snapshot_mismatch"
    previous = previous_refs[0]
    began, ended = previous.record.get("started_at"), previous.record.get("ended_at")
    if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
        return "economy_snapshot_mismatch"
    if (
        (began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)) != timings[-1]
        or previous.record.get("user_id") != context.user_profile.user_id
        or previous.stage_records is not None or previous.prepared_payments
    ):
        return "economy_snapshot_mismatch"
    if previous.record.get("end_reason") != "logout":
        return "previous_session_unverifiable"
    previous_date = processing_date - timedelta(days=1)
    if timings[-1][0].date() != previous_date or end.date() != previous_date:
        return "no_login_day_time_window_invalid"

    closed: dict[_PlannedAnalysisSession, tuple[datetime, datetime]] = {}
    for session in refs:
        began, ended = session.record.get("started_at"), session.record.get("ended_at")
        if any(not isinstance(at, datetime) or at.utcoffset() is None for at in (began, ended)):
            continue
        began, ended = began.astimezone(GAME_TIMEZONE), ended.astimezone(GAME_TIMEZONE)
        if (
            isinstance(session.session_id, int) and not isinstance(session.session_id, bool)
            and session.session_id > 0 and session.record.get("user_id") == context.user_profile.user_id
            and session.record.get("end_reason") == "logout"
            and session.stage_records is None and not session.prepared_payments
            and (began, ended) in timings
        ):
            closed[session] = (began, ended)
    dates = {context.start_date + timedelta(days=i)
             for i in range((processing_date - context.start_date).days + 1)}
    if not dates.issubset(state.event_plans):
        return "unresolved_mission_source"
    for day, daily in sorted(state.event_plans.items()):
        day_start = datetime.combine(day, time.min, tzinfo=GAME_TIMEZONE)
        day_end = day_start + timedelta(days=1)
        activity_possible = any(min(ended, day_end) - max(began, day_start) >= timedelta(seconds=1)
                                for began, ended in timings)
        reward, target, at = daily.mission_reward_ticket, daily.mission_session, daily.mission_completed_at
        if daily.mission_saved:
            if (
                isinstance(reward, bool) or not isinstance(reward, int) or reward < 1
                or target not in closed or not isinstance(at, datetime) or at.utcoffset() is None
            ):
                return "unresolved_mission_source"
            time_range = _mission_session_time_range(target, day)
            if time_range is None or not time_range[0] <= at < time_range[1]:
                return "unresolved_mission_source"
        elif reward is None or (isinstance(reward, int) and not isinstance(reward, bool) and reward == 0):
            if target is not None or at is not None or (reward is None and activity_possible):
                return "unresolved_mission_source"
        else:
            return "unresolved_mission_source"
    for day, daily in sorted(state.event_plans.items()):
        eligible = any(began.date() == day for began, _ in timings)
        for target, processed in ((daily.growth_session, daily.growth_processed),
                                  (daily.gacha_session, daily.gacha_processed)):
            if processed:
                if target not in closed or closed[target][0].date() != day:
                    return "unresolved_daily_action_source"
            elif target is not None or eligible:
                return "unresolved_daily_action_source"
    return None


def _check_analysis_refund_gap_ledger_safety(
    connection: Connection,
    user_id: int,
    completion_candidate_at: datetime,
    previous_end: datetime,
    next_start: datetime,
    plan_sequence: int,
) -> Optional[str]:
    """발생원이 닫힌 열린 구간에서 기존 원장/선택기 검사만 수행한다.

    caller가 후보 존재·aware 시각·기간·요청 연결을 먼저 검증하고 previous_end와
    next_start 사이의 발생원 안전성을 증명해야 한다. next_start는 그 증명에 따른
    기존 지역 경계이며 여기서 새로 계산하거나 전역 known_before를 갱신하지 않는다.

    기존 순서대로 다섯 재화의 최신 원장을 한 번 SELECT하고, 후보 이후/동시각
    거래가 있으면 request_only_database_frontier를 반환한다. 이어 역행 검사,
    지역 Position/Event Key와 선택기를 사용한다. 선택 불가 시에는 기존 코드인
    request_only_unproven_position, 통과 시에는 None이다. snapshot 종료를 실제
    원장 시각으로 간주하지 않으며 거래가 없는 재화도 새로 조회하지 않는다.

    조회/시간 검증 예외는 그대로 전파한다. None은 완료 실행·DB 승인 확인을
    대신하지 않는다. 완료 Service, 상태 기록, RNG, 쓰기나 transaction 제어는 없다.
    """
    candidate_utc = completion_candidate_at.astimezone(timezone.utc)
    latest = fetch_latest_timeline_resource_times(connection, user_id,
        ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"])
    if any(at.astimezone(timezone.utc) >= candidate_utc for at in latest.values()):
        return "request_only_database_frontier"
    _validate_analysis_refund_completion_position(completion_candidate_at, previous_end)
    position = _AnalysisEconomicExecutionPosition(known_before=next_start)
    key = _AnalysisEconomicEventKey(completion_candidate_at, "refund_completion", plan_sequence, None)
    if _select_next_analysis_economic_event(position, None, key) != "refund_completion":
        return "request_only_unproven_position"
    return None


def _analysis_batch_at(runtime: _AnalysisEconomicRuntime, at: datetime) -> Optional[_AnalysisEconomicBatch]:
    batch = runtime.same_time_batch
    return batch if batch is not None and batch.occurred_at.astimezone(timezone.utc) == at.astimezone(timezone.utc) else None


def _open_analysis_economic_batch(
    context: _AnalysisPeriodContext, runtime: _AnalysisEconomicRuntime,
    at: datetime, timeline_keys: tuple[_AnalysisEconomicEventKey, ...],
    plans: Sequence[PlannedAnalysisRefund],
) -> Optional[str]:
    """D2 input must be closed before even its first non-refund INSERT.

    The old inclusive ledger check runs once, before any receipt exists. A SELECT
    cannot claim ownership; later writes must return their actual IDs from the
    delegated Repositories. Same-time new inputs after sealing are an error.
    """
    before = runtime.position.known_before
    if before is None or not at.astimezone(timezone.utc) < before.astimezone(timezone.utc) or runtime.previous_end is None:
        active = _analysis_batch_at(runtime, at)
        if active is not None and active.receipts and not active.finished:
            raise RuntimeError("economic batch source proof changed after its first event")
        return "d2_input_open"
    timeline = runtime.timeline_cursor
    if timeline is not None and not timeline.input_closed:
        prefix = timeline.published_through
        if prefix is None or (prefix[0].astimezone(timezone.utc), prefix[1]) < (at.astimezone(timezone.utc), TIMELINE_PRIORITIES["stamina"]):
            return "d2_input_open"
    if (any(key.event_kind not in TIMELINE_PRIORITIES or key.occurred_at.astimezone(timezone.utc) != at.astimezone(timezone.utc) for key in timeline_keys)
            or tuple(sorted(timeline_keys, key=lambda key: (TIMELINE_PRIORITIES[key.event_kind], key.source_order))) != timeline_keys
            or any(key in timeline_keys[:index] for index, key in enumerate(timeline_keys))):
        raise ValueError("economic batch requires unique ordered original Timeline input")
    sequences = tuple(sorted(p.plan_sequence for p in plans))
    existing = _analysis_batch_at(runtime, at)
    if existing is not None:
        if (existing.transaction is not context.connection.get_transaction()
                or not set(sequences).issubset(existing.completion_sequences)
                or any(key not in existing.timeline_keys for key in timeline_keys)):
            raise RuntimeError("closed economic batch received a different transaction or late input")
        return None
    last = runtime.position.last_processed_key
    if last is not None and last.occurred_at.astimezone(timezone.utc) == at.astimezone(timezone.utc):
        return "request_only_unowned_same_time_position"
    if not context.connection.in_transaction() or context.connection.get_transaction() is None:
        raise RuntimeError("economic batch requires the owner's existing root transaction")
    reason = _check_analysis_refund_gap_ledger_safety(context.connection, runtime.user_id,
        at, runtime.previous_end, before, sequences[0])
    if reason is not None:
        return reason
    runtime.same_time_batch = _AnalysisEconomicBatch(at, context.connection.get_transaction(), timeline_keys, tuple(sorted(plans, key=lambda p: p.plan_sequence)))
    return None


def _check_analysis_economic_batch_receipts(
    context: _AnalysisPeriodContext, runtime: _AnalysisEconomicRuntime,
) -> dict[int, dict[str, object]]:
    """An unowned equal/future row is never adopted, even after the first INSERT.

    No balances are calculated. IDs come only from actual delegated INSERT
    results; the SELECT checks identity/time/type/reference and detects external
    writes. Any inconsistency poisons Runtime and rolls back the whole owner.
    """
    batch = runtime.same_time_batch
    if batch is None or batch.transaction is not context.connection.get_transaction() or not context.connection.in_transaction():
        raise RuntimeError("economic batch must keep its original live root transaction")
    rows = fetch_analysis_batch_resource_rows(context.connection, runtime.user_id, batch.occurred_at)
    by_id = {row["resource_transaction_id"]: row for row in rows}
    ids = [value for _, receipt in batch.receipts for value in receipt]
    if len(set(ids)) != len(ids) or set(by_id) != set(ids):
        raise RuntimeError("economic batch contains an unowned, missing or future ledger transaction")
    types = {"payment": "payment_grant", "reward": "stage_reward", "mission": "daily_mission_reward",
             "growth": "growth_cost", "stamina": "stage_cost", "refund_completion": "refund_revoke"}
    for key, receipt in batch.receipts:
        for transaction_id in receipt:
            row = by_id[transaction_id]
            if (cast(datetime, row["occurred_at"]).astimezone(timezone.utc) != batch.occurred_at.astimezone(timezone.utc)
                    or row["transaction_type"] != types[key.event_kind]):
                raise RuntimeError("economic batch receipt does not match its delegated event")
            if key.event_kind == "refund_completion":
                plan = next(p for p in batch.completion_plans if p.plan_sequence == key.source_order)
                if row["reference_type"] != "refund" or row["reference_id"] != plan.refund_id:
                    raise RuntimeError("economic batch refund receipt belongs to a different request")
    return by_id


def _check_analysis_batch_completion_order(runtime: _AnalysisEconomicRuntime, plan: PlannedAnalysisRefund) -> None:
    batch = runtime.same_time_batch
    if batch is None:
        raise RuntimeError("economic completion requires its sealed batch")
    processed = [key for key, _ in batch.receipts]
    if any(key not in processed for key in batch.timeline_keys):
        raise RuntimeError("economic batch still has unprocessed same-time Timeline events")
    next_sequence = next((p.plan_sequence for p in batch.completion_plans
        if p.plan_sequence not in runtime.position.dispatched_completion_sequences), None)
    if next_sequence != plan.plan_sequence:
        raise RuntimeError("economic batch completion must follow logical plan_sequence")


def _record_analysis_economic_batch_receipt(
    context: _AnalysisPeriodContext, runtime: _AnalysisEconomicRuntime,
    key: _AnalysisEconomicEventKey, ids: Sequence[int],
) -> None:
    batch = runtime.same_time_batch
    if batch is None or batch.finished:
        raise RuntimeError("economic batch receipt requires its active sealed input")
    if key.event_kind != "refund_completion" and key not in batch.timeline_keys:
        raise RuntimeError("economic batch event was not in its sealed input")
    if any(previous == key for previous, _ in batch.receipts):
        raise RuntimeError("economic batch cannot record the same logical event twice")
    batch.receipts.append((key, tuple(ids)))
    rows = _check_analysis_economic_batch_receipts(context, runtime)
    # Bind receipts to the actual delegated source, not merely its time/type.
    timeline = runtime.timeline_cursor
    if key.event_kind in TIMELINE_PRIORITIES and timeline is not None:
        event = timeline.plan.events[timeline.next_event_index - 1]
        if _build_analysis_timeline_event_key(cast(_PlannedAnalysisSession, runtime.active_session), event) != key:
            raise RuntimeError("economic batch receipt changed its Timeline source")
        payload = event[4]
        reference_type, reference_id = None, None
        if key.event_kind == "payment":
            expected = [(resource, getattr(payload, name)) for name, resource in PAYMENT_GRANT_RESOURCE_TYPES.items() if getattr(payload, name)]
            reference_type, reference_id = "payment", timeline.payments[-1].payment_id
        elif key.event_kind == "mission":
            expected = [(resource,amount) for resource,amount in (
                ('gold',payload.reward_gold),('growth_material',payload.reward_material),('gacha_ticket',payload.reward_ticket)) if amount]
            reference_type, reference_id = "daily_mission_event", timeline.missions[-1].daily_mission_event_id
        elif key.event_kind == "growth":
            expected = [(resource, -int(payload[name])) for resource, name in
                        (("gold", "gold_cost"), ("growth_material", "growth_material_cost")) if payload[name]]
            reference_type = "growth_event"
        else:
            storage = cast(_IncrementalStageRecordsCursor, runtime.stage_storage)
            index = payload if key.event_kind == "stamina" else payload["attempt_index"]
            reference_type, reference_id = "stage_attempt", storage.records.stage_attempt_ids[index]
            if key.event_kind == "stamina":
                spent = int(storage.cursor.result.stage_attempt_records[index]["stamina_spent"])
                expected = [("stamina", -spent)] if spent else []
            else:
                expected = [(resource, int(payload[name])) for resource, name in
                            (("gold", "reward_gold"), ("growth_material", "reward_growth_material")) if payload[name]]
        actual = [(rows[i]["resource_type"], rows[i]["amount_delta"]) for i in ids]
        if actual != expected or any(rows[i]["reference_type"] != reference_type or
                (reference_id is not None and rows[i]["reference_id"] != reference_id) for i in ids):
            raise RuntimeError("economic batch receipt does not belong to its exact Timeline payload")


def _advance_analysis_session_economy(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, runtime: _AnalysisEconomicRuntime,
) -> Literal["progressed", "wait", "drained"]:
    """공통 조정기의 Session 분기. 공개된 원본 Timeline과 고정 후보만 한 건 실행한다.

    Timeline끼리의 같은 시각 연속 실행은 같은 Cursor의 바로 이전 원본 Key로
    증명한다. 종료 정각 Payment는 기존 공개 prefix의 priority까지만 허용한다.
    D2 동시각은 전체 입력을 봉인하고 실제 INSERT ID 영수증으로만 검사한다.
    독립 원장 >= C 검사는 바꾸지 않고 묶음 시작 전에 그대로 실행한다.
    """
    storage = runtime.stage_storage
    session = runtime.active_session
    timeline = runtime.timeline_cursor
    stage = runtime.stage_cursor
    if (storage is None or session is None or timeline is None or stage is not storage.cursor
            or timeline.incremental_storage is not storage):
        runtime.wait_reason = "session_internal_sources_unsealed"
        return "wait"
    # Timeline 없이 완료만 남은 호출에서도 환불 SQL 전에 원래 root transaction을 확인한다.
    _check_incremental_stage_connection(context.connection, storage)
    _update_analysis_refund_discovery(context, state, runtime)
    for mission_day, revision in runtime.mission_versions.items():
        daily = state.event_plans.get(mission_day)
        event = runtime.mission_events.get(mission_day)
        if (daily is None or daily.mission_revision != revision or (event is not None and (
                daily.mission_session is not session or daily.mission_completed_at != event.completed_at
                or daily.mission_reward_ticket != event.reward_ticket
                or not _analysis_mission_metadata_matches(daily,event)))):
            if runtime.same_time_batch is not None and not runtime.same_time_batch.finished:
                raise RuntimeError("Mission source changed inside a sealed economic batch")
            runtime.source_boundaries["mission_calendar"] = None
            runtime.wait_reason = "mission_source_revision_changed"
            return "wait"
    boundaries = list(runtime.source_boundaries.values())
    for at in boundaries:
        if at is not None:
            _validate_analysis_refund_completion_position(at, None)
    runtime.position.known_before = (
        min(cast(list[datetime], boundaries), key=lambda at: at.astimezone(timezone.utc))
        if boundaries and all(at is not None for at in boundaries) else None
    )
    timeline_key = None
    if timeline.phase is _AnalysisTimelinePhase.READY:
        timeline_key = _build_analysis_timeline_event_key(session, timeline.plan.events[timeline.next_event_index])
    pending = sorted((p for p in runtime.pending_completions
        if not p.completion_attempted
        and p.plan_sequence not in runtime.position.dispatched_completion_sequences
        and p.plan_sequence not in runtime.blocked_completion_sequences),
        key=lambda p: (cast(datetime, p.prepared_request.completion_candidate_at).astimezone(timezone.utc), p.plan_sequence))
    plan = pending[0] if pending else None
    completion_key = None if plan is None else _AnalysisEconomicEventKey(
        cast(datetime, plan.prepared_request.completion_candidate_at), "refund_completion", plan.plan_sequence, session)
    group = [] if plan is None else [p for p in pending if cast(datetime,
        p.prepared_request.completion_candidate_at).astimezone(timezone.utc) == completion_key.occurred_at.astimezone(timezone.utc)]
    batch = None
    if completion_key is not None and (timeline_key is None
            or timeline_key.occurred_at.astimezone(timezone.utc) >= completion_key.occurred_at.astimezone(timezone.utc)):
        at = completion_key.occurred_at
        last = runtime.position.last_processed_key
        collision = (len(group) > 1 or (stage.result.stage_attempt_records and
                     stage.result.stage_attempt_records[-1]["ended_at"].astimezone(timezone.utc) == at.astimezone(timezone.utc)) or (timeline_key is not None and timeline_key.occurred_at.astimezone(timezone.utc) == at.astimezone(timezone.utc))
                     or (last is not None and last.occurred_at.astimezone(timezone.utc) == at.astimezone(timezone.utc)))
        batch = _analysis_batch_at(runtime, at)
        if collision or batch is not None:
            keys = tuple(_build_analysis_timeline_event_key(session, event) for event in timeline.plan.events[timeline.next_event_index:]
                         if event[0].astimezone(timezone.utc) == at.astimezone(timezone.utc))
            reason = _open_analysis_economic_batch(context, runtime, at, keys, group)
            if reason is not None:
                if reason == "d2_input_open":
                    runtime.wait_reason = reason
                    return "wait"
                _block_analysis_session_completion(runtime, reason, group)
                return "progressed"
            batch = runtime.same_time_batch
    selection = _select_next_analysis_economic_event(runtime.position, timeline_key, completion_key)
    if selection == "wait":
        last = runtime.position.last_processed_key
        # 동일 Timeline의 이미 공개된 prefix만 재사용한다. 새로운 전역 순위가 아니다.
        before = runtime.position.known_before
        if timeline_key is not None and before is not None and (
            completion_key is None or timeline_key.occurred_at.astimezone(timezone.utc) < completion_key.occurred_at.astimezone(timezone.utc)
        ):
            at = timeline_key.occurred_at.astimezone(timezone.utc)
            cutoff = before.astimezone(timezone.utc)
            prefix = timeline.published_through
            event = timeline.plan.events[timeline.next_event_index]
            boundary_proven = at < cutoff or (
                at == cutoff and prefix is not None
                and (at, event[1]) <= (prefix[0].astimezone(timezone.utc), prefix[1])
                and (stage.phase in (_StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED)
                     or (stage.phase is _StageSessionPhase.STARTED and timeline_key.event_kind == "payment"))
            )
            previous_key = (_build_analysis_timeline_event_key(session, timeline.plan.events[timeline.next_event_index - 1])
                            if timeline.next_event_index else None)
            order_proven = (last is None or at > last.occurred_at.astimezone(timezone.utc)
                            or (at == last.occurred_at.astimezone(timezone.utc) and last == previous_key))
            if boundary_proven and order_proven:
                selection = "timeline"
    if selection == "timeline":
        _run_due_analysis_refund_requests(context, state, timeline_key.occurred_at)
        mission_count = len(timeline.missions)
        if batch is not None and timeline_key.occurred_at.astimezone(timezone.utc) == batch.occurred_at.astimezone(timezone.utc):
            _check_analysis_economic_batch_receipts(context, runtime)
            with capture_resource_transaction_ids(context.connection) as ids:
                payment = _advance_analysis_timeline_once(context.connection, storage.records, timeline)
            _record_analysis_economic_batch_receipt(context, runtime, timeline_key, ids)
        else:
            payment = _advance_analysis_timeline_once(context.connection, storage.records, timeline)
        if isinstance(payment, SavedTimelinePayment):
            original_count = len(state.refund_plans)
            _observe_saved_analysis_payment(context, state, session, payment, timeline.payments)
            if runtime.session_completion_block_reason is None:
                for registered in state.refund_plans[original_count:]:
                    candidate = registered.prepared_request.completion_candidate_at
                    if candidate is not None:
                        _validate_analysis_refund_completion_position(candidate, timeline_key.occurred_at)
                        if (runtime.session_completion_block_reason is None
                                and candidate < cast(datetime, session.record["ended_at"])):
                            runtime.pending_completions += (registered,)
        for saved in timeline.missions[mission_count:]:
            state.event_plans[saved.planned.mission_date].mission_saved = True
        runtime.position.last_processed_key = timeline_key
        return "progressed"
    if selection == "refund_completion":
        step = stage.pending_attempt
        candidate = completion_key.occurred_at
        last_end = (stage.result.stage_attempt_records[-1]["ended_at"] if stage.result.stage_attempt_records
                    else cast(datetime, session.record["started_at"]))
        idle = ((runtime.discovering_required_payment or batch is not None) and stage.phase is _StageSessionPhase.STOPPED
                and step is None and stage.result.crash_attempt_index is None
                and last_end <= candidate < cast(datetime, session.record["ended_at"]))
        settled = (stage.phase is _StageSessionPhase.PREPARED and step is not None
                   and last_end == candidate < step.attempt_record["attempted_at"])
        if not idle and not settled and (stage.phase is not _StageSessionPhase.STARTED or step is None
                or not step.attempt_record["attempted_at"] <= candidate < step.attempt_record["ended_at"]):
            _block_analysis_session_completion(runtime, "request_only_no_active_battle", [plan])
            return "progressed"
        _run_due_analysis_refund_requests(context, state, candidate)
        if batch is not None:
            _check_analysis_economic_batch_receipts(context, runtime)
            reason = None
        else:
            reason = _check_analysis_refund_gap_ledger_safety(context.connection, runtime.user_id,
                candidate, last_end if idle or settled else step.attempt_record["attempted_at"],
                cast(datetime, runtime.position.known_before), plan.plan_sequence)
        if reason is not None:
            _block_analysis_session_completion(runtime, reason, [plan])
            return "progressed"
        if batch is not None:
            _check_analysis_batch_completion_order(runtime, plan)
            with capture_resource_transaction_ids(context.connection) as ids:
                outcome = _complete_analysis_refund_if_due(context, state, plan, candidate)
            _record_analysis_economic_batch_receipt(context, runtime, completion_key, ids)
        else:
            outcome = _complete_analysis_refund_if_due(context, state, plan, candidate)
        if outcome is AnalysisRefundCompletionOutcome.COMPLETED:
            _sync_incremental_stage_resources(context.connection, storage, candidate)
        runtime.completion_outcomes[plan.plan_sequence] = outcome
        runtime.position.dispatched_completion_sequences.add(plan.plan_sequence)
        runtime.position.last_processed_key = completion_key
        runtime.pending_completions = tuple(p for p in pending if p is not plan)
        if batch is not None:
            batch.finished = all(sequence in runtime.position.dispatched_completion_sequences for sequence in batch.completion_sequences)
        return "progressed"
    if selection == "empty" and runtime.input_closed and timeline.phase is _AnalysisTimelinePhase.DRAINED:
        return "drained"
    runtime.wait_reason = "await_stage_boundary" if pending else "timeline_input_open"
    return "wait"


def _advance_analysis_economy(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    runtime: _AnalysisEconomicRuntime,
) -> Literal["progressed", "wait", "drained"]:
    """검증된 지역 입력에서 완료 후보를 최대 한 건 전달한다. SQL 오류는 전파한다.

    어댑터가 발생원 증거를 제공해야 하며 후보 부재로 미래 발생원을 닫지 않는다.
    선택기 → 기존 다섯 재화 원장 검사 → 기존 완료 헬퍼 순서다. 열린 입력/미확정
    증거/동시각/원장 차단은 wait_reason을 남기며 호출자가 다음 경계를 결정한다.
    이 함수는 재시도 루프, 요청 저장, 수동 회수, 새 우선순위를 만들지 않는다.
    DB 오류 뒤에는 failed로 남겨 부분 저장을 재실행하지 않는다.

    증명된 Session에서는 같은 조정기가 원본 Timeline과 완료를 한 건씩 실행한다.
    Cursor만 있고 발생원/저장 context가 없으면 wait다. 미래 Attempt를 집계하는
    플레이어 상태 조회는 사용하지 않으며 성공 회수 뒤 재화 전용 동기화만 수행한다.
    """
    if (state.economic_runtime is not runtime or runtime.connection is not context.connection
            or runtime.user_id != context.user_profile.user_id):
        raise RuntimeError("economic runtime must belong to this analysis owner and connection")
    if runtime.phase != "ready":
        raise RuntimeError("economic runtime is executing or has failed and cannot resume")
    if state.period_barrier is not None:
        q, _ = _analysis_period_bounds(context)
        runtime.pending_completions = tuple(p for p in runtime.pending_completions
            if p.prepared_request.completion_candidate_at is not None
            and p.prepared_request.completion_candidate_at <= q)
    runtime.phase = "advancing"
    runtime.wait_reason = None
    try:
        if runtime.stage_cursor is not None or runtime.timeline_cursor is not None:
            seen = set()
            for pending_plan in runtime.pending_completions:
                sequence = pending_plan.plan_sequence
                if (isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0 or sequence in seen
                        or not any(p is pending_plan for p in state.refund_plans)):
                    raise ValueError("economic completion inputs require registered unique positive plan sequences")
                seen.add(sequence)
            return _advance_analysis_session_economy(context, state, runtime)
        pending = []
        sequences = set()
        for plan in runtime.pending_completions:
            sequence = plan.plan_sequence
            if (isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0
                    or sequence in sequences or not any(p is plan for p in state.refund_plans)):
                raise ValueError("economic completion inputs require registered unique positive plan sequences")
            sequences.add(sequence)
            if sequence not in runtime.position.dispatched_completion_sequences:
                pending.append(plan)
            elif sequence not in runtime.completion_outcomes:
                raise RuntimeError("dispatched economic completion requires its original outcome")
        if not pending:
            runtime.pending_completions = ()
            if runtime.input_closed:
                return "drained"
            runtime.wait_reason = "economic_input_open"
            return "wait"

        boundaries = list(runtime.source_boundaries.values())
        for boundary in boundaries:
            if boundary is not None:
                _validate_analysis_refund_completion_position(boundary, None)
        runtime.position.known_before = (
            min(cast(list[datetime], boundaries), key=lambda at: at.astimezone(timezone.utc))
            if boundaries and all(at is not None for at in boundaries) else None
        )
        candidates = []
        for plan in pending:
            candidate_at = plan.prepared_request.completion_candidate_at
            if candidate_at is None:
                runtime.wait_reason = "completion_candidate_unconfirmed"
                return "wait"
            _validate_analysis_refund_completion_position(candidate_at, None)
            candidates.append((candidate_at.astimezone(timezone.utc), plan))
        earliest = min(at for at, _ in candidates)
        first = [plan for at, plan in candidates if at == earliest]
        first.sort(key=lambda p: p.plan_sequence)
        plan = first[0]
        candidate_at = cast(datetime, plan.prepared_request.completion_candidate_at)
        key = _AnalysisEconomicEventKey(candidate_at, "refund_completion", plan.plan_sequence, None)
        batch = _analysis_batch_at(runtime, candidate_at)
        if len(first) > 1 or batch is not None:
            reason = _open_analysis_economic_batch(context, runtime, candidate_at, (), first)
            if reason is not None:
                runtime.wait_reason = reason
                return "wait"
            batch = runtime.same_time_batch
        if _select_next_analysis_economic_event(runtime.position, None, key) != "refund_completion":
            runtime.wait_reason = "request_only_unproven_position"
            return "wait"
        last = runtime.position.last_processed_key
        if (batch is None and last is not None
                and last.occurred_at.astimezone(timezone.utc) == candidate_at.astimezone(timezone.utc)):
            runtime.wait_reason = "request_only_unowned_same_time_position"
            return "wait"
        if runtime.previous_end is None:
            runtime.wait_reason = "gap_boundary_unconfirmed"
            return "wait"
        _validate_analysis_refund_completion_position(candidate_at, runtime.previous_end)
        if candidate_at.astimezone(timezone.utc) == runtime.previous_end.astimezone(timezone.utc):
            runtime.wait_reason = "request_only_same_time"
            return "wait"
        if batch is None:
            reason = _check_analysis_refund_gap_ledger_safety(
                connection=context.connection, user_id=plan.prepared_request.user_id,
                completion_candidate_at=candidate_at, previous_end=runtime.previous_end,
                next_start=cast(datetime, runtime.position.known_before), plan_sequence=plan.plan_sequence,
            )
            if reason is not None:
                runtime.wait_reason = reason
                return "wait"
            outcome = _complete_analysis_refund_if_due(context, state, plan, candidate_at)
        else:
            _check_analysis_batch_completion_order(runtime, plan)
            _check_analysis_economic_batch_receipts(context, runtime)
            with capture_resource_transaction_ids(context.connection) as ids:
                outcome = _complete_analysis_refund_if_due(context, state, plan, candidate_at)
            _record_analysis_economic_batch_receipt(context, runtime, key, ids)
        runtime.completion_outcomes[plan.plan_sequence] = outcome
        runtime.position.dispatched_completion_sequences.add(plan.plan_sequence)
        runtime.position.last_processed_key = key
        runtime.pending_completions = tuple(p for p in pending if p is not plan)
        if batch is not None:
            batch.finished = all(sequence in runtime.position.dispatched_completion_sequences for sequence in batch.completion_sequences)
        return "progressed"
    except Exception:
        runtime.phase = "failed"
        if runtime.stage_storage is not None:
            _fail_incremental_stage_storage(runtime.stage_storage)
        raise
    finally:
        if runtime.phase == "advancing":
            runtime.phase = "ready"


def _run_analysis_refund_gap_economy(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    plan: PlannedAnalysisRefund,
    previous_end: datetime,
    known_before: datetime,
    source: Literal["same_day_sessions", "cross_day_sessions", "period_tail", "no_login_day", "reconnection"],
    *, completion_group: Sequence[PlannedAnalysisRefund] = (),
) -> str:
    """발생원 검사를 통과한 지역 어댑터의 증거와 단일 후보를 조정기에 연결한다.

    source는 이미 통과한 종합 발생원 검사의 식별자다. 검사 이전이나 Session 시각
    하나만으로 호출하면 안 된다. 기존 결과 문자열/SQL 순서를 유지하며 미승인
    전달 결과는 별도 캐시로 남겨 자동 재시도하지 않는다. 완료 표식은 기존 헬퍼가 쓴다.
    """
    runtime = state.economic_runtime
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    if (runtime.connection is not context.connection or runtime.user_id != context.user_profile.user_id
            or runtime.phase != "ready"):
        raise RuntimeError("economic runtime must remain with its original active analysis owner")
    if (not any(p is plan for p in state.refund_plans)
            or sum(p.plan_sequence == plan.plan_sequence for p in state.refund_plans) != 1):
        raise ValueError("economic completion must keep its original registered plan")
    batch = _analysis_batch_at(runtime, cast(datetime, plan.prepared_request.completion_candidate_at)) if plan.prepared_request.completion_candidate_at is not None else None
    if batch is not None and (batch.transaction is not context.connection.get_transaction() or not context.connection.in_transaction()):
        raise RuntimeError("economic batch cannot be reused after its root transaction ended")
    if plan.plan_sequence in runtime.blocked_completion_sequences:
        return runtime.blocked_completion_sequences[plan.plan_sequence]
    if plan.plan_sequence not in runtime.position.dispatched_completion_sequences:
        if runtime.phase != "ready":
            raise RuntimeError("economic runtime is executing or has failed and cannot resume")
        runtime.source_boundaries = {source: known_before}
        runtime.previous_end = previous_end
        runtime.pending_completions = tuple(completion_group) if completion_group else (plan,)
        runtime.input_closed = True
        while runtime.pending_completions:
            if _advance_analysis_economy(context, state, runtime) == "wait":
                return cast(str, runtime.wait_reason)
    outcome = runtime.completion_outcomes[plan.plan_sequence]
    if outcome is AnalysisRefundCompletionOutcome.SKIPPED:
        return "request_only_saved_request_not_approved"
    return outcome.value


def _run_analysis_gap_candidates(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
    previous_end: datetime, frontier: datetime,
    source: Literal["same_day_sessions", "cross_day_sessions", "period_tail", "no_login_day", "reconnection"],
    validate_source: Callable[[PlannedAnalysisRefund], Optional[str]],
) -> str:
    """공개된 구간 후보를 열거하고 기존 조정기에 전달한다. 새 완료 실행기는 아니다.

    계획 순번은 식별에만 사용한다. 동시각 후보는 봉인된 입력에서 논리적 계획 순번으로 묶고,
    각 실제 요청이 저장된 뒤 발생원/원장 검사를 통과한 후보만 전달한다.
    """
    if any(p.payment_sequence is None for p in state.refund_plans):
        return "refund_plan_unconfirmed"
    runtime = state.economic_runtime
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    candidates = [p for p in _analysis_refund_candidates(state, frontier)
                  if previous_end < cast(datetime, p.prepared_request.completion_candidate_at) < frontier]
    if not candidates:
        return "skipped_no_candidate"
    result = "skipped_no_candidate"
    offset = 0
    while offset < len(candidates):
        plan = candidates[offset]
        candidate = cast(datetime, plan.prepared_request.completion_candidate_at)
        group = []
        while offset < len(candidates) and cast(datetime, candidates[offset].prepared_request.completion_candidate_at).astimezone(timezone.utc) == candidate.astimezone(timezone.utc):
            group.append(candidates[offset])
            offset += 1
        group.sort(key=lambda p: p.plan_sequence)
        _run_due_analysis_refund_requests(context, state, candidate)
        reasons = [validate_source(p) for p in group]
        if any(reason is not None for reason in reasons):
            result = next(reason for reason in reasons if reason is not None)
            continue
        if len(group) == 1:
            result = _run_analysis_refund_gap_economy(context, state, group[0], previous_end, frontier, source)
        else:
            result = _run_analysis_refund_gap_economy(context, state, group[0], previous_end, frontier, source, completion_group=group)
        for candidate_plan in group:
            if (candidate_plan.plan_sequence not in runtime.position.dispatched_completion_sequences
                    and result.startswith("request_only_")):
                runtime.blocked_completion_sequences[candidate_plan.plan_sequence] = result
    return result


def _close_analysis_elapsed_refund_candidates(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState, through: datetime,
) -> None:
    """이미 닫힌 경제 구간의 미지원 후보는 시도와 구별해 기록한다. 재시도하지 않는다."""
    if not state.request_frontier_active or not state.refund_plans:
        return
    runtime = state.economic_runtime
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    for plan in _analysis_refund_candidates(state, through):
        runtime.blocked_completion_sequences[plan.plan_sequence] = "request_only_closed_economic_interval"


def _check_analysis_reconnection_refund_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
    *, plan: PlannedAnalysisRefund,
) -> Optional[str]:
    """확정된 재접속 전/후의 E < C < R 증거를 기존 공통 조정기에 전달한다.

    daily 계획 갱신/요청 flush 후, 다음 INSERT 이전에만 호출한다. 후속 Crash
    행동/CS/Mission 갱신과 이전 경제 저장이 끝나야 하며 자정 통과 Crash는 제외한다.
    재접속 큐는 복제/재계획하지 않고 아직 실행하지 않은 실제 계획 참조로 확인한다.
    """
    request = plan.prepared_request
    candidate = request.completion_candidate_at
    if candidate is None:
        return "skipped_no_candidate"
    if plan.completion_attempted:
        return "skipped_already_attempted"
    if (isinstance(plan.plan_sequence, bool) or not isinstance(plan.plan_sequence, int)
            or not 0 < plan.plan_sequence < state.next_refund_plan_sequence
            or plan.completion_succeeded is not None):
        return "refund_plan_unconfirmed"
    previous = state.last_completed_session
    if not upcoming_sessions or previous is None or state.last_completed_session_economy is None:
        return "request_only_unclosed_session"
    following = upcoming_sessions[0]
    if previous.reconnect_crash_event_id is None and following.reconnect_crash_event_id is None:
        return "request_only_reconnection_source"
    if state.pending_crash_effects is not None or state.last_resolved_crash_at is None:
        return "request_only_crash_followups_unresolved"
    resolved = following if following.reconnect_crash_event_id is not None else previous
    if resolved is not state.resolved_reconnection:
        return "request_only_reconnection_source"
    began, end, _ = _analysis_session_timing(previous)
    start = cast(datetime, following.record["started_at"])
    for at in (began, end, start, candidate, request.requested_at):
        _validate_analysis_refund_completion_position(at, None)
    if (state.last_completed_session_economy != (previous.session_id, end)
            or state.last_session_ended_at != end or not state.actual_session_timings
            or state.actual_session_timings[-1] != _analysis_session_timing(previous)
            or previous.stage_records is not None or previous.prepared_payments
            or previous.record.get("user_id") != context.user_profile.user_id):
        return "economy_snapshot_mismatch"
    if (began.astimezone(GAME_TIMEZONE).date() != end.astimezone(GAME_TIMEZONE).date()
            or state.last_resolved_crash_at > end
            or previous.record.get("end_reason") not in ("logout", "crash")):
        return "request_only_session_calendar"
    if previous.record["end_reason"] == "crash" and state.last_resolved_crash_at != end:
        return "request_only_crash_followups_unresolved"
    if not end < candidate < start:
        return "request_only_gap_time_window"
    day = candidate.astimezone(GAME_TIMEZONE).date()
    if not context.start_date <= day <= context.end_date or candidate.astimezone(GAME_TIMEZONE).time() == time.min:
        return "request_only_gap_time_window"
    future = list(upcoming_sessions) + [s for queue in state.pending_reconnections.values() for s in queue]
    frontier = start
    for queued in upcoming_sessions:
        a, b, _ = _analysis_session_timing(queued)
        if (queued.session_id is not None or queued.stage_records is not None or queued.prepared_payments
                or a < frontier or b <= a):
            return "request_only_session_queue_unsealed"
        frontier = b
    if any(cast(datetime, queued.record["started_at"]) < start for queued in future):
        return "request_only_reconnection_source"
    for event_date, daily in state.event_plans.items():
        horizon = datetime.combine(event_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
        if not daily.mission_saved and daily.mission_reward_ticket != 0:
            target, at = daily.mission_session, daily.mission_completed_at
            if target is not None and at is not None:
                if not any(target is s for s in future) or at < start:
                    return "request_only_unresolved_mission"
            elif daily.mission_known_before is None or daily.mission_known_before < min(start, horizon):
                return "request_only_unresolved_mission"
        for target, processed in ((daily.growth_session, daily.growth_processed),
                                  (daily.gacha_session, daily.gacha_processed)):
            if processed:
                if target is not None and cast(datetime, target.record["ended_at"]) >= candidate:
                    return "request_only_unclosed_daily_action"
            elif target is not None:
                if not any(target is s for s in future) or cast(datetime, target.record["started_at"]) < start:
                    return "request_only_unclosed_daily_action"
            elif event_date not in state.stopped_dates and event_date <= day:
                return "request_only_unclosed_daily_action"
    if not plan.is_required and plan.payment_sequence is not None:
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
    else:
        required = (context.required_refund_source in REQUIRED_REFUND_PAYMENT_RULES and plan.is_required
                    and request.refund_source == context.required_refund_source
                    and request.payment_id == state.required_payment_id
                    and state.required_refund_prepared_payment_sequence is not None
                    and state.required_refund_session_id is not None)
        additional = (context.required_refund_source is None and not plan.is_required
                      and request.refund_source == "additional" and state.required_payment_id is None
                      and state.required_refund_prepared_payment_sequence is None)
        identifiers = (request.payment_id,) + ((state.required_payment_id,
            state.required_refund_prepared_payment_sequence, state.required_refund_session_id) if required else ())
        if (not (required or additional) or request.user_id != context.user_profile.user_id
                or state.actual_payment_count < 1 or any(isinstance(value, bool) or not isinstance(value, int)
                    or value <= 0 for value in identifiers)
                or (required and state.required_refund_prepared_payment_sequence >= state.next_payment_sequence)):
            return "unresolved_refund_fallback"
        if (isinstance(plan.refund_id, bool) or not isinstance(plan.refund_id, int) or plan.refund_id <= 0
                or (plan.is_required and state.required_refund_id != plan.refund_id)):
            return "refund_request_unconfirmed"
    if request.review_status != "approved" or not request.requested_at <= candidate:
        return "request_only_not_approved"
    return None



def _run_analysis_reconnection_refund_completion(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
) -> str:
    if not state.refund_plans:
        return "skipped_no_plan"
    previous = state.last_completed_session
    if previous is None or not upcoming_sessions:
        return "request_only_unclosed_session"
    end = _analysis_session_timing(previous)[1]
    start = _analysis_session_timing(upcoming_sessions[0])[0]
    if len(state.refund_plans) > 1 or (not state.refund_plans[0].is_required and state.refund_plans[0].payment_sequence is not None):
        return _run_analysis_gap_candidates(context, state, end, start, "reconnection",
            lambda plan: _check_analysis_reconnection_refund_sources(context, state, upcoming_sessions, plan=plan))
    plan = state.refund_plans[0]
    reason = _check_analysis_reconnection_refund_sources(context, state, upcoming_sessions, plan=plan)
    if reason is not None:
        return reason
    return _run_analysis_refund_gap_economy(context, state, plan, end, start, "reconnection")

def _run_analysis_no_login_day_refund_completion(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    initial_session_queue: tuple[_PlannedAnalysisSession, ...],
) -> str:
    """완성된 최초 빈 큐와 연속 날짜 마감 증거 뒤 E < D < C < H에서만 완료한다.

    owner가 보존한 원본 큐와 기존 발생원 검사를 먼저 사용한다. 통과 후에만
    실제 다섯 재화 원장을 조회하며, 증명된 다음 날 자정 H를 지역 배타적 경계로
    전달한다. 원장 검사까지 통과해야 기존 완료 헬퍼를 후보 C로 호출한다.
    전역 known_before, 시각, RNG, 잠금·SAVEPOINT·재시도 정책은 변경하지 않는다.

    기존 skipped_*/차단 코드와 완료/부족 결과를 그대로 반환한다. DB 미승인
    SKIPPED는 시도 완료로 표시하지 않는다. 예외 복구나 transaction 제어를
    추가하지 않고 사용자 owner에 전파한다.
    """
    if not state.refund_plans:
        return "skipped_no_plan"
    if len(state.refund_plans) > 1 or (not state.refund_plans[0].is_required and state.refund_plans[0].payment_sequence is not None):
        frontier = datetime.combine(processing_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
        if state.last_completed_session_economy is not None and frontier is not None:
            return _run_analysis_gap_candidates(context, state,
                state.last_completed_session_economy[1], frontier, "no_login_day",
                lambda plan: _check_analysis_no_login_day_refund_sources(context, state, processing_date, initial_session_queue, plan=plan))
    if len(state.refund_plans) == 1:
        if state.refund_plans[0].prepared_request.completion_candidate_at is None:
            return "skipped_no_candidate"
        if state.refund_plans[0].completion_attempted:
            return "skipped_already_attempted"
    reason = _check_analysis_no_login_day_refund_sources(context, state, processing_date, initial_session_queue)
    if reason is not None:
        return reason

    plan = state.refund_plans[0]
    previous_end = cast(tuple[int, datetime], state.last_completed_session_economy)[1]
    horizon = datetime.combine(processing_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    return _run_analysis_refund_gap_economy(
        context, state, plan, previous_end, horizon, "no_login_day",
    )


def _run_analysis_period_tail_refund_completion(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
) -> str:
    """owner 최종 요청 저장·필수 ID 검증 뒤 E < C <= Q < H에서만 완료한다.

    processing_date는 실제 루프 종료 값이다. 기존 발생원 검사 통과 뒤에만
    원장을 조회하며, 원장 검사 통과 뒤에만 기존 완료 헬퍼를 호출한다. H는
    다음 Session을 가정한 시각이 아니라 증명된 기간의 배타적 경계다. 공통
    검사의 next_start에 H를 전달하되 전역 known_before는 갱신하지 않는다.

    차단 사유는 그대로 반환한다. 후보 없음/기시도는 skipped_*이며 실제 DB
    미승인 SKIPPED는 소모하지 않는다. 완료/부족의 표식·잠금·SAVEPOINT는 기존
    헬퍼가 관리한다. SQL 재구현, RNG, 시각 보정, 재시도나 예외 복구는 하지 않는다.
    """
    if not state.refund_plans:
        return "skipped_no_plan"
    if len(state.refund_plans) > 1 or (not state.refund_plans[0].is_required and state.refund_plans[0].payment_sequence is not None):
        frontier = datetime.combine(processing_date, time.min, tzinfo=GAME_TIMEZONE)
        if state.last_completed_session_economy is not None and frontier is not None:
            return _run_analysis_gap_candidates(context, state,
                state.last_completed_session_economy[1], frontier, "period_tail",
                lambda plan: _check_analysis_period_tail_refund_sources(context, state, processing_date, plan=plan))
    if len(state.refund_plans) == 1:
        if state.refund_plans[0].prepared_request.completion_candidate_at is None:
            return "skipped_no_candidate"
        if state.refund_plans[0].completion_attempted:
            return "skipped_already_attempted"
    reason = _check_analysis_period_tail_refund_sources(context, state, processing_date)
    if reason is not None:
        return reason

    plan = state.refund_plans[0]
    previous_end = cast(tuple[int, datetime], state.last_completed_session_economy)[1]
    horizon = datetime.combine(processing_date, time.min, tzinfo=GAME_TIMEZONE)
    return _run_analysis_refund_gap_economy(
        context, state, plan, previous_end, horizon, "period_tail",
    )


def _run_analysis_cross_day_refund_completion(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
) -> str:
    """당일 첫 INSERT 전에 완성된 큐로 증명한 E < D < C < S에서만 완료한다.

    daily runner의 최초 계획 갱신과 시작 요청 저장 뒤에 호출한다. 기존 발생원
    검사에 실패하면 원장을 조회하지 않으며, 기존 원장 검사에 실패하면 완료를
    호출하지 않는다. 차단 코드는 그대로 반환하고 요청-only로 남긴다.
    후보 없음/기시도는 skipped_*이며 실제 DB 미승인 SKIPPED도 소모하지 않는다.
    완료/부족 표식과 잠금·SAVEPOINT는 기존 완료 헬퍼만 담당한다. 사용자
    transaction의 예외를 숨기거나 시각·RNG·전역 known_before를 변경하지 않는다.
    """
    if not state.refund_plans:
        return "skipped_no_plan"
    if len(state.refund_plans) > 1 or (not state.refund_plans[0].is_required and state.refund_plans[0].payment_sequence is not None):
        frontier = cast(datetime, upcoming_sessions[0].record["started_at"]) if upcoming_sessions else None
        if state.last_completed_session_economy is not None and frontier is not None:
            return _run_analysis_gap_candidates(context, state,
                state.last_completed_session_economy[1], frontier, "cross_day_sessions",
                lambda plan: _check_analysis_cross_day_refund_sources(context, state, processing_date, upcoming_sessions, plan=plan))
    if len(state.refund_plans) == 1:
        if state.refund_plans[0].prepared_request.completion_candidate_at is None:
            return "skipped_no_candidate"
        if state.refund_plans[0].completion_attempted:
            return "skipped_already_attempted"
    reason = _check_analysis_cross_day_refund_sources(context, state, processing_date, upcoming_sessions)
    if reason is not None:
        return reason

    plan = state.refund_plans[0]
    previous_end = cast(tuple[int, datetime], state.last_completed_session_economy)[1]
    next_start = cast(datetime, upcoming_sessions[0].record["started_at"])
    return _run_analysis_refund_gap_economy(
        context, state, plan, previous_end, next_start, "cross_day_sessions",
    )


def _check_analysis_same_day_refund_sources(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    previous_session: _PlannedAnalysisSession,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
    *, plan: PlannedAnalysisRefund,
) -> Optional[str]:
    """같은 daily runner가 닫은 정상 Session 뒤의 엄격한 열린 구간만 지원한다.

    caller는 직전 _save_analysis_session_events 및 종료 요청 저장 성공 후, 다음
    Session의 INSERT/Recovery/Stage 준비 전에 정확히 한 번 호출한다. 이전 기록의
    해제·집계, 미래 큐/재접속, Mission/Daily 대상과 원본 결제 연결을 함께
    검사한다. 다음 큐에서 나올 새 결제/추가 후보는 다음 시작 이전을 침범할 수 없다.
    이 증명 뒤에만 조정기의 지역 known_before를 다음 시작으로 둔다. 이전 종료는
    별도의 엄격한 하한이며 가짜 마지막 Event Key를 만들지 않는다. 완료 전달 위치만
    Runtime에 기록하며 Session 내부/전체 기간의 발생원 확정을 의미하지 않는다.

    skipped_*는 후보 없음/미도래/기시도다. request_only_*는 지원하지 않는 근거를
    반환하며 시각·시도 표식을 바꾸지 않는다. 실제 DB 미승인으로 SKIPPED인 경우도
    소모하지 않는다. caller의 서로 겹치지 않는 인접 구간에서만 호출하므로 그 후보를
    나중 구간에서 재시도하지 않는다. 완료/부족은 기존 헬퍼만 기록한다. RNG, 수동
    잔액 변경, 새 SAVEPOINT/transaction, 중단된 원장 복구나 재추첨은 하지 않는다.
    """
    request = plan.prepared_request
    candidate_at = request.completion_candidate_at
    if candidate_at is None:
        return "skipped_no_candidate"
    _validate_analysis_refund_completion_position(candidate_at, None)
    if plan.completion_attempted:
        return "skipped_already_attempted"
    if not upcoming_sessions:
        return "request_only_no_next_session"

    previous_start, previous_end, _ = _analysis_session_timing(previous_session)
    next_session = upcoming_sessions[0]
    next_start, _, _ = _analysis_session_timing(next_session)
    _validate_analysis_refund_completion_position(previous_start, None)
    _validate_analysis_refund_completion_position(previous_end, None)
    _validate_analysis_refund_completion_position(next_start, None)
    candidate_utc = candidate_at.astimezone(timezone.utc)
    previous_utc, next_utc = previous_end.astimezone(timezone.utc), next_start.astimezone(timezone.utc)
    if candidate_utc < previous_utc:
        return "request_only_past_candidate"
    if candidate_utc in (previous_utc, next_utc):
        return "request_only_same_time"
    if candidate_utc > next_utc:
        return "skipped_not_due"
    period_start = datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE)
    period_limit = datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE)
    if not period_start <= candidate_at <= period_limit:
        return "request_only_outside_period"
    day = next_start.astimezone(GAME_TIMEZONE).date()
    if (
        previous_start.astimezone(GAME_TIMEZONE).date() != day
        or previous_end.astimezone(GAME_TIMEZONE).date() != day
        or previous_session.record["end_reason"] != "logout"
        or previous_session.reconnect_crash_event_id is not None
        or next_session.reconnect_crash_event_id is not None
    ):
        return "request_only_session_scope"
    if (
        previous_session.session_id is None
        or previous_session.stage_records is not None
        or previous_session.prepared_payments
        or state.last_session_ended_at != previous_end
        or not state.actual_session_timings
        or state.actual_session_timings[-1][:2] != (previous_start, previous_end)
        or any(end > previous_end for _, end, _ in state.actual_session_timings)
    ):
        return "request_only_unclosed_session"

    future_sessions = list(upcoming_sessions) + [
        session for pending in state.pending_reconnections.values() for session in pending
    ]
    for session in future_sessions:
        _validate_analysis_refund_completion_position(cast(datetime, session.record["started_at"]), None)
    if any(
        session.session_id is not None or session.stage_records is not None or session.prepared_payments
        or cast(datetime, session.record["started_at"]).astimezone(timezone.utc) < next_utc
        for session in future_sessions
    ):
        return "request_only_future_session_frontier"
    for event_date, daily in state.event_plans.items():
        if not daily.mission_saved and daily.mission_reward_ticket != 0:
            if daily.mission_completed_at is not None and daily.mission_session is not None:
                _validate_analysis_refund_completion_position(daily.mission_completed_at, None)
                if (
                    not any(session is daily.mission_session for session in future_sessions)
                    or daily.mission_completed_at.astimezone(timezone.utc) < next_utc
                ):
                    return "request_only_unresolved_mission"
            elif event_date == day or daily.mission_reward_ticket is not None:
                return "request_only_unresolved_mission"
            # 미계획인 과거 날짜는 재배치하지 않고, 미래 날짜의 최초 시각은 다음 시작 이후다.
        for target, processed in ((daily.growth_session, daily.growth_processed),
                                  (daily.gacha_session, daily.gacha_processed)):
            if not processed and target is not None and not any(session is target for session in future_sessions):
                return "request_only_unclosed_daily_action"

    if not plan.is_required and plan.payment_sequence is not None:
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
    else:
        if (
            context.required_refund_source not in REQUIRED_REFUND_PAYMENT_RULES
            or not plan.is_required or request.refund_source != context.required_refund_source
            or request.user_id != context.user_profile.user_id
            or state.required_payment_id != request.payment_id
            or state.required_refund_prepared_payment_sequence is None
        ):
            return "request_only_unsealed_refund_source"
        if plan.refund_id is None or state.required_refund_id != plan.refund_id:
            return "request_only_request_not_saved"
    if request.review_status != "approved":
        return "request_only_not_approved"
    _validate_analysis_refund_completion_position(request.requested_at, None)
    if not period_start <= request.requested_at <= candidate_at:
        return "request_only_request_time"

    return None



def _run_analysis_refund_completion_between_sessions(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
    previous_session: _PlannedAnalysisSession,
    upcoming_sessions: Sequence[_PlannedAnalysisSession],
) -> str:
    if not state.refund_plans:
        return "skipped_no_plan"
    if not upcoming_sessions:
        return "request_only_no_next_session"
    if len(state.refund_plans) > 1 and any(p.payment_sequence is None for p in state.refund_plans):
        return "request_only_multiple_plans"
    previous_end = _analysis_session_timing(previous_session)[1]
    next_start = _analysis_session_timing(upcoming_sessions[0])[0]
    if len(state.refund_plans) > 1 or (not state.refund_plans[0].is_required and state.refund_plans[0].payment_sequence is not None):
        return _run_analysis_gap_candidates(context, state, previous_end, next_start, "same_day_sessions",
            lambda plan: _check_analysis_same_day_refund_sources(context, state, previous_session, upcoming_sessions, plan=plan))
    plan = state.refund_plans[0]
    reason = _check_analysis_same_day_refund_sources(context, state, previous_session, upcoming_sessions, plan=plan)
    if reason is not None:
        return reason
    return _run_analysis_refund_gap_economy(
        context, state, plan, previous_end, next_start, "same_day_sessions",
    )

def _try_analysis_diamond_gacha(context, state, session):
    """Use the original Session-end opportunity after existing ticket actions.

    A shortened/Crash Session cancels its future opportunity rather than moving
    it to T. Ineligibility leaves the day available for a later real Session.
    This runs after the existing D2 economy, without publishing a new D2 kind.
    """
    at = session.diamond_gacha_at
    if (at is None or session.record['end_reason'] != 'logout'
            or at != session.record['ended_at'] or not _event_is_in_analysis_period(context, at)):
        return None
    day = at.astimezone(GAME_TIMEZONE).date()
    if day in state.diamond_gacha_decisions:
        return state.diamond_gacha_decisions[day]
    # End exactly at midnight supplies no activity on the new KST date.
    activity = _mission_session_time_range(session, day)
    if activity is None:
        return None
    return decide_and_save_daily_diamond_gacha_with_connection(
        connection=context.connection, user_id=context.user_profile.user_id,
        session_id=session.session_id, at=at, banner_code=DEFAULT_GACHA_BANNER_CODE,
        player_type=context.user_profile.player_type, random_seed=context.user_profile.random_seed,
        characters_by_id=context.characters_by_id, decisions=state.diamond_gacha_decisions)


def _try_analysis_free_gacha(context, state, session):
    """After tickets and diamonds, use the original normal Session-end opportunity.

    Cancel future opportunities on early exit/Crash; never move them to T or
    seal open D2 inputs. A later eligible opportunity may supply the day's first
    trial. Funds and payer/level/signup attributes do not gate a free summon.
    """
    at = session.free_gacha_at
    if (at is None or session.record['end_reason'] != 'logout'
            or at != session.record['ended_at'] or not _event_is_in_analysis_period(context, at)):
        return None
    day = at.astimezone(GAME_TIMEZONE).date()
    if day in state.free_gacha_decisions:
        return state.free_gacha_decisions[day]
    if _mission_session_time_range(session, day) is None:
        return None
    return decide_and_save_daily_free_gacha_with_connection(
        connection=context.connection, user_id=context.user_profile.user_id,
        session_id=session.session_id, at=at, banner_code=DEFAULT_GACHA_BANNER_CODE,
        player_type=context.user_profile.player_type, random_seed=context.user_profile.random_seed,
        characters_by_id=context.characters_by_id, decisions=state.free_gacha_decisions)


def _save_analysis_session_events(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    session: _PlannedAnalysisSession,
    result: StageSessionGenerationResult,
) -> None:
    """확정된 Session 원장 뒤 기존 Growth/Gacha를 저장하고 성공 상태를 반영한다.

    Mission 계획은 기존 갱신 위치에서 결정하며 저장만 원장에 위임한다. 원장은
    RNG 없이 Stage/Payment/Mission을 한 번 저장하고 최종 Stage 상태를 검증한다.
    반환된 Payment/Mission만 집계한 뒤 같은 Connection/RNG로 기존 Growth → Gacha를
    실행한다. 원장 완료 후 준비 context를 해제한다. 이미 저장된 이벤트는
    변경하지 않는다. 기간 밖 발생 시각은 일일 이벤트 대상에서 제외한다.
    Session 미저장 또는 계획 시각/날짜 불일치는 RuntimeError를 발생시키며
    저장 예외는 외부 transaction 소유자에게 전파한다. 반환값은 None이다.

    필수 사용자는 실제 반환된 성공 결제를 원본 계획의 순번/내용에 대응시키고
    상품 master와 기존 환불 정책으로 적격성을 확인한다. 자연 발생 결제도 인정하며
    최초 적격 ID와 대응 순번을 보관한다. 상품별 조회는 각 확인 호출 안에서 재사용한다.
    취소/부적격 후보는 충족으로 표시하지 않는다. 기록된 ID는 owner commit 전
    잠정 상태다. 새 적격 결제에는 같은 Connection의 실제 지급 조회와 전용 RNG로
    필수 환불 요청 계획 한 건만 추가한다. 기존 RNG나 transaction 경계를 바꾸지 않고
    환불 INSERT/완료/회수는 수행하지 않는다. 같은 Connection의 Timeline을 한 건씩
    실행해 Payment 저장 직후 원본 누적 목록을 관찰한다. 종료 확인과 성공 집계는
    최종화 뒤 기존 위치에서 수행하며 관찰자 예외도 외부 사용자 transaction으로 전파한다.
    """
    session_id = session.session_id
    if session_id is None:
        raise RuntimeError("daily events require an inserted session")
    started_at, ended_at, _ = _analysis_session_timing(session)
    plan = state.event_plans.get(_analysis_session_started_date(session))

    if session.stage_records is None:
        raise RuntimeError("session timeline requires unconsumed saved Stage records")
    missions = [
        (mission_date, mission_plan)
        for mission_date, mission_plan in state.event_plans.items()
        if not mission_plan.mission_saved and mission_plan.mission_session is session
    ]
    missions.sort(key=lambda mission: mission[1].mission_completed_at)
    mission_events = []
    for mission_date, mission_plan in missions:
        completed_at = mission_plan.mission_completed_at
        if completed_at is None or not started_at <= completed_at < ended_at:
            raise RuntimeError("daily mission falls outside actual session time")
        if completed_at.astimezone(GAME_TIMEZONE).date() != mission_date:
            raise RuntimeError("daily mission completion has an incorrect date")
        if not _event_is_in_analysis_period(context, completed_at):
            raise RuntimeError("daily mission falls outside analysis period")
        mission_events.append(_analysis_mission_payload(context,mission_date,mission_plan))
    runtime = state.economic_runtime
    if runtime is not None and runtime.active_session is session and runtime.session_timeline_result is not None:
        timeline = runtime.session_timeline_result
        if mission_events or timeline.stage_records is not session.stage_records:
            raise RuntimeError("incremental Session final context or sealed Mission inputs changed")
    else:
        cursor = _create_analysis_timeline_cursor(
            connection=context.connection,
            stage_records=session.stage_records,
            prepared_payments=session.prepared_payments,
            mission_events=mission_events,
        )
        while cursor.phase is _AnalysisTimelinePhase.READY:
            payment = _advance_analysis_timeline_once(
                connection=context.connection, stage_records=session.stage_records, cursor=cursor,
            )
            if isinstance(payment, SavedTimelinePayment):
                _observe_saved_analysis_payment(context, state, session, payment, cursor.payments)
        timeline = _finalize_analysis_timeline(
            connection=context.connection, stage_records=session.stage_records, cursor=cursor,
        )
    for _ in timeline.payments:
        state.record_successful_payment()
    required_payment = _confirm_required_refund_payment(context, state, session, timeline.payments)
    if required_payment is not None:
        _plan_required_analysis_refund(context, state, required_payment)
    for saved in timeline.missions:
        state.event_plans[saved.planned.mission_date].mission_saved = True
    session.stage_records = None
    session.prepared_payments = ()

    # 원장 최종 상태 검증 뒤 성장하고, 다음 Session 지급이 들어오기 전에 비용을 판단한다.
    if (
        plan is not None
        and not plan.growth_processed
        and plan.growth_session is session
    ):
        if session.record["end_reason"] == "crash" or not _event_is_in_analysis_period(
            context, ended_at
        ):
            raise RuntimeError("invalid daily growth session")
        current_stage_id = result.updated_player_state.current_stage_id
        has_current_stage_loss = (
            current_stage_id not in result.updated_player_state.cleared_stage_ids
            and any(
                record["stage_id"] == current_stage_id and record["result"] == "loss"
                for record in result.stage_attempt_records
            )
        )
        generate_and_save_daily_growth_action_with_connection(
            connection=context.connection,
            user_id=context.user_profile.user_id,
            session_id=session_id,
            player_type=context.user_profile.player_type,
            has_current_stage_loss=has_current_stage_loss,
            occurred_at=ended_at,
            rng=context.rng,
            **({"is_long_stay": True} if ended_at.astimezone(GAME_TIMEZONE).date()
               in state.difficulty_long_stay_dates else {}),
        )
        plan.growth_processed = True

    if plan is not None and not plan.gacha_processed and plan.gacha_session is session:
        if session.record["end_reason"] == "crash" or not _event_is_in_analysis_period(
            context, ended_at
        ):
            raise RuntimeError("invalid gacha session")
        generate_and_save_gacha_pull_results_with_connection(
            connection=context.connection,
            user_id=context.user_profile.user_id,
            session_id=session_id,
            pulled_at=ended_at,
            banner_code=DEFAULT_GACHA_BANNER_CODE,
            player_type=context.user_profile.player_type,
            characters_by_id=context.characters_by_id,
            rng=context.rng,
        )
        plan.gacha_processed = True

    _try_analysis_diamond_gacha(context, state, session)
    _try_analysis_free_gacha(context, state, session)

    if runtime is not None and runtime.active_session is session:
        runtime.active_session = None
        runtime.stage_cursor = None
        runtime.timeline_cursor = None
        runtime.stage_storage = None
        runtime.session_timeline_result = None
        runtime.session_queue = ()
        runtime.mission_events.clear()
        runtime.mission_versions.clear()


def _run_daily_analysis_sessions(
    context: _AnalysisPeriodContext,
    state: _AnalysisPeriodState,
    processing_date: date,
    sessions: list[_PlannedAnalysisSession],
) -> None:
    """processing_date의 후보를 시작 시각순으로 실행하고 미저장 이벤트를 재계획한다.

    sessions 큐를 소모하며 Crash마다 context RNG로 행동을 결정한다. 자정 통과
    Mission은 실제 확정된 활동에만 다음 날짜 귀속을 만든다. 저장된 계획은 유지한다.
    후속 행동 처리 뒤 최초 Crash에서만 CS를 판정·저장하며 음성 판정도
    처리 완료로 기록한다. CS 예외는 사용자 전체 transaction으로 전파한다.
    DB 저장은 기존 participant에 맡기고 commit/rollback하지 않는다. 예외는
    호출자에게 전파하며 반환값은 None이다.
    직전 정상 Session의 원장/일일 행동/요청 저장이 끝난 뒤 같은 호출 안의 다음
    Session 최초 변경 전에만 제한된 환불 완료 증명을 시도한다. 미지원 근거는
    request-only 로그로 남기고 후보 시각/시도 상태를 보정하지 않는다.
    Session 경제와 종료 요청 경계 성공 뒤에만 실제 ID/종료 시각 snapshot을 기록한다.
    완성된 당일 큐의 첫 Session은 요청 저장 후·INSERT 전에 별도의 날짜 간
    발생원/원장 검사를 거친다. 전날 정상 종료부터 다음 날 첫 시작까지의 엄격한
    열린 구간만 지원하며 같은 날짜 경로의 검증·호출 순서는 유지한다.
    """
    _refresh_daily_event_plan(context, state, processing_date, sessions)
    previous_session: Optional[_PlannedAnalysisSession] = None
    while sessions:
        session = sessions.pop(0)
        _run_due_analysis_refund_requests(context, state, cast(datetime, session.record["started_at"]))
        completed = state.last_completed_session
        if state.refund_plans and (session.reconnect_crash_event_id is not None
                or (completed is not None and completed.reconnect_crash_event_id is not None)):
            completion_result = _run_analysis_reconnection_refund_completion(context, state, [session] + sessions)
            if completion_result not in ("completed", "insufficient_resources", "skipped_no_plan",
                                         "skipped_no_candidate", "skipped_already_attempted"):
                logging.getLogger(__name__).warning(
                    "Analysis reconnection refund completion remains request-only: user_id=%s reason=%s",
                    context.user_profile.user_id, completion_result,
                )
        if previous_session is None and state.refund_plans:
            # 아직 당일 Session을 실행하지 않았다. pop한 첫 항목을 합치면 owner가
            # 생성·병합·정렬한 전체 큐이며 초기 Mission/Daily 갱신도 완료된 상태다.
            completion_result = _run_analysis_cross_day_refund_completion(
                context, state, processing_date, [session] + sessions,
            )
            if completion_result not in (
                "completed", "insufficient_resources", "skipped_no_plan",
                "skipped_no_candidate", "skipped_already_attempted",
            ):
                logging.getLogger(__name__).warning(
                    "Analysis cross-day refund completion remains request-only: user_id=%s reason=%s",
                    context.user_profile.user_id, completion_result,
                )
        if previous_session is not None and state.refund_plans:
            completion_result = _run_analysis_refund_completion_between_sessions(
                context, state, previous_session, [session] + sessions,
            )
            if completion_result.startswith("request_only_"):
                logging.getLogger(__name__).warning(
                    "Analysis refund completion remains request-only: user_id=%s reason=%s",
                    context.user_profile.user_id, completion_result,
                )
        if state.refund_plans:
            began, ended, _ = _analysis_session_timing(session)
            candidates = [p for p in _analysis_refund_candidates(state, ended)
                          if began < cast(datetime, p.prepared_request.completion_candidate_at) < ended]
            if candidates:
                reason = (_prepare_analysis_session_economy(context, state, session, [session] + sessions)
                    if len(state.refund_plans) == 1 else _prepare_analysis_session_economy(
                        context, state, session, [session] + sessions, plan=candidates[0]))
                if reason is not None:
                    logging.getLogger(__name__).warning(
                        "Analysis session refund completion remains request-only: user_id=%s reason=%s",
                        context.user_profile.user_id, reason,
                    )
        if state.request_frontier_active and len(state.refund_plans) > 1:
            _close_analysis_elapsed_refund_candidates(context, state, cast(datetime, session.record["started_at"]))
            _run_due_analysis_refund_requests(context, state, cast(datetime, session.record["started_at"]))
        _arm_analysis_causal_session(context, state, session, [session] + sessions)
        result, crash_event_id = _execute_analysis_session(context, state, session)
        if crash_event_id is not None:
            if state.pending_crash_effects is None:
                state.pending_crash_effects = (crash_event_id, cast(datetime, session.record["ended_at"]))
            _apply_post_crash_behavior(
                context,
                state,
                session,
                crash_event_id,
                processing_date,
                sessions,
            )

            if not state.crash_cs_ticket_checked:
                crash_attempt_index = result.crash_attempt_index

                if crash_attempt_index is None:
                    raise RuntimeError(
                        "crash_event_id exists but crash_attempt_index is None"
                    )

                crash_attempt_record = result.stage_attempt_records[crash_attempt_index]
                related_stage_id = cast(int, crash_attempt_record["stage_id"])
                parameter_config = cast(
                    dict[str, object],
                    context.incident_rule["parameter_config"],
                )

                cs_ticket_probability = float(parameter_config["cs_ticket_probability"])
                crashed_at = cast(datetime, session.record["ended_at"])

                generate_and_save_crash_cs_ticket_with_connection(
                    connection=context.connection,
                    user_id=context.user_profile.user_id,
                    crash_event_id=crash_event_id,
                    related_stage_id=related_stage_id,
                    crashed_at=crashed_at,
                    cs_ticket_probability=cs_ticket_probability,
                    rng=context.rng,
                )

                state.crash_cs_ticket_checked = True

        _refresh_daily_event_plan(context, state, processing_date, [session] + sessions)
        actual_dates = group_session_records_by_date(
            session_list=[(cast(int, session.session_id), session.record)],
            start_date=context.start_date,
            end_date=context.end_date,
        )
        for mission_date in sorted(actual_dates):
            if mission_date == processing_date:
                continue
            existing_plan = state.event_plans.get(mission_date)
            if existing_plan is not None and existing_plan.mission_planned_at is not None:
                # A2: 기존 계획의 생존만 확인한다. Crash 취소 후에는 현재 위치보다
                # 미래인 미실행 활동으로만 재계획하며 참여 여부를 다시 뽑지 않는다.
                _refresh_daily_event_plan(context, state, mission_date, [session]+sessions)
                continue
            if existing_plan is None or existing_plan.mission_reward_ticket is None:
                # A2 incrementally entered dates must already have their plan.
                # A genuinely deferred Stage has no battle/Crash; its unchanged
                # scheduled activity can be planned without consulting future Crash.
                if crash_event_id is not None and _mission_session_time_range(session, mission_date) is not None:
                    raise RuntimeError("causal midnight Mission requires its activity-entry plan")
                entry = datetime.combine(mission_date, time.min, tzinfo=GAME_TIMEZONE)
                plan = state.event_plans.setdefault(mission_date, _DailyAnalysisEventPlan())
                _refresh_daily_mission_plan(context, plan, mission_date, [session], True, not_before=entry)
        if crash_event_id is not None:
            _resolve_analysis_crash_sources(context, state, session, crash_event_id, sessions)
        _save_analysis_session_events(context, state, session, result)
        _resolve_analysis_mission_exit(context,state,session)
        if state.request_frontier_active and len(state.refund_plans) > 1:
            _close_analysis_elapsed_refund_candidates(context, state, cast(datetime, session.record["ended_at"]))
        _run_due_analysis_refund_requests(context, state, cast(datetime, session.record["ended_at"]))
        if (
            context.required_refund_available_from is not None
            and state.required_refund_session_id is None
            and _has_required_refund_session_opportunity(context, session)
        ):
            state.required_refund_session_id = session.session_id

        # Stage 기록 완료 시각과 구별한다. 아래 대입 전 실패는 이전 증거를 보존한다.
        completed_session_id = session.session_id
        completed_at = session.record["ended_at"]
        if (
            isinstance(completed_session_id, bool)
            or not isinstance(completed_session_id, int)
            or completed_session_id <= 0
        ):
            raise RuntimeError("session economy completion requires a saved positive session ID")
        if not isinstance(completed_at, datetime) or completed_at.utcoffset() is None:
            raise ValueError("session economy completion requires a timezone-aware ended_at")
        completed_at = completed_at.astimezone(GAME_TIMEZONE)
        previous_economy = state.last_completed_session_economy
        if previous_economy is not None:
            previous_completed_at = previous_economy[1]
            if (
                completed_at.replace(tzinfo=None) - previous_completed_at.replace(tzinfo=None)
                < completed_at.utcoffset() - previous_completed_at.utcoffset()
            ):
                raise RuntimeError("session economy completion boundary must not move backwards")
        state.last_completed_session_economy = (completed_session_id, completed_at)
        state.last_completed_session = session
        previous_session = session


def _analysis_period_bounds(context: _AnalysisPeriodContext) -> tuple[datetime, datetime]:
    return (datetime.combine(context.end_date, time.max, tzinfo=GAME_TIMEZONE),
            datetime.combine(context.end_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE))


def _assert_analysis_period_barrier(context: _AnalysisPeriodContext, state: _AnalysisPeriodState) -> _AnalysisPeriodBarrier:
    barrier = state.period_barrier
    if (barrier is None or barrier.connection is not context.connection
            or barrier.transaction is not context.connection.get_transaction()
            or not context.connection.in_transaction()):
        raise RuntimeError("E1 barrier requires its original live owner transaction")
    if barrier.phase == "failed":
        raise RuntimeError("failed E1 barrier cannot resume")
    if barrier.phase == "passed" and barrier.mission_versions != {day: plan.mission_revision for day, plan in state.event_plans.items()}:
        barrier.phase = "failed"
        raise RuntimeError("E1 sealed Mission inputs changed after the period barrier")
    return barrier


def _check_analysis_period_end_sources(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
    active: Optional[_AnalysisEconomicRuntime] = None,
) -> Optional[str]:
    """Generation EOF plus actual resolved actors proves only the observation prefix.

    A returned/consumed queue alone is not proof. A crossing fixed battle or a
    prepared future start proves no new Stage/Crash source before H. Pending
    direct reconnects may remain, but must start at/after H and have resolved
    parents. Versions and actual wallet/ledger are checked by the caller.
    """
    barrier = state.period_barrier
    if barrier is None or barrier.generated_through != context.end_date:
        return "e1_generation_not_closed"
    q, h = _analysis_period_bounds(context)
    if not barrier.extra_session_closed:
        session = active.active_session if active is not None else None
        if (session is None or state.required_payment_id is None
                or not _has_required_refund_session_opportunity(context, session)):
            return "e1_additional_session_unresolved"
    if state.pending_crash_effects is not None:
        return "e1_crash_followups_unresolved"
    for queued in barrier.final_initial_queue:
        if queued.session_id is None and (active is None or queued is not active.active_session):
            began = cast(datetime, queued.record["started_at"])
            cancelled = (began.astimezone(GAME_TIMEZONE).date() in state.stopped_dates
                         and state.last_resolved_crash_at is not None and began >= state.last_resolved_crash_at)
            if not cancelled:
                return "e1_session_queue_open"
    for day, queue in state.pending_reconnections.items():
        for reconnect in queue:
            began, ended, _ = _analysis_session_timing(reconnect)
            if (began.utcoffset() is None or ended.utcoffset() is None or began >= ended
                    or began.astimezone(GAME_TIMEZONE).date() != day
                    or reconnect.reconnect_crash_event_id is None or reconnect.session_id is not None
                    or state.last_resolved_crash_at is None or reconnect is not state.resolved_reconnection):
                return "e1_reconnection_unresolved"
            if began < h:
                return "e1_pending_in_period_reconnection"
    if state.actual_session_timings:
        previous = state.last_completed_session
        if (previous is None or state.last_completed_session_economy != (
                previous.session_id, previous.record["ended_at"])
                or state.last_session_ended_at != previous.record["ended_at"]
                or state.actual_session_timings[-1] != _analysis_session_timing(previous)
                or previous.stage_records is not None or previous.prepared_payments):
            return "e1_economy_snapshot_mismatch"
    intervals = [(a, b) for a, b, _ in state.actual_session_timings]
    if any(a >= h for a, _ in intervals):
        return "e1_future_session_already_executed"
    if active is None:
        if not barrier.final_runner_returned or barrier.drained_through != context.end_date:
            return "e1_runner_not_closed"
        if state.economic_runtime is not None and state.economic_runtime.active_session is not None:
            return "e1_active_session_unresolved"
    else:
        session, stage, timeline = active.active_session, active.stage_cursor, active.timeline_cursor
        if (session is None or stage is None or timeline is None or active is not state.economic_runtime
                or barrier.drained_through != (context.end_date - timedelta(days=1) if context.start_date < context.end_date else None)):
            return "e1_active_prefix_unconfirmed"
        for queued in active.session_queue:
            if queued is not session and queued.session_id is None:
                if cast(datetime, queued.record["started_at"]) < h:
                    return "e1_session_queue_open"
                if queued.reconnect_crash_event_id is None:
                    return "e1_outside_normal_session"
        step = stage.pending_attempt
        if stage.phase is _StageSessionPhase.STARTED and step is not None:
            if not step.attempt_record["attempted_at"] <= q < h <= step.attempt_record["ended_at"]:
                return "e1_stage_prefix_unconfirmed"
        elif stage.phase is _StageSessionPhase.PREPARED and step is not None:
            if step.attempt_record["attempted_at"] < h:
                return "e1_stage_prefix_unconfirmed"
        elif not (stage.phase in (_StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED)
                  and stage.result.crash_attempt_index is None):
            return "e1_stage_prefix_unconfirmed"
        intervals.append((cast(datetime, session.record["started_at"]), h))
    expected_dates = {context.start_date + timedelta(days=i) for i in range((context.end_date-context.start_date).days+1)}
    if set(state.event_plans) != expected_dates:
        return "e1_calendar_input_unconfirmed"
    for day, daily in state.event_plans.items():
        start = datetime.combine(day, time.min, tzinfo=GAME_TIMEZONE)
        end = start + timedelta(days=1)
        activity = any(min(b, end)-max(a, start) >= timedelta(seconds=1) for a, b in intervals)
        if not daily.mission_saved and daily.mission_reward_ticket != 0:
            closed_absence = (daily.mission_session is None and daily.mission_completed_at is None
                and (not activity and daily.mission_reward_ticket is None
                     or daily.mission_known_before is not None and daily.mission_known_before >= end))
            active_plan = (active is not None and daily.mission_session is active.active_session
                and isinstance(daily.mission_completed_at, datetime) and daily.mission_completed_at.utcoffset() is not None
                and start <= daily.mission_completed_at < min(end, h)
                and isinstance(daily.mission_reward_ticket, int) and daily.mission_reward_ticket > 0)
            if not closed_absence and not active_plan:
                return "e1_mission_source_unresolved"
        for target, processed in ((daily.growth_session, daily.growth_processed), (daily.gacha_session, daily.gacha_processed)):
            if target is not None and not processed:
                return "e1_daily_source_unresolved"
            # A targetless plan after the real final runner returned is closed:
            # refresh_daily_event_plan only chooses eligible pending Sessions.
            # An active crossing Session has no in-period Daily end target; its
            # remaining in-period Session queue was rejected above.
    return None


def _check_analysis_period_ledger_frontier(context: _AnalysisPeriodContext) -> dict[str, datetime]:
    """The real wallet frontier, never the Session completion snapshot."""
    _, h = _analysis_period_bounds(context)
    latest = fetch_latest_timeline_resource_times(context.connection, context.user_profile.user_id,
        ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"])
    if any(at >= h for at in latest.values()):
        raise RuntimeError("E1 period-outside ledger exists before the period barrier")
    return latest


def _drain_analysis_period_refunds(context: _AnalysisPeriodContext, state: _AnalysisPeriodState) -> None:
    """A proved EOF closes quiet dates/resolved Crash gaps without inventing a Session.

    Existing in-Session/four gap adapters run first. Never backfill an unhandled
    candidate inside an already calculated Session or adopt an equal-time row.
    Eligible final gap groups reuse the common Runtime, D2 receipts and Service.
    """
    barrier = _assert_analysis_period_barrier(context, state)
    if barrier.phase != "draining":
        raise RuntimeError("E1 refund prefix requires proved owner EOF")
    q, h = _analysis_period_bounds(context)
    candidates = _analysis_refund_candidates(state, q)
    if not candidates:
        return
    runtime = state.economic_runtime
    if runtime is None:
        runtime = _AnalysisEconomicRuntime(context.connection, context.user_profile.user_id)
        state.economic_runtime = runtime
    end = max((b for _, b, _ in state.actual_session_timings), default=datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE))
    for plan in candidates:
        if cast(datetime, plan.prepared_request.completion_candidate_at) <= end:
            runtime.blocked_completion_sequences[plan.plan_sequence] = "request_only_e1_elapsed_session"
    def validate(plan):
        reason = _check_analysis_indexed_refund_source(context, state, plan)
        if reason is not None:
            return reason
        if plan.prepared_request.review_status != "approved":
            return "request_only_not_approved"
        return None
    _run_analysis_gap_candidates(context, state, end, h, "period_tail", validate)
    # No retry for a closed but unsupported final candidate; preserve attempt flags.
    for plan in _analysis_refund_candidates(state, q):
        runtime.blocked_completion_sequences[plan.plan_sequence] = "request_only_e1_unproven_candidate"


def _pass_analysis_period_barrier(
    context: _AnalysisPeriodContext, state: _AnalysisPeriodState,
    active: Optional[_AnalysisEconomicRuntime] = None,
) -> None:
    """Close Q inclusively before any economic event at/after H is executed."""
    barrier = _assert_analysis_period_barrier(context, state)
    if barrier.phase == "passed":
        return
    if barrier.phase == "draining":
        raise RuntimeError("E1 period barrier cannot be reentered")
    q, h = _analysis_period_bounds(context)
    try:
        reason = _check_analysis_period_end_sources(context, state, active)
        if reason is not None:
            raise RuntimeError(reason)
        barrier.phase = "draining"
        barrier.mission_versions = {day: plan.mission_revision for day, plan in state.event_plans.items()}
        candidates = _analysis_refund_candidates(state, q)
        last = state.last_completed_session
        extended_tail = (last is not None and (
            cast(datetime, last.record["ended_at"]).astimezone(GAME_TIMEZONE).date() < context.end_date
            or bool(state.stopped_dates) or any(state.pending_reconnections.values())))
        elapsed_end = max((b for _, b, _ in state.actual_session_timings), default=datetime.combine(context.start_date, time.min, tzinfo=GAME_TIMEZONE))
        gap_candidates = [p for p in candidates if p.prepared_request.completion_candidate_at > elapsed_end]
        verify_ledger = (active is not None or bool(gap_candidates) and extended_tail
                         or any(state.pending_reconnections.values()) or elapsed_end >= h)
        if verify_ledger:
            _check_analysis_period_ledger_frontier(context)
        if active is not None:
            _publish_analysis_causal_prefix(context, state, active, q, guaranteed_end=h)
            timeline = cast(_AnalysisTimelineCursor, active.timeline_cursor)
            if timeline.phase is _AnalysisTimelinePhase.READY and timeline.plan.events[timeline.next_event_index][0] <= q:
                raise RuntimeError("e1_timeline_prefix_not_drained")
            if active.position.known_before is None or active.position.known_before <= q:
                raise RuntimeError("e1_source_prefix_not_closed")
            if active.same_time_batch is not None and not active.same_time_batch.finished and active.same_time_batch.occurred_at <= q:
                raise RuntimeError("e1_d2_batch_not_closed")
            storage = cast(_IncrementalStageRecordsCursor, active.stage_storage)
            actual = dict(context.connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid AND resource_type IN ('gold','growth_material','stamina')"), dict(uid=context.user_profile.user_id)).all())
            player = storage.cursor.result.updated_player_state
            if actual != {"gold": player.current_gold, "growth_material": player.current_growth_material, "stamina": player.current_stamina}:
                raise RuntimeError("e1_stage_wallet_prefix_mismatch")
        elif extended_tail and gap_candidates:
            _drain_analysis_period_refunds(context, state)
        if active is not None or extended_tail and gap_candidates:
            _run_due_analysis_refund_requests(context, state, q)
        if context.required_refund_source is not None:
            current = active.active_session if active is not None else None
            if state.required_refund_session_id is None and (current is None or not _has_required_refund_session_opportunity(context, current)):
                raise RuntimeError("required refund session was not actually executed")
            if state.required_payment_id is None or state.required_refund_id is None:
                raise RuntimeError("E1 required refund payment/request was not actually saved")
        if any(not plan.mission_saved and plan.mission_reward_ticket not in (None, 0) and plan.mission_completed_at is not None
               for plan in state.event_plans.values()):
            raise RuntimeError("e1_mission_prefix_not_drained")
        if barrier.mission_versions != {day: plan.mission_revision for day, plan in state.event_plans.items()}:
            raise RuntimeError("e1_mission_revision_changed")
        if verify_ledger:
            _check_analysis_period_ledger_frontier(context)
        barrier.extra_session_closed = True
        barrier.phase = "passed"
    except Exception as error:
        barrier.phase = "failed"
        barrier.reason = str(error)
        runtime = state.economic_runtime
        if runtime is not None:
            runtime.phase = "failed"
            if runtime.stage_storage is not None:
                _fail_incremental_stage_storage(runtime.stage_storage)
        raise


def generate_and_save_user_analysis_period(
    user_profile: SessionUserProfile,
    start_date: date,
    end_date: date,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    characters_by_id: dict[int, CharacterConfig],
    game_versions: list[GameVersion],
    required_refund_source: Optional[str] = None,
    mission_policy_enabled: bool = True,
) -> None:
    """한 사용자의 분석 기간을 날짜별로 실행해 실제 접속과 Crash 후속 행동을 저장한다.

    주요 행동은 user_profile.random_seed의 RNG 하나를 공유한다. 신규 Mission
    결과·추가 보상은 별도의 결정적 RNG를 쓴다. engine.begin() transaction 하나를
    모든 날짜와 participant에 공유한다. 사건 설정 검증 후 같은 Connection으로
    원본 payer_profile을 한 번 조회한다. 양 끝 날짜를 포함한 일수로 기간별
    결제 상한을 한 번 초기화한다. 7일은 기존 추첨과 RNG 상태를 보존하며
    그 외 기간은 7일 추첨값에 일수/7을 곱해 확률적으로 정수화한다.
    non_payer는 모든 기간에서 RNG 미소비 0회다. 실제 결제는 이번 owner에서
    성공 저장한 횟수만 집계하며 과거 Historical Snapshot 결제는 소비하지 않는다.

    같은 transaction에서 1-4 난이도 사건도 한 번 조회하여 Stage 준비로 전달한다.
    실제 전투 시작 시각의 기존 권장 전투력·공격력 승률 보정은 유지하고 master는
    수정하지 않는다. 사건 A의 실제 패배 종료에서 행동·익일 감점·최초 두 번째
    대상 패배 CS를 연결한다. CS는 별도 결정 스트림이며 전투 RNG를 소비하지 않는다.

    하루치 일반 Session을 메모리에 생성하고 실행 직전에만 개별 INSERT한다.
    RNG 소비는 지원되는 기간의 유료 성향 목표 추첨, 날짜별 로그인/후보 생성,
    Mission 및 독립 Growth/Gacha 대상 계획, 각 Session의 결제 계획/상품 준비,
    Stage와 Crash 후속 행동/재접속, 최초 Crash의 CS 판정·생성, 기존 일일
    Growth/Gacha 순서에 따른다. Mission 계획의 RNG 시점은 그대로이며 저장은
    RNG 없는 통합 원장으로 옮긴다. 비과금 경로는 추가 RNG/상품 조회가 없다.
    Crash로 취소된 일반 후보는 저장하지 않으며
    저장된 이벤트는 재추첨하지 않는다.

    CS는 한 owner 호출의 최초 Crash에서 한 번만 판정하며 음성 결과도
    재판정하지 않는다. 실제 Crash Event/Stage/종료 시각과 사건 설정 확률을
    전달한다. 재실행 시의 사용자 전체 이력에 대한 중복 방지는 수행하지 않는다.

    Crash 감점은 실제 Crash 다음 날에만 적용하고 같은 날짜 결과의 최솟값을
    사용한다. 분석 기간 밖에는 Crash와 직접 연결된 재접속만 실행하며 일일
    Mission/Growth/Gacha 기간은 확장하지 않는다. 재접속 시작의 날짜별 최초
    Recovery는 기존 규칙대로 실행한다. DB/commit 예외가 전파되면 해당 사용자의
    전체 변경을 rollback한다. RNG 상태는 rollback으로 복구하지 않는다.

    required_refund_source가 있으면 실제 구매 가능 Session을 추적한다. 7일의 일반
    실행 후에도 없을 때만 마지막 날의 남은 시간에 한 건을 추가하고 같은 경로로
    실행한다. Crash 접속 제한·일일 상한·시간·버전 충돌은 기존 기록을 바꾸지 않고
    오류로 전파한다. payment_error/balance_complaint만 허용하며 실제 조회한
    payer_profile로 자격을 검증한다. 전체 실행 후 실제 적격 저장 결제 ID가 없으면
    transaction 종료 전에 RuntimeError를 발생시켜 사용자 전체 변경을 rollback한다.
    ID는 commit 전 내부 잠정 상태이며 외부에 반환하지 않는다. None인 기존 호출에는
    추가 추첨이나 조회가 없다.

    환불 요청은 Session 시작 전/경제 저장 후와 무접속일을 포함한 날짜 종료에 처리한다.
    Session 저장 후 생성된 과거 시각 요청도 원본 시각 그대로 저장한다. 요청 검증은
    지급 원장과 예약액만 사용하며 잔액을 변경하지 않는다. 마지막 날 fallback 뒤에도
    기간 끝까지 처리하고 실제 필수 요청 ID가 없으면 commit 전에 사용자 전체를 거부한다.
    기존 정상 Session 구간, 기간 말미, 증명된 연속 빈 날짜와 확정된 재접속 전후에는
    공통 조정기로 완료·회수를 실행한다. Session 내부는 추첨된 전투 prefix에 한정한다.
    그 외 후보는 요청-only이며 시각을 보정하거나 재시도하지 않는다.

    Args:
        user_profile: 사용자 ID·플랫폼·성향·기본 로그인 확률·seed.
        start_date: 일반 Session/일일 이벤트를 생성할 첫 KST 날짜(포함).
        end_date: 일반 Session/일일 이벤트를 생성할 마지막 KST 날짜(포함).
        stage_configs_by_id: Stage ID별 master 설정.
        required_exp_by_level: 계정 레벨별 누적 필요 경험치.
        characters_by_id: 캐릭터 ID별 master 설정.
        game_versions: 접속 시작 시각에 적용할 플랫폼별 production 버전.
        required_refund_source: 선택된 필수 대상자의 payment_error/balance_complaint 또는 None.
        mission_policy_enabled: 기본 True는 승인된 전체 Mission 정책. False는 기존
            소환권 전용 API의 회귀 대조용이며 실제 Batch는 기본값을 사용한다.

    Returns:
        None. 생성된 데이터는 사용자별 transaction으로 저장한다.

    Raises:
        ValueError: 날짜/필수 환불 경로·자격/사건 설정/하위 생성 입력이 유효하지 않은 경우.
        KeyError: 필요한 사건 parameter_config 키가 누락된 경우.
        RuntimeError: Session/Crash/이벤트 시각 또는 저장 ID 정합성이 잘못되거나,
            필수 환불용 적격 결제가 실제 저장되지 않은 경우.
        SQLAlchemyError: 조회·저장 또는 지연 제약조건의 commit 검증이 실패한 경우.
    """
    if end_date < start_date:
        raise ValueError("start_date must not be later than end_date")
    if required_refund_source is not None and required_refund_source not in (
        "payment_error", "balance_complaint",
    ):
        raise ValueError(f"Unsupported required_refund_source: {required_refund_source}")

    required_refund_available_from = (
        _resolve_required_refund_session_available_from(required_refund_source, start_date, end_date)
        if required_refund_source is not None else None
    )
    rng = random.Random(user_profile.random_seed)
    state = _AnalysisPeriodState()
    state.request_frontier_active = True
    with engine.begin() as connection:
        incident_rule = fetch_crash_incident_rule(connection, "ios_stage_1_3_crash")
        behavior_probabilities, penalties = _read_post_crash_parameters(incident_rule)
        # 기존 repository는 이름과 달리 incident_code로 임의 사건 행을 SELECT한다.
        difficulty_incident_rule = fetch_crash_incident_rule(connection, "stage_1_4_difficulty_spike")
        balance_incident_rule = fetch_crash_incident_rule(connection, "adena_balance_issue")
        state.payer_profile = fetch_user_payer_profile_with_connection(
            connection=connection,
            user_id=user_profile.user_id,
        )
        if required_refund_source is not None and (
            state.payer_profile not in {"low", "middle", "high"}
            or (required_refund_source == "balance_complaint" and state.payer_profile not in {"middle", "high"})
        ):
            raise ValueError("payer_profile is not eligible for the required refund source")
        state.target_payment_count = determine_period_payment_budget(
            payer_profile=state.payer_profile,
            day_count=(end_date - start_date).days + 1,
            rng=rng,
        )
        context = _AnalysisPeriodContext(
            connection=connection,
            user_profile=user_profile,
            start_date=start_date,
            end_date=end_date,
            stage_configs_by_id=stage_configs_by_id,
            required_exp_by_level=required_exp_by_level,
            characters_by_id=characters_by_id,
            game_versions=game_versions,
            incident_rule=incident_rule,
            behavior_probabilities=behavior_probabilities,
            next_day_login_penalty_pp=penalties,
            rng=rng,
            difficulty_incident_rule=difficulty_incident_rule,
            balance_incident_rule=balance_incident_rule,
            mission_policy_enabled=mission_policy_enabled,
            signup_at=fetch_user_signup_at(connection,user_profile.user_id),
            **({"required_refund_available_from": required_refund_available_from,
                "required_refund_source": required_refund_source}
               if required_refund_available_from is not None else {}),
        )
        state.period_barrier = _AnalysisPeriodBarrier(connection, connection.get_transaction())
        processing_date = start_date
        while processing_date <= end_date:
            sessions = state.pending_reconnections.pop(processing_date, [])
            if processing_date <= end_date:
                sessions.extend(
                    _generate_daily_analysis_sessions(
                        context,
                        state,
                        processing_date,
                        sessions,
                    )
                )
            sessions.sort(key=lambda candidate: candidate.record["started_at"])
            initial_session_queue = tuple(sessions)
            state.period_barrier.generated_through = processing_date
            if processing_date == end_date:
                state.period_barrier.final_initial_queue = initial_session_queue
                state.period_barrier.extra_session_closed = (
                    required_refund_available_from is None or state.required_refund_session_id is not None)
            if initial_session_queue:
                state.no_login_day_closure = None
            _run_daily_analysis_sessions(context, state, processing_date, sessions)
            if (
                processing_date == end_date
                and required_refund_available_from is not None
                and state.required_refund_session_id is None
            ):
                required_session = _build_required_refund_session(context, state)
                state.period_barrier.extra_session_closed = True
                _run_daily_analysis_sessions(context, state, processing_date, [required_session])
            if processing_date == end_date:
                state.period_barrier.extra_session_closed = True
                state.period_barrier.final_runner_returned = True
            _close_analysis_natural_mission_sources(context,state,processing_date)
            if processing_date <= end_date:
                _run_due_analysis_refund_requests(
                    context, state, datetime.combine(processing_date, time.max, tzinfo=GAME_TIMEZONE),
                )
            if (
                start_date < processing_date < end_date
                and not initial_session_queue and state.refund_plans
            ):
                completion_result = _run_analysis_no_login_day_refund_completion(
                    context, state, processing_date, initial_session_queue,
                )
                if completion_result not in (
                    "completed", "insufficient_resources", "skipped_no_plan",
                    "skipped_no_candidate", "skipped_already_attempted",
                ):
                    logging.getLogger(__name__).warning(
                        "Analysis no-login-day refund completion remains request-only: user_id=%s reason=%s",
                        user_profile.user_id, completion_result,
                    )
            if state.request_frontier_active and len(state.refund_plans) > 1 and processing_date <= end_date:
                cutoff = datetime.combine(processing_date, time.max, tzinfo=GAME_TIMEZONE)
                # An active final-day tail is still eligible at period finalization below.
                if processing_date < end_date:
                    _close_analysis_elapsed_refund_candidates(context, state, cutoff)
                    _run_due_analysis_refund_requests(context, state, cutoff)
            if start_date < processing_date < end_date and not initial_session_queue:
                # 이 위치 이전에 원본 전체 큐, runner 성공, 날짜 요청 마감이 모두 확인됐다.
                # 후보가 아직 도래하지 않아도 발생원 종료 증거는 다음 빈 날짜로 이어간다.
                reason = _check_analysis_no_login_day_activity_sources(
                    context, state, processing_date, initial_session_queue,
                )
                state.no_login_day_closure = (_AnalysisNoLoginDayClosure(
                    processing_date, cast(tuple[int, datetime], state.last_completed_session_economy),
                    len(state.actual_session_timings),
                ) if reason is None else None)
            state.period_barrier.drained_through = processing_date
            processing_date += timedelta(days=1)

        _run_due_analysis_refund_requests(
            context, state, datetime.combine(end_date, time.max, tzinfo=GAME_TIMEZONE),
        )
        if required_refund_available_from is not None and state.required_refund_session_id is None:
            raise RuntimeError("required refund session was not actually executed")
        if required_refund_source is not None and state.required_payment_id is None:
            raise RuntimeError(
                "required refund payment was not saved: "
                f"user_id={user_profile.user_id}, refund_source={required_refund_source}"
            )
        if len(state.refund_plans) <= 1 and required_refund_source is not None and state.required_refund_id is None:
            raise RuntimeError(
                "required refund request was not saved: "
                f"user_id={user_profile.user_id}, refund_source={required_refund_source}"
            )

        if state.refund_plans:
            completion_result = _run_analysis_period_tail_refund_completion(context, state, processing_date)
            if completion_result not in (
                "completed", "insufficient_resources", "skipped_no_plan",
                "skipped_no_candidate", "skipped_already_attempted",
            ):
                logging.getLogger(__name__).warning(
                    "Analysis period-tail refund completion remains request-only: user_id=%s reason=%s",
                    user_profile.user_id, completion_result,
                )

        _pass_analysis_period_barrier(context, state)

        if state.request_frontier_active and len(state.refund_plans) > 1:
            cutoff = datetime.combine(end_date, time.max, tzinfo=GAME_TIMEZONE)
            _close_analysis_elapsed_refund_candidates(context, state, cutoff)
            _run_due_analysis_refund_requests(context, state, cutoff)

        if required_refund_source is not None and state.required_refund_id is None:
            raise RuntimeError(
                "required refund request was not saved: "
                f"user_id={user_profile.user_id}, refund_source={required_refund_source}"
            )
        # Direct reconnects retain their original generation/RNG contract, but no
        # INSERT, Recovery or Stage preparation may precede the observation EOF.
        while state.pending_reconnections:
            _assert_analysis_period_barrier(context, state)
            processing_date = min(state.pending_reconnections)
            sessions = state.pending_reconnections.pop(processing_date)
            sessions.sort(key=lambda candidate: candidate.record["started_at"])
            if processing_date <= end_date:
                raise RuntimeError("E1 in-period reconnection remained after period closure")
            _run_daily_analysis_sessions(context, state, processing_date, sessions)
            _assert_analysis_period_barrier(context, state)

        sync_user_last_login_with_connection(connection, user_profile.user_id)


def generate_and_save_analysis_batch(
    users: Sequence[GeneratedUser],
    batch_seed: int,
    start_date: date = ANALYSIS_START.date(),
    end_date: Optional[date] = None,
) -> dict[str, tuple[int, int]]:
    """초기 bootstrap을 마친 사용자들의 연속 기간 owner를 실행하고 commit 후 결제를 확인한다.

    generate_initial_data()가 반환한 GeneratedUser 목록을 입력 순서대로 실행한다.
    기본 기간은 ANALYSIS_START부터 7일이며 명시한 기간은 양 끝 날짜를 포함한다.
    역전 기간은 DB/RNG 전에 거부하고 bootstrap 경계와 필수 상품 출시를 검증한다.
    실제 Session·상품·버전·환불 요청 기회의 부재는 기존 owner의 오류로 전파한다.
    DB 프로필/초기 진행 상태가 입력과 일치하고 초기 재화/캐릭터가 있는지 먼저 검사한다.
    bootstrap 이후 Session 또는 초기 잔액 외 활동이 있으면 중복 생성 위험으로 거부한다.
    같은 Bootstrap 경계의 성공 Historical Snapshot 결제는 허용하지만 일반 Payment,
    유효하지 않은 과거 상태/시각, 환불 연결 및 실제 지급 원장은 계속 거부한다.
    유효 보유 캐릭터가 1~2명이면 owner의 Stage 보류 정책으로 실행할 수 있다.
    인원수와 무관하게 가입/출시/초기 기준 시각과 소유 정보를 검증하며 0명은 거부한다.
    과거 전투가 있으면 최초 전투 전 유효한 3명이 필요하고, 실제 과거 파티도
    전투 시점에 소유한 3명이어야 한다. 정상 과거 전투의 존재 자체는 오류가 아니다.

    별도 Random(batch_seed)는 전체 연속 기간의 필수 대상자 두 명 선정에만 사용한다.
    payment_error와 balance_complaint 각 한 건을 요구하며 주간 단위로 반복하지 않는다.
    master는 한 번씩 조회하고 일반 owner에는 required_refund_source 인자를 전달하지 않는다. 기존 owner의
    Crash CS 처리를 유지하고 필수 owner는 환불 요청까지 저장하며 새 CS는 추가하지 않는다. 모든 owner가 정상
    종료한 뒤 새 Connection에서 실제 Payment/Product/프로필을 조회해 성공을 판정한다.

    별도 읽기/잠금 transaction의 PostgreSQL advisory xact lock으로 이 Batch 함수끼리의
    동시 실행을 거부한다. 사용자별 transaction은 독립적으로 commit되며 전체 원자성,
    영속 실행 기록, 자동 재개 및 멱등성은 제공하지 않는다. 직접 owner 호출/외부 writer는
    이 잠금을 따르지 않으므로 동시에 실행하면 안 된다. 실패 시 확인된 commit 사용자와
    실패/commit 불명 사용자, 실패 단계를 RuntimeError에 포함하고 원 예외를 연결한다.
    이전 commit을 취소하거나 재시도하지 않는다. commit 응답 손실도 DB 수동 확인 대상이다.

    Returns:
        환불 경로별 (user_id, 실제 commit된 적격 payment_id). 모든 검증 뒤에만 반환한다.

    Raises:
        ValueError: 인원/ID/seed/기간·bootstrap 경계·필수 상품 출시가 잘못된 경우.
            사용자 생성 전 거부한다.
        RuntimeError: 기존 활동/프로필·bootstrap 불일치/동시 Batch, owner 또는 최종
            검증 실패. 확인된 commit 목록은 전체 rollback이나 실패 사용자의 미commit을
            보장하지 않는다. 기존 데이터가 있으면 자동 재실행하지 말고 원인을 확인해야 한다.
    """
    users = tuple(users)
    user_ids = [user.user_id for user in users]
    if len(users) != USER_COUNT or len(set(user_ids)) != USER_COUNT or any(
        isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0
        for user_id in user_ids
    ):
        raise ValueError(f"analysis batch requires {USER_COUNT} distinct positive user IDs")
    if isinstance(batch_seed, bool) or not isinstance(batch_seed, int):
        raise ValueError("batch_seed must be an integer")
    if end_date is None:
        end_date = start_date + timedelta(days=6)
    if end_date < start_date:
        raise ValueError("start_date must not be later than end_date")
    period_start = datetime.combine(start_date, time.min, tzinfo=GAME_TIMEZONE)
    period_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    if period_start < ANALYSIS_START:
        raise ValueError("analysis batch must not precede the initial bootstrap boundary")
    available_from = {
        source: _resolve_required_refund_session_available_from(source, start_date, end_date)
        for source in ("payment_error", "balance_complaint")
    }
    committed_user_ids: list[int] = []
    required_sources: dict[int, str] = {}
    failed_or_uncertain_user_id: Optional[int] = None
    phase = "preflight"
    try:
        # 이 transaction은 조회/동시 Batch 잠금만 담당하며 사용자 write를 포함하지 않는다.
        with engine.begin() as guard:
            locked = guard.execute(text(
                "SELECT pg_try_advisory_xact_lock(hashtext('gameops_analysis_batch'))"
            )).scalar_one()
            if not locked:
                raise RuntimeError("another analysis batch is running; automatic retry is disabled")
            rows = guard.execute(text("""
                SELECT u.user_id,u.signup_at,u.platform,u.account_level,u.account_exp_total,
                       u.current_power,u.current_stage_id,p.player_type,p.payer_profile,
                       p.login_probability,p.random_seed,
                       (EXISTS (SELECT 1 FROM ops.sessions s WHERE s.user_id=u.user_id
                           AND (s.started_at>=:bootstrap_at OR s.ended_at>:bootstrap_at OR s.ended_at IS NULL))
                        OR EXISTS (
                            SELECT 1 FROM ops.payments x WHERE x.user_id=u.user_id AND (
                                NOT EXISTS (
                                    SELECT 1 FROM ops.historical_payment_grant_snapshots hs
                                    WHERE hs.payment_id=x.payment_id
                                      AND hs.analysis_start_at=:bootstrap_at
                                      AND x.status='succeeded'
                                      AND x.paid_at>u.signup_at AND x.paid_at<:bootstrap_at
                                )
                                OR EXISTS (SELECT 1 FROM ops.refunds r WHERE r.payment_id=x.payment_id)
                            ))
                        OR EXISTS (SELECT 1 FROM ops.resource_transactions x WHERE x.user_id=u.user_id
                            AND (x.transaction_type<>'initial_balance' OR x.occurred_at<>:bootstrap_at))
                        OR EXISTS (SELECT 1 FROM ops.daily_mission_events x WHERE x.user_id=u.user_id)
                        OR EXISTS (SELECT 1 FROM ops.growth_events x WHERE x.user_id=u.user_id)
                        OR EXISTS (SELECT 1 FROM ops.gacha_pulls x WHERE x.user_id=u.user_id)
                        OR EXISTS (SELECT 1 FROM ops.crash_events x WHERE x.user_id=u.user_id)
                        OR EXISTS (SELECT 1 FROM ops.cs_tickets x WHERE x.user_id=u.user_id)) AS has_activity,
                       (SELECT COUNT(*) FROM ops.user_resources r WHERE r.user_id=u.user_id
                           AND r.resource_type IN ('gold','growth_material','stamina','gacha_ticket')) AS resource_count,
                       (SELECT COUNT(*) FROM ops.user_characters c WHERE c.user_id=u.user_id
                           AND c.acquired_at<=:period_start) AS eligible_character_count,
                       EXISTS (
                            SELECT 1 FROM ops.user_characters c
                            LEFT JOIN ops.characters m USING(character_id)
                            WHERE c.user_id=u.user_id AND (
                                c.user_character_id<=0 OR m.character_id IS NULL
                                OR c.acquired_at<u.signup_at OR c.acquired_at<m.released_at
                                OR c.acquired_at>:bootstrap_at)) AS has_invalid_character_acquisition,
                       (EXISTS (SELECT 1 FROM ops.sessions s WHERE s.user_id=u.user_id
                            AND s.started_at<u.signup_at)
                        OR (h.first_attempted_at IS NOT NULL AND (
                            SELECT COUNT(*) FROM ops.user_characters c
                            JOIN ops.characters m USING(character_id)
                            WHERE c.user_id=u.user_id AND c.user_character_id>0
                              AND c.acquired_at>=u.signup_at AND c.acquired_at>=m.released_at
                              AND c.acquired_at<h.first_attempted_at
                        )<3)
                        OR EXISTS (
                            SELECT 1 FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
                            WHERE s.user_id=u.user_id AND (
                                a.attempted_at<s.started_at OR a.ended_at>s.ended_at
                                OR (SELECT COUNT(*) FROM ops.stage_party_members p
                                    WHERE p.stage_attempt_id=a.stage_attempt_id)<>3
                                OR EXISTS (
                                    SELECT 1 FROM ops.stage_party_members p
                                    LEFT JOIN ops.user_characters c USING(user_character_id)
                                    WHERE p.stage_attempt_id=a.stage_attempt_id
                                      AND (c.user_id IS DISTINCT FROM u.user_id
                                           OR c.acquired_at>a.attempted_at)
                                )
                            ))) AS has_invalid_character_history
                FROM ops.users u JOIN simulation.user_profiles p USING(user_id)
                LEFT JOIN LATERAL (
                    SELECT MIN(a.attempted_at) AS first_attempted_at
                    FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
                    WHERE s.user_id=u.user_id
                ) h ON TRUE
                WHERE u.user_id=ANY(:user_ids)
            """), dict(user_ids=user_ids, bootstrap_at=ANALYSIS_START, period_start=period_start)).mappings().all()
            profiles_by_id = {row["user_id"]: row for row in rows}
            if set(profiles_by_id) != set(user_ids):
                raise RuntimeError("analysis batch users/profiles are missing from the database")
            for user in users:
                row = profiles_by_id[user.user_id]
                if row["has_activity"]:
                    raise RuntimeError(f"existing analysis activity for user_id={user.user_id}; automatic rerun is unsafe")
                fields = ("platform", "account_level", "account_exp_total", "current_power",
                          "current_stage_id", "player_type", "payer_profile", "random_seed")
                if (
                    any(row[name] != getattr(user, name) for name in fields)
                    or float(row["login_probability"]) != user.login_probability
                    or row["signup_at"] != user.signup_at
                ):
                    raise RuntimeError(f"initial user/profile differs from database: user_id={user.user_id}")
                if row["resource_count"] != 4 or row["eligible_character_count"] < 1:
                    raise RuntimeError(f"initial bootstrap is incomplete: user_id={user.user_id}")
                if row["has_invalid_character_acquisition"] or row["has_invalid_character_history"]:
                    raise RuntimeError(f"invalid initial character ownership/acquisition/history: user_id={user.user_id}")

            user_payer_profiles = [(user.user_id, cast(str, profiles_by_id[user.user_id]["payer_profile"])) for user in users]
            payment_user_id, balance_user_id = select_required_refund_target_user_ids(
                user_payer_profiles, random.Random(batch_seed),
            )
            required_sources = {payment_user_id: "payment_error", balance_user_id: "balance_complaint"}
            if len(required_sources) != 2 or not set(required_sources) <= set(user_ids):
                raise RuntimeError("required refund targets must be two distinct batch users")
            stage_configs = fetch_stage_configs_by_id()
            required_exp = fetch_required_exp_by_level()
            characters = fetch_character_configs_by_id()
            versions = fetch_game_versions()
            phase = "user_generation"
            for user in users:
                failed_or_uncertain_user_id = user.user_id
                source = required_sources.get(user.user_id)
                generate_and_save_user_analysis_period(
                    user_profile=SessionUserProfile(user.user_id, user.platform, user.player_type,
                                                    user.login_probability, user.random_seed),
                    start_date=start_date, end_date=end_date,
                    stage_configs_by_id=stage_configs, required_exp_by_level=required_exp,
                    characters_by_id=characters, game_versions=versions,
                    **({"required_refund_source": source} if source is not None else {}),
                )
                # owner가 engine.begin().__exit__까지 정상 통과한 사용자만 기록한다.
                committed_user_ids.append(user.user_id)
                failed_or_uncertain_user_id = None

            phase = "post_commit_validation"
            # 새 transaction의 가시성으로 조회한다. 메모리의 준비/원장 반환 ID를 신뢰하지 않는다.
            with engine.connect() as verification:
                payments = verification.execute(text("""
                    SELECT p.payment_id,p.user_id,p.paid_at,p.status,
                           r.product_type,r.product_code,u.payer_profile
                    FROM ops.payments p JOIN ops.products r USING(product_id)
                    JOIN simulation.user_profiles u ON u.user_id=p.user_id
                    WHERE p.user_id=ANY(:user_ids) AND p.status='succeeded'
                      AND p.paid_at>=:period_start AND p.paid_at<:period_end
                      AND NOT EXISTS (
                          SELECT 1 FROM ops.historical_payment_grant_snapshots h
                          WHERE h.payment_id=p.payment_id
                      )
                      AND EXISTS (
                          SELECT 1 FROM ops.resource_transactions t
                          WHERE t.reference_type='payment' AND t.reference_id=p.payment_id
                            AND t.transaction_type='payment_grant'
                            AND t.user_id=p.user_id AND t.amount_delta>0
                      )
                    ORDER BY p.paid_at,p.payment_id
                """), dict(user_ids=list(required_sources), period_start=period_start,
                           period_end=period_end)).mappings().all()
            required_payments: dict[str, tuple[int, int]] = {}
            for payment in payments:
                user_id = payment["user_id"]
                source = required_sources.get(user_id)
                if source is None or source in required_payments:
                    continue
                if not available_from[source] <= payment["paid_at"] < period_end:
                    continue
                if is_eligible_refund_payment(
                    payment_status=payment["status"], product_type=payment["product_type"],
                    product_code=payment["product_code"], payer_profile=payment["payer_profile"],
                    refund_source=source,
                ):
                    required_payments[source] = (user_id, payment["payment_id"])
            missing = set(required_sources.values()) - set(required_payments)
            if missing:
                raise RuntimeError(f"committed eligible refund payment is missing: {sorted(missing)}")
        return required_payments
    except Exception as error:
        raise RuntimeError(
            f"analysis batch failed: phase={phase}; confirmed_committed_user_ids={committed_user_ids}; "
            f"failed_or_uncertain_user_id={failed_or_uncertain_user_id}; "
            f"required_refund_sources={required_sources}; "
            "earlier commits are retained; no automatic retry; inspect DB before rerun; "
            f"cause={error}"
        ) from error


def main() -> None:
    """초기 데이터 초기화 확인부터 생성·저장·요약까지 순서대로 실행한다.

    ``--reset``이면 기존 사용자와 참조 데이터를 먼저 초기화하고, 그렇지
    않으면 사용자 테이블이 비어 있을 때만 전체 초기 데이터 생성을 진행한다.

    Raises:
        SystemExit: 명령행 인자가 유효하지 않거나 도움말이 요청된 경우.
        RuntimeError: 기존 사용자가 있거나 생성 설정이 유효하지 않은 경우.
        SQLAlchemyError: 데이터베이스 조회·초기화·저장이 실패한 경우.
    """
    arguments = parse_arguments()

    if arguments.reset:
        reset_generated_user_data()
    else:
        ensure_users_table_is_empty()

    users = generate_initial_data(seed=arguments.seed)

    print_generation_summary(
        users=users,
        seed=arguments.seed,
    )


if __name__ == "__main__":
    main()
