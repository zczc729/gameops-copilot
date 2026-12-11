from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional, Sequence

from sqlalchemy.engine import Connection
from sqlalchemy import text

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_session_timeline_models import (
    AnalysisSessionTimelineResult,
    PlannedMissionCompletion,
    SavedTimelineMission,
    SavedTimelinePayment,
)
from src.models.payment_models import PreparedPaymentRecord
from src.models.stage_attempt_models import SavedStageSessionRecords
from src.repositories.analysis_session_timeline_repository import (
    fetch_analysis_session_for_timeline,
    fetch_latest_timeline_resource_times,
    fetch_timeline_stage_totals,
    validate_timeline_storage,
)
from src.repositories.payment_repository import PAYMENT_GRANT_RESOURCE_TYPES
from src.repositories.stage_attempt_repository import update_player_progress_state
from src.repositories.user_character_repository import fetch_user_character_state
from src.services.daily_mission_service import save_completed_daily_mission
from src.services.payment_service import save_prepared_payment_with_connection
from src.services.stage_attempt_service import (
    _IncrementalStageRecordsCursor,
    _StageSessionPhase,
    _check_incremental_stage_connection,
    _fail_incremental_stage_storage,
    _apply_incremental_stage_payment,
    save_stage_growth_retry_records,
    save_stage_reward_transactions,
    save_stage_stamina_cost_transactions,
)

# 단일 Session의 저장 순서다. 범용 이벤트 엔진이나 Gacha 생성 정책이 아니다.
TIMELINE_PRIORITIES = {"payment": 0, "reward": 1, "mission": 2, "growth": 3, "stamina": 4}


def _require_aware(value: datetime) -> None:
    """시각 비교 전에 aware datetime인지 검사하고 위반 시 ValueError를 발생시킨다."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timeline times must be timezone-aware datetimes")


@dataclass(frozen=True)
class _AnalysisTimelinePlan:
    """수집 순서의 이벤트와 기존 DB 사전 검증에 필요한 값을 보관한다.

    payload는 원본 참조이며 events는 caller가 기존 위치에서 정렬할 목록이다.
    필드 재할당만 막고 별도 복사·정렬·DB/RNG·실행 상태는 추가하지 않는다.
    """

    events: list[tuple[datetime, int, int, str, object]]
    earliest_by_resource: dict[str, datetime]
    cancelled_payments: list[PreparedPaymentRecord]
    mission_dates: list[date]


class _AnalysisTimelinePhase(Enum):
    """이벤트 실행과 최종 검증의 상태를 표현하며 자동 전환하지 않는다."""

    READY = "ready"
    WAITING = "waiting"
    DRAINED = "drained"
    FINALIZED = "finalized"
    FAILED = "failed"


@dataclass
class _AnalysisTimelineCursor:
    """원본 계획 참조, 다음 실행 위치와 저장 결과 목록을 보관한다.

    다섯 실행 필드는 caller가 명시한다. 사용자·Session마다 새 저장 결과 목록을
    전달해야 하며 생성자는 plan/events/payload나 결과 목록을 복사하지 않는다.
    finalized_result는 최종화 성공 후 보관할 결과 참조이며 생성자 인자가 아니다.
    생성 시 이벤트 실행·정렬·검증·Phase 전환 및 DB/RNG 접근은 수행하지 않는다.
    """

    plan: _AnalysisTimelinePlan
    next_event_index: int
    payments: list[SavedTimelinePayment]
    missions: list[SavedTimelineMission]
    phase: _AnalysisTimelinePhase
    finalized_result: Optional[AnalysisSessionTimelineResult] = field(default=None, init=False)
    input_closed: bool = field(default=True, init=False)
    incremental_storage: Optional[_IncrementalStageRecordsCursor] = field(default=None, init=False)
    published_through: Optional[tuple[datetime, int]] = field(default=None, init=False)


def _collect_analysis_session_timeline_events(
    stage_records: SavedStageSessionRecords,
    started_at: datetime,
    ended_at: datetime,
    end_reason: str,
    prepared_payments: Sequence[PreparedPaymentRecord] = (),
    mission_events: Sequence[PlannedMissionCompletion] = (),
    settled_boundary_missions: Sequence[PlannedMissionCompletion] = (),
) -> _AnalysisTimelinePlan:
    """기존 순서로 경제 이벤트를 수집하고 시각·계획을 검증한다.

    caller가 조회·검증한 실제 Session 시각과 종료 사유를 사용한다. Attempt ID와
    Crash 연결 검증, DB 사전 검증, 정렬·저장·최종 대조는 caller에 남긴다.
    원본 payload/입력 순서를 유지하며 DB와 RNG를 사용하지 않는다.
    """
    prepared = stage_records.prepared
    result = prepared.result
    user_id, session_id = prepared.user_id, prepared.session_id
    events: list[tuple[datetime, int, int, str, object]] = []
    earliest_by_resource: dict[str, datetime] = {}

    def append_event(at, kind, payload, order, resource_amounts):
        """실제 Session 범위를 검증하고 원장 후보와 재화별 최초 시각을 기록한다.

        """
        _require_aware(at)
        if not started_at <= at <= ended_at:
            raise ValueError("timeline event falls outside actual session")
        events.append((at, TIMELINE_PRIORITIES[kind], order, kind, payload))
        for resource, amount in resource_amounts.items():
            if amount:
                earliest_by_resource[resource] = min(at, earliest_by_resource.get(resource, at))

    for index, record in enumerate(result.stage_attempt_records):
        if record["session_id"] != session_id:
            raise ValueError("timeline Stage attempt belongs to another session")
        _require_aware(record["attempted_at"])
        _require_aware(record["ended_at"])
        if not record["attempted_at"] <= record["ended_at"] <= ended_at:
            raise ValueError("timeline Stage attempt ends outside actual session")
        append_event(record["attempted_at"], "stamina", index, index, {"stamina": record["stamina_spent"]})
    for index, record in enumerate(result.stage_reward_records):
        append_event(record["occurred_at"], "reward", record, index, {
            "gold": record["reward_gold"], "growth_material": record["reward_growth_material"],
        })
    for index, record in enumerate(result.growth_retry_records):
        append_event(record["occurred_at"], "growth", record, index, {
            "gold": record["gold_cost"], "growth_material": record["growth_material_cost"],
        })
    cancelled = []
    references, sequences = set(), set()
    for payment in prepared_payments:
        if payment.user_id != user_id or payment.session_id != session_id:
            raise ValueError("timeline Payment user/session does not match")
        _require_aware(payment.paid_at)
        if (
            isinstance(payment.payment_sequence, bool)
            or not isinstance(payment.payment_sequence, int)
            or payment.payment_sequence <= 0
        ):
            raise ValueError("timeline Payment sequence must be a positive integer")
        if payment.paid_at < started_at:
            raise ValueError("timeline Payment precedes session start")
        if payment.provider_reference in references or payment.payment_sequence in sequences:
            raise ValueError("duplicate timeline Payment reference or sequence")
        references.add(payment.provider_reference)
        sequences.add(payment.payment_sequence)
        if payment.paid_at > ended_at or (end_reason == "crash" and payment.paid_at == ended_at):
            cancelled.append(payment)
            continue
        append_event(payment.paid_at, "payment", payment, payment.payment_sequence, {
            resource: getattr(payment, key) for key, resource in PAYMENT_GRANT_RESOURCE_TYPES.items()
        })
    mission_dates = []
    for index, mission in enumerate(mission_events):
        _require_aware(mission.completed_at)
        settled_at_exit = (end_reason != "crash" and mission.completed_at == ended_at
                           and any(mission is saved for saved in settled_boundary_missions))
        if mission.user_id != user_id or not (started_at <= mission.completed_at < ended_at or settled_at_exit):
            raise ValueError("timeline Mission user/time does not match actual session")
        if (
            not isinstance(mission.mission_date, date) or isinstance(mission.mission_date, datetime)
            or mission.completed_at.astimezone(GAME_TIMEZONE).date() != mission.mission_date
            or isinstance(mission.reward_ticket, bool) or not isinstance(mission.reward_ticket, int)
            or mission.reward_ticket <= 0
            or any(isinstance(v,bool) or not isinstance(v,int) or v<0
                   for v in (mission.reward_gold,mission.reward_material,mission.account_exp))
        ):
            raise ValueError("invalid timeline Mission date or reward")
        if mission.mission_date in mission_dates:
            raise ValueError("duplicate timeline Mission date")
        mission_dates.append(mission.mission_date)
        append_event(mission.completed_at, "mission", mission, index, {
            "gold":mission.reward_gold, "growth_material":mission.reward_material, "gacha_ticket": mission.reward_ticket})

    return _AnalysisTimelinePlan(
        events=events,
        earliest_by_resource=earliest_by_resource,
        cancelled_payments=cancelled,
        mission_dates=mission_dates,
    )


def _advance_analysis_timeline_once(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
    cursor: _AnalysisTimelineCursor,
) -> Optional[SavedTimelinePayment]:
    """정렬·사전 검증을 마친 원장의 다음 이벤트를 최대 한 건 저장한다.

    저장 성공 후 결과를 누적하고 index를 증가시킨다. 빈 목록/마지막 이벤트는
    닫힌 입력에서 DRAINED, 열린 입력에서 WAITING이다. 대기/종료 상태의 재호출은
    no-op이며 FAILED는 재개를 거부한다.
    오류는 부분 DB 변경과 기존 index를 유지한 채 FAILED로 표시하고 전파한다.
    Payment 성공 시 목록에 추가한 객체를 index/Phase 갱신 후 그대로 반환한다.
    다른 이벤트와 빈 목록, DRAINED/FINALIZED 호출은 None을 반환한다.
    정렬·DB 사전 검증·최종 대조·RNG·transaction 제어는 수행하지 않는다.
    """
    if cursor.incremental_storage is not None:
        _check_incremental_timeline(connection, stage_records, cursor)
    if cursor.phase is _AnalysisTimelinePhase.WAITING:
        return None
    if cursor.phase in (_AnalysisTimelinePhase.DRAINED, _AnalysisTimelinePhase.FINALIZED):
        return
    if cursor.phase is not _AnalysisTimelinePhase.READY:
        raise RuntimeError("analysis timeline advancement requires a READY cursor")

    try:
        index = cursor.next_event_index
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= len(cursor.plan.events):
            raise ValueError("invalid analysis timeline next event index")
        if index == len(cursor.plan.events):
            cursor.phase = _AnalysisTimelinePhase.DRAINED if cursor.input_closed else _AnalysisTimelinePhase.WAITING
            return

        prepared = stage_records.prepared
        result = prepared.result
        user_id, session_id = prepared.user_id, prepared.session_id
        ids = stage_records.stage_attempt_ids
        _, _, _, kind, payload = cursor.plan.events[index]
        saved_payment: Optional[SavedTimelinePayment] = None
        if kind == "payment":
            payment_id = save_prepared_payment_with_connection(connection=connection, prepared=payload)
            saved_payment = SavedTimelinePayment(payload, payment_id)
            cursor.payments.append(saved_payment)
            if cursor.incremental_storage is not None:
                _apply_incremental_stage_payment(connection, cursor.incremental_storage, saved_payment)
        elif kind == "mission":
            state = result.updated_player_state
            storage = cursor.incremental_storage
            bonus = (payload.reward_gold,payload.reward_material,payload.account_exp)
            projected = storage.projected_missions.get(payload.daily_mission_event_id) if storage is not None else None
            if projected is not None and projected != bonus:
                raise ValueError('Mission projection changed before actual payment')
            if any(bonus) and storage is None and result.stage_attempt_records:
                raise ValueError('Mission economic rewards require incremental Stage execution')
            if payload.account_exp:
                # Publish only the settled Stage prefix before adding Mission EXP.
                base_exp = state.account_exp_total-(payload.account_exp if projected is not None else 0)
                base_level = connection.execute(text('SELECT MAX(account_level) FROM ops.account_levels WHERE required_total_exp<=:exp'),
                                                dict(exp=base_exp)).scalar_one()
                update_player_progress_state(connection,user_id,state.current_stage_id,base_exp,base_level)
            extras = (dict(reward_gold=payload.reward_gold,reward_material=payload.reward_material,
                           account_exp=payload.account_exp,daily_mission_event_id=payload.daily_mission_event_id)
                      if any(bonus) or payload.daily_mission_event_id is not None else {})
            mission_id, transaction_id = save_completed_daily_mission(
                connection=connection, user_id=user_id, mission_date=payload.mission_date,
                completed_at=payload.completed_at, reward_ticket=payload.reward_ticket, **extras,
            )
            if projected is None:
                state.current_gold += payload.reward_gold
                state.current_growth_material += payload.reward_material
                state.account_exp_total += payload.account_exp
            elif storage is not None:
                del storage.projected_missions[payload.daily_mission_event_id]
            if payload.account_exp:
                actual_exp,level = connection.execute(text('SELECT account_exp_total,account_level FROM ops.users WHERE user_id=:uid'),dict(uid=user_id)).one()
                if actual_exp != state.account_exp_total:
                    raise ValueError('Mission EXP differs from actual settled Stage prefix')
                state.account_level = level
            cursor.missions.append(SavedTimelineMission(payload, mission_id, transaction_id))
        elif kind == "reward":
            save_stage_reward_transactions(connection=connection, user_id=user_id, session_id=session_id,
                                           stage_attempt_ids=ids, stage_reward_records=[payload])
        elif kind == "growth":
            save_stage_growth_retry_records(
                connection=connection, user_id=user_id, session_id=session_id, growth_retry_records=[payload],
                user_character_id_by_character_id=prepared.user_character_id_by_character_id,
            )
        else:
            save_stage_stamina_cost_transactions(connection=connection, user_id=user_id,
                stage_attempt_ids=[ids[payload]], stage_attempt_records=[result.stage_attempt_records[payload]])
        cursor.next_event_index += 1
        if cursor.next_event_index == len(cursor.plan.events):
            cursor.phase = _AnalysisTimelinePhase.DRAINED if cursor.input_closed else _AnalysisTimelinePhase.WAITING
        return saved_payment
    except Exception:
        cursor.phase = _AnalysisTimelinePhase.FAILED
        if cursor.incremental_storage is not None:
            _fail_incremental_stage_storage(cursor.incremental_storage)
        raise


def _finalize_analysis_timeline(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
    cursor: _AnalysisTimelineCursor,
) -> AnalysisSessionTimelineResult:
    """DRAINED 원장의 최종 진행·잔액·캐릭터를 검증하고 반환 결과를 보관한다.

    기존 UPDATE → Stage 합계 SELECT → 캐릭터 SELECT 순서를 유지한다.
    성공한 FINALIZED 재호출은 같은 기록 context의 캐시를 SQL 없이 반환한다.
    READY/FAILED는 거부하고, 최종화 오류는 부분 DB 변경을 복구하지 않은 채
    FAILED로 표시해 전파한다. RNG·사전 검증·transaction 제어는 추가하지 않는다.
    외부 transaction rollback 뒤에는 다른 잠정 상태와 함께 Cursor를 버려야 한다.
    """
    if not cursor.input_closed:
        raise RuntimeError("analysis timeline input is still open")
    if cursor.incremental_storage is not None:
        _check_incremental_timeline(connection, stage_records, cursor)
        if not cursor.incremental_storage.closed:
            raise RuntimeError("analysis timeline requires closed incremental Stage records")
        if cursor.incremental_storage.projected_missions:
            raise RuntimeError('Mission projection must be actually paid before finalization')
    if cursor.phase is _AnalysisTimelinePhase.FINALIZED:
        if cursor.finalized_result is None:
            raise RuntimeError("finalized analysis timeline requires a cached result")
        if cursor.finalized_result.stage_records is not stage_records:
            raise ValueError("finalized analysis timeline context does not match cached result")
        return cursor.finalized_result
    if cursor.phase is not _AnalysisTimelinePhase.DRAINED:
        raise RuntimeError("analysis timeline finalization requires a DRAINED cursor")

    # Payment를 포함한 계산 결과를 잔액으로 덮어쓰지 않고 실제 원장 결과와 대조한다.
    try:
        if cursor.next_event_index != len(cursor.plan.events):
            raise RuntimeError("analysis timeline finalization requires all events to be drained")
        if cursor.finalized_result is not None:
            raise RuntimeError("unfinalized analysis timeline already has a cached result")
        prepared = stage_records.prepared
        result = prepared.result
        user_id = prepared.user_id
        state = result.updated_player_state
        update_player_progress_state(connection=connection, user_id=user_id,
            current_stage_id=state.current_stage_id, account_exp_total=state.account_exp_total, account_level=state.account_level)
        totals = fetch_timeline_stage_totals(connection, user_id)
        if any(value != getattr(state, field) for field, value in totals.items()):
            raise ValueError("timeline final Stage balances/progress/power do not match prepared state")
        levels, powers, _, _ = fetch_user_character_state(connection=connection, user_id=user_id)
        if any(powers.get(key) != value for key, value in result.updated_power_contribution_by_character_id.items()) or any(
            levels.get(key) != value for key, value in result.updated_breakthrough_level_by_character_id.items()
        ):
            raise ValueError("timeline final character power/breakthrough does not match prepared state")
        timeline = AnalysisSessionTimelineResult(stage_records, tuple(cursor.payments), tuple(cursor.missions), tuple(cursor.plan.cancelled_payments))
    except Exception:
        cursor.phase = _AnalysisTimelinePhase.FAILED
        if cursor.incremental_storage is not None:
            _fail_incremental_stage_storage(cursor.incremental_storage)
        raise
    cursor.finalized_result = timeline
    cursor.phase = _AnalysisTimelinePhase.FINALIZED
    return timeline


def _fetch_and_validate_analysis_timeline_context(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
) -> tuple[datetime, datetime, str]:
    """기존 ID → 사용자/Session 잠금 → 실제 Crash 검증 순서를 공유한다."""
    prepared = stage_records.prepared
    result = prepared.result
    user_id, session_id = prepared.user_id, prepared.session_id
    ids = stage_records.stage_attempt_ids
    if len(ids) != len(result.stage_attempt_records) or len(set(ids)) != len(ids) or any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in ids
    ):
        raise ValueError("invalid timeline stage attempt ID mapping")
    started_at, ended_at, reason = fetch_analysis_session_for_timeline(connection, user_id, session_id)
    _require_aware(started_at)
    _require_aware(ended_at)
    crash_index = result.crash_attempt_index
    if (crash_index is None) != (stage_records.crash_event_id is None):
        raise ValueError("timeline crash ID and index must be present together")
    if crash_index is not None:
        if crash_index < 0 or crash_index != len(ids) - 1 or reason != "crash":
            raise ValueError("timeline crash must be the final saved attempt")
        crash = result.stage_attempt_records[crash_index]
        if crash["ended_at"] != ended_at or crash["result"] != "interrupted":
            raise ValueError("timeline Crash end does not match saved session")
    elif reason == "crash":
        raise ValueError("timeline Stage result must include the actual Crash")

    return started_at, ended_at, reason


def _create_analysis_timeline_cursor(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
    prepared_payments: Sequence[PreparedPaymentRecord] = (),
    mission_events: Sequence[PlannedMissionCompletion] = (),
) -> _AnalysisTimelineCursor:
    """기존 공개 경로의 검증·조회·수집·정렬 순서로 실행 전 Cursor를 만든다.

    Attempt ID 검증 뒤 사용자/Session을 잠그고 시각·Crash를 검증한다. 수집한
    원본 Plan으로 DB 사전 검증과 과거 거래 검사를 마친 후 이벤트를 제자리 정렬한다.
    빈 계획도 READY로 시작하며 기존 advance가 DRAINED로 전환한다.
    기록 저장과 같은 외부 Connection/transaction을 사용하며 SELECT 외의 SQL,
    transaction 제어, RNG 소비, 이벤트 실행이나 추가 복사는 수행하지 않는다.
    """
    prepared = stage_records.prepared
    user_id, session_id = prepared.user_id, prepared.session_id
    ids = stage_records.stage_attempt_ids
    started_at, ended_at, reason = _fetch_and_validate_analysis_timeline_context(connection, stage_records)

    plan = _collect_analysis_session_timeline_events(
        stage_records=stage_records,
        started_at=started_at,
        ended_at=ended_at,
        end_reason=reason,
        prepared_payments=prepared_payments,
        mission_events=mission_events,
    )
    events = plan.events
    earliest_by_resource = plan.earliest_by_resource
    cancelled = plan.cancelled_payments
    mission_dates = plan.mission_dates

    participation = {m.mission_date:m.daily_mission_event_id for m in mission_events if m.daily_mission_event_id is not None}
    validate_timeline_storage(connection, user_id, session_id, ids, mission_dates,
                             **({'mission_participation_ids':participation} if participation else {}))
    latest = fetch_latest_timeline_resource_times(connection, user_id, list(earliest_by_resource))
    if any(latest[resource] > at for resource, at in earliest_by_resource.items() if resource in latest):
        raise ValueError("timeline event precedes an already saved transaction for the same resource")
    # 재화 Trigger는 INSERT 당시 잔액만 계산하므로 과거 원장을 나중에 재정렬할 수 없다.
    events.sort(key=lambda event: event[:3])
    payments, missions = [], []
    cursor = _AnalysisTimelineCursor(
        plan=plan, next_event_index=0, payments=payments, missions=missions, phase=_AnalysisTimelinePhase.READY,
    )
    return cursor


def _check_incremental_timeline(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
    cursor: _AnalysisTimelineCursor,
) -> _IncrementalStageRecordsCursor:
    storage = cursor.incremental_storage
    if storage is None:
        raise ValueError("timeline cursor is not incremental")
    try:
        _check_incremental_stage_connection(connection, storage)
        if cursor.phase is _AnalysisTimelinePhase.FAILED or stage_records is not storage.records:
            raise RuntimeError("incremental timeline is failed or its Stage context changed")
        return storage
    except Exception:
        cursor.phase = _AnalysisTimelinePhase.FAILED
        _fail_incremental_stage_storage(storage)
        raise


def _create_incremental_analysis_timeline_cursor(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
) -> _AnalysisTimelineCursor:
    """Stage storage의 최초 저장 검증을 재사용하여 열린 입력을 만든다.

    Stage storage 생성자가 잠근 Session/Context를 사용한다. 종료/Crash의 최종
    검증은 입력 close에 남긴다. 기존 공개 API의 닫힌 초기화 경로는 변경하지 않는다.
    """
    _check_incremental_stage_connection(connection, storage)
    if storage.closed or storage.timeline_claimed:
        raise RuntimeError("incremental Stage execution already has a timeline or is closed")
    try:
        cursor = _AnalysisTimelineCursor(_AnalysisTimelinePlan([], {}, [], []), 0, [], [], _AnalysisTimelinePhase.WAITING)
        cursor.input_closed = False
        cursor.incremental_storage = storage
        storage.timeline_claimed = True
        return cursor
    except Exception:
        _fail_incremental_stage_storage(storage)
        raise


def _publish_analysis_timeline_events(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    cursor: _AnalysisTimelineCursor,
    through: datetime,
    through_kind: str = "stamina",
    mission_events: Sequence[PlannedMissionCompletion] = (),
) -> int:
    """원본 누적 입력의 확정 prefix만 공개한다. 경제 INSERT/RNG는 수행하지 않는다.

    through_kind는 기존 다섯 종류의 우선순위까지만 포함한다. STARTED의 종료
    정각은 Payment까지만 공개하여 아직 생성하지 않은 보상/Mission/Growth를
    앞질러 저장하지 않는다. READY/PREPARED의 다음 시작 정각은 Growth까지이며
    미게시 stamina는 start/save 뒤 공개한다. 새 동시각 정책을 만들지 않는다.

    caller는 Mission 누적 목록과 원본 payload를 유지하고 공개 경계 이하의
    입력이 확정됐음을 보장해야 한다. 뒤늦은 입력·과거 삽입은 실패로 처리한다.
    이는 사용자 전체 known_before나 환불 실행 허가를 계산하는 함수가 아니다.
    """
    _check_incremental_timeline(connection, storage.records, cursor)
    if cursor.incremental_storage is not storage or cursor.input_closed:
        raise RuntimeError("timeline publication requires its open incremental input")
    try:
        _require_aware(through)
        if through_kind not in TIMELINE_PRIORITIES:
            raise ValueError("incremental timeline supports only the existing five event kinds")
        stage = storage.cursor
        context = storage.context
        priority = TIMELINE_PRIORITIES[through_kind]
        boundary = (through.astimezone(timezone.utc), priority)
        step = stage.pending_attempt
        actual_end = (stage.result.stage_attempt_records[stage.result.crash_attempt_index]["ended_at"]
                      if stage.result.crash_attempt_index is not None
                      else storage.natural_ended_at if storage.natural_ended_at is not None else context.session_ended_at)
        if stage.phase is _StageSessionPhase.PREPARED and step is not None:
            limit = (step.attempt_record["attempted_at"].astimezone(timezone.utc), TIMELINE_PRIORITIES["growth"])
        elif stage.phase is _StageSessionPhase.STARTED and step is not None:
            limit = (step.attempt_record["ended_at"].astimezone(timezone.utc), TIMELINE_PRIORITIES["payment"])
        elif stage.phase is _StageSessionPhase.READY:
            limit = (stage.earliest_attempted_at.astimezone(timezone.utc), TIMELINE_PRIORITIES["growth"])
        elif stage.phase in (_StageSessionPhase.STOPPED, _StageSessionPhase.FINALIZED):
            limit = (actual_end.astimezone(timezone.utc), TIMELINE_PRIORITIES["stamina"])
        else:
            raise RuntimeError("cannot publish while a Stage step is executing or failed")
        if boundary > limit:
            raise ValueError("timeline publication crosses an unfinished Stage boundary")
        previous = cursor.published_through
        if previous is not None and boundary < (previous[0].astimezone(timezone.utc), previous[1]):
            raise ValueError("timeline publication boundary must not move backwards")
        records = storage.records
        if len(records.stage_attempt_ids) != len(stage.result.stage_attempt_records):
            raise ValueError("all published Stage attempts require their actual saved IDs")
        plan = _collect_analysis_session_timeline_events(records, context.session_started_at, actual_end,
            "crash" if stage.result.crash_attempt_index is not None else "logout",
            storage.prepared_payments, mission_events,
            **({"settled_boundary_missions": tuple(saved.planned for saved in cursor.missions)}
               if storage.natural_ended_at is not None else {}))
        eligible = [event for event in plan.events if (event[0].astimezone(timezone.utc), event[1]) <= boundary]
        eligible.sort(key=lambda event: event[:3])
        existing = cursor.plan.events
        if len(eligible) < len(existing):
            raise ValueError("incremental timeline cannot remove published events")
        for old, current in zip(existing, eligible):
            payload_matches = old[4] == current[4] if old[3] == "stamina" else old[4] is current[4]
            if old[:4] != current[:4] or not payload_matches:
                raise ValueError("incremental timeline cannot reorder or replace published events")
        tail = eligible[len(existing):]
        if previous is not None and any((event[0].astimezone(timezone.utc), event[1]) <=
                (previous[0].astimezone(timezone.utc), previous[1]) for event in tail):
            raise ValueError("incremental timeline received input behind its published boundary")
        if tail:
            latest = fetch_latest_timeline_resource_times(connection, records.prepared.user_id,
                ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"])
            earliest = min(event[0].astimezone(timezone.utc) for event in tail)
            if any(at.astimezone(timezone.utc) > earliest for at in latest.values()):
                raise ValueError("timeline event precedes an already saved transaction for the same resource")
        existing.extend(tail)
        cursor.plan.cancelled_payments[:] = plan.cancelled_payments
        cursor.plan.mission_dates[:] = plan.mission_dates
        cursor.plan.earliest_by_resource.clear()
        cursor.plan.earliest_by_resource.update(plan.earliest_by_resource)
        cursor.published_through = (through, priority)
        cursor.phase = (_AnalysisTimelinePhase.READY if cursor.next_event_index < len(existing)
                        else _AnalysisTimelinePhase.WAITING)
        return len(tail)
    except Exception:
        cursor.phase = _AnalysisTimelinePhase.FAILED
        _fail_incremental_stage_storage(storage)
        raise


def _close_analysis_timeline_input(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    cursor: _AnalysisTimelineCursor,
    mission_events: Sequence[PlannedMissionCompletion] = (),
) -> None:
    """Stage/기록이 모두 닫힌 뒤 최종 Session·Crash 검증과 남은 입력을 봉인한다."""
    _check_incremental_timeline(connection, storage.records, cursor)
    if cursor.input_closed:
        return
    if not storage.closed or storage.cursor.phase is not _StageSessionPhase.FINALIZED:
        raise RuntimeError("timeline input requires closed and finalized Stage records")
    try:
        _, ended, _ = _fetch_and_validate_analysis_timeline_context(connection, storage.records)
        _publish_analysis_timeline_events(connection, storage, cursor, ended, "stamina", mission_events)
        cursor.input_closed = True
        cursor.phase = (_AnalysisTimelinePhase.DRAINED if cursor.next_event_index == len(cursor.plan.events)
                        else _AnalysisTimelinePhase.READY)
    except Exception:
        cursor.phase = _AnalysisTimelinePhase.FAILED
        _fail_incremental_stage_storage(storage)
        raise


def save_analysis_session_timeline_with_connection(
    connection: Connection,
    stage_records: SavedStageSessionRecords,
    prepared_payments: Sequence[PreparedPaymentRecord] = (),
    mission_events: Sequence[PlannedMissionCompletion] = (),
) -> AnalysisSessionTimelineResult:
    """기록 단계 뒤 Stage/확정 Payment/완료 Mission을 하나의 시간순 원장에 저장한다.

    caller가 같은 Connection/transaction으로 save_stage_session_records_with_connection을
    먼저 실행하고 실제 Crash에 맞춰 Mission 계획을 확정해야 한다. 이 함수는 기록을
    다시 INSERT하거나 Stage 전체 재화 저장 함수를 호출하지 않는다. Mission은 기존
    owner와 같이 시작 포함/종료 미만이며 범위 밖 입력은 재추첨/취소 대신 오류로 거부한다.

    Payment는 정상 종료 포함, Crash 종료 미만만 저장한다. 같은 시각은 Payment →
    reward → Mission → growth → stamina다. Payment끼리는 기존 payment_sequence,
    다른 같은 종류는 입력 순서를 유지한다. 모든 경제 이벤트 뒤 진행을 한 번 갱신하고
    Stage 최종 재화/진행/전투력과 캐릭터 상태의 일치를 검증한다.

    Args:
        connection: 기록 단계와 동일한 외부 사용자 Connection/transaction.
        stage_records: 기존 기록 저장 함수의 원래 결과. 내부 데이터를 변경하면 안 된다.
        prepared_payments: Stage 생성에도 사용한 원본 확정 결제 목록.
        mission_events: owner가 이미 완료 여부/시각/보상을 결정한 미저장 Mission.

    Returns:
        저장된 Payment/Mission ID와 원본 계획, 취소 결제, Stage 기록 context.
        Payment 성공 횟수 집계와 commit은 caller 책임이다.

    Raises:
        ValueError: context/시각/매핑/중복/과거 거래/Stage 최종 상태 불일치.
        SQLAlchemyError: 기존 저장/Trigger/제약/잠금 실패. 예외를 전파하며 caller가
            기록 단계와 이전 활동까지 rollback해야 한다. 내부 transaction/commit/
            rollback/savepoint와 RNG 소비는 없다. 이미 저장된 경제 이벤트의 재생은 거부한다.
    """
    cursor = _create_analysis_timeline_cursor(
        connection, stage_records, prepared_payments, mission_events,
    )
    while cursor.phase is _AnalysisTimelinePhase.READY:
        _advance_analysis_timeline_once(connection, stage_records, cursor)
    return _finalize_analysis_timeline(connection, stage_records, cursor)
