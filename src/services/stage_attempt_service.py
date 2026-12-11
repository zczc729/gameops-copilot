import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Sequence, Union, cast

from sqlalchemy import text
from sqlalchemy.engine import Connection, Transaction

from src.database import engine
from src.generation_config import (
    ADENA_PARTY_SELECTION_PROBABILITIES,
    GROWTH_ACTION_TYPE_PROBABILITIES,
    MAX_BREAKTHROUGH_LEVEL,
)
from src.generators.stage_attempt_generator import (
    _StageSessionExecutionContext,
    _StageSessionCursor,
    _StageSessionPhase,
    _create_stage_session_execution,
    build_stage_party_member_records,
    determine_account_level,
    generate_stage_attempts_for_session,
    generate_stage_session_party,
)
from src.generators.crash_generator import determine_crash_code
from src.models.character_models import CharacterConfig
from src.models.payment_models import PreparedPaymentRecord
from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.models.stage_attempt_models import (
    PreparedStageSession,
    SavedStageSessionRecords,
    StagePaymentGrant,
    StageSessionGenerationResult,
)
from src.models.stage_models import StageConfig
from src.models.user_models import copy_player_simulation_state
from src.repositories.crash_repository import insert_crash_event
from src.repositories.growth_event_repository import insert_growth_event
from src.repositories.resource_repository import (
    insert_growth_cost_resource_transactions,
    insert_stage_reward_resource_transactions,
    insert_stage_stamina_cost_resource_transaction,
)
from src.repositories.session_repository import update_session_after_crash
from src.repositories.stage_attempt_repository import (
    fetch_player_simulation_state,
    insert_stage_attempt_records,
    insert_stage_party_member_records,
    update_player_progress_state,
)
from src.repositories.user_character_repository import fetch_user_character_state
from src.repositories.analysis_session_timeline_repository import (
    fetch_analysis_session_for_timeline,
    fetch_latest_timeline_resource_times,
    validate_timeline_storage,
)


@dataclass
class _IncrementalStageRecordsCursor:
    """같은 사용자 transaction의 미완성 Result와 저장된 실제 ID prefix를 연결한다.

    records는 기존 공개 모델의 참조를 재사용한다. 이 내부 경로에서만 ID 목록을
    늘리고, closed 이후에는 공개 SavedStageSessionRecords 계약처럼 변경하지 않는다.
    rollback/DB 오류 뒤에는 전체 Cursor를 폐기해야 한다.
    """

    connection: Connection
    transaction: Transaction
    context: _StageSessionExecutionContext
    cursor: _StageSessionCursor
    records: SavedStageSessionRecords
    prepared_payments: tuple[PreparedPaymentRecord, ...]
    applied_payment_ids: dict[int, int] = field(default_factory=dict)
    closed: bool = False
    failed: bool = False
    timeline_claimed: bool = False
    projected_missions: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    natural_ended_at: Optional[datetime] = None


def _check_incremental_stage_connection(connection: Connection, storage: _IncrementalStageRecordsCursor) -> None:
    if storage.failed or storage.cursor.phase is _StageSessionPhase.FAILED:
        raise RuntimeError("incremental Stage storage has failed and cannot resume")
    if (connection is not storage.connection or not connection.in_transaction()
            or connection.get_transaction() is not storage.transaction or not storage.transaction.is_active):
        _fail_incremental_stage_storage(storage)
        raise RuntimeError("incremental Stage storage requires its original active transaction")


def _fail_incremental_stage_storage(storage: _IncrementalStageRecordsCursor) -> None:
    storage.failed = True
    storage.cursor.pending_attempt = None
    storage.cursor.phase = _StageSessionPhase.FAILED


def _create_incremental_stage_records_cursor(
    connection: Connection,
    user_id: int,
    context: _StageSessionExecutionContext,
    cursor: _StageSessionCursor,
    user_character_id_by_character_id: dict[int, int],
    prepared_payments: Sequence[PreparedPaymentRecord] = (),
) -> _IncrementalStageRecordsCursor:
    """검증된 Stage 실행을 새 증분 저장 경로에 한 번 연결한다. 실행/RNG는 없다."""
    transaction = connection.get_transaction()
    if transaction is None or not transaction.is_active:
        raise RuntimeError("incremental Stage storage requires an active caller transaction")
    if (cursor.phase not in (_StageSessionPhase.READY, _StageSessionPhase.PREPARED)
            or cursor.result.stage_attempt_records or cursor.result.party_power_snapshots
            or cursor.payment_grant_cursor != 0 or cursor.payments_from_timeline):
        raise ValueError("incremental Stage storage requires a fresh execution cursor")
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("incremental Stage user_id must be positive")
    began, ended, reason = fetch_analysis_session_for_timeline(connection, user_id, context.session_id)
    if (began != context.session_started_at or ended != context.session_ended_at or reason != "logout"):
        raise ValueError("incremental Stage execution does not match its initial session")
    if len(context.party_character_ids) != 3 or not set(context.party_character_ids).issubset(user_character_id_by_character_id):
        raise ValueError("incremental Stage requires its original three owned party characters")
    ordered = tuple(sorted(prepared_payments, key=lambda p: (p.paid_at, p.payment_sequence)))
    sequences = [p.payment_sequence for p in ordered]
    if (any(isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in sequences)
            or len(set(sequences)) != len(sequences)
            or any(p.user_id != user_id or p.session_id != context.session_id for p in ordered)):
        raise ValueError("incremental Stage payments require matching ownership and unique sequences")
    grants = context.ordered_payment_grants
    # Stage grants에는 sequence가 없다. 동일 시각 지급의 입력 순서는 달라도
    # 원본 지급 전체가 같아야 하며, 실제 적용 순서는 Timeline sequence를 따른다.
    if sorted((g.paid_at, g.gold, g.growth_material) for g in grants) != sorted(
        (p.paid_at, p.grant_gold, p.grant_material) for p in ordered
    ):
        raise ValueError("incremental Stage grants do not match the original payment plans")
    validate_timeline_storage(connection, user_id, context.session_id, [], [])
    prepared = PreparedStageSession(user_id, context.session_id, cursor.result,
        context.party_character_ids, user_character_id_by_character_id)
    storage = _IncrementalStageRecordsCursor(connection, transaction, context, cursor,
        SavedStageSessionRecords(prepared, [], None), ordered)
    cursor.payments_from_timeline = True
    return storage


def _save_incremental_stage_attempt(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    attempt_index: int,
) -> int:
    """STARTED 한 건의 원본 index를 실제 Attempt/Party ID에 한 번만 연결한다."""
    _check_incremental_stage_connection(connection, storage)
    ids = storage.records.stage_attempt_ids
    result = storage.cursor.result
    if isinstance(attempt_index, bool) or not isinstance(attempt_index, int) or attempt_index < 0:
        raise ValueError("incremental attempt index must be nonnegative")
    if attempt_index < len(ids):
        return ids[attempt_index]
    if (storage.closed or attempt_index != len(ids) or attempt_index != len(result.stage_attempt_records) - 1
            or storage.cursor.phase is not _StageSessionPhase.STARTED
            or storage.cursor.pending_attempt is None
            or result.stage_attempt_records[attempt_index] is not storage.cursor.pending_attempt.attempt_record):
        raise RuntimeError("incremental Stage save requires the next started attempt")
    try:
        actual = connection.execute(text(
            "SELECT stage_attempt_id FROM ops.stage_attempts WHERE session_id=:sid ORDER BY stage_attempt_id"
        ), dict(sid=storage.context.session_id)).scalars().all()
        if actual != ids:
            raise ValueError("incremental Stage attempt ID prefix does not match the database")
        saved = save_stage_attempts_with_party(connection,
            [result.stage_attempt_records[attempt_index]], storage.records.prepared.party_character_ids,
            [result.party_power_snapshots[attempt_index]], storage.records.prepared.user_character_id_by_character_id)
        if len(saved) != 1 or isinstance(saved[0], bool) or not isinstance(saved[0], int) or saved[0] <= 0:
            raise RuntimeError("incremental Stage save requires one positive attempt ID")
        ids.append(saved[0])
        return saved[0]
    except Exception:
        _fail_incremental_stage_storage(storage)
        raise


def _apply_incremental_stage_payment(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    payment: SavedTimelinePayment,
) -> None:
    """지급 INSERT 성공 결과만 원본 sequence로 한 번 메모리에 더한다. SQL/RNG 없음."""
    _check_incremental_stage_connection(connection, storage)
    try:
        sequence = payment.prepared.payment_sequence
        index = next((i for i, p in enumerate(storage.prepared_payments) if p.payment_sequence == sequence), None)
        if index is None or storage.prepared_payments[index] is not payment.prepared:
            raise ValueError("saved incremental payment does not match its original plan")
        if isinstance(payment.payment_id, bool) or not isinstance(payment.payment_id, int) or payment.payment_id <= 0:
            raise ValueError("saved incremental payment requires a positive actual ID")
        if sequence in storage.applied_payment_ids:
            if storage.applied_payment_ids[sequence] != payment.payment_id:
                raise ValueError("incremental payment sequence is already linked to another ID")
            return
        if storage.closed or index != storage.cursor.payment_grant_cursor:
            raise RuntimeError("incremental payment does not match the next unapplied grant")
        state = storage.cursor.result.updated_player_state
        state.current_gold += payment.prepared.grant_gold
        state.current_growth_material += payment.prepared.grant_material
        storage.cursor.payment_grant_cursor += 1
        storage.applied_payment_ids[sequence] = payment.payment_id
    except Exception:
        _fail_incremental_stage_storage(storage)
        raise


def _sync_incremental_stage_resources(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    as_of: datetime,
) -> None:
    """STARTED 또는 D2로 종료 정각까지 drain한 전투의 gold/material만 동기화한다.

    미래 Attempt 집계는 읽지 않는다. PREPARED에서는 직전 종료 이상·다음 시작
    미만, STOPPED에서는 직전 종료 이상·Session 종료 미만만 허용한다.
    caller는 동시각 전체 비용/보상 및 실제 회수를 먼저 검증·저장해야 한다. 미래 거래가 있거나
    시작 stamina 비용이 DB와 다르면 거부한다. 진행/횟수/경험치/전투력은 보존한다.
    """
    _check_incremental_stage_connection(connection, storage)
    step = storage.cursor.pending_attempt
    idle_start = (storage.cursor.result.stage_attempt_records[-1]["ended_at"]
                  if storage.cursor.result.stage_attempt_records else storage.context.session_started_at)
    idle = (storage.cursor.phase is _StageSessionPhase.STOPPED and step is None
            and storage.cursor.result.crash_attempt_index is None)
    settled = (storage.cursor.phase is _StageSessionPhase.PREPARED and step is not None
               and bool(storage.cursor.result.stage_attempt_records))
    if not idle and not settled and (storage.cursor.phase is not _StageSessionPhase.STARTED or step is None):
        raise RuntimeError("resource synchronization requires a started attempt")
    if (not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or not (idle_start <= as_of < storage.context.session_ended_at if idle
                    else idle_start <= as_of < step.attempt_record["attempted_at"] if settled
                    else step.attempt_record["attempted_at"] <= as_of < step.attempt_record["ended_at"])):
        raise ValueError("resource synchronization must be within the active battle")
    try:
        latest = fetch_latest_timeline_resource_times(connection, storage.records.prepared.user_id,
            ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"])
        if any(at > as_of for at in latest.values()):
            raise ValueError("cannot synchronize resources from a future economic transaction")
        stored = dict(connection.execute(text(
            "SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid "
            "AND resource_type IN ('gold','growth_material','stamina')"
        ), dict(uid=storage.records.prepared.user_id)).all())
        state = storage.cursor.result.updated_player_state
        if set(stored) != {"gold", "growth_material", "stamina"} or stored["stamina"] != state.current_stamina:
            raise ValueError("incremental Stage start costs must be stored before resource synchronization")
        state.current_gold, state.current_growth_material = stored["gold"], stored["growth_material"]
    except Exception:
        _fail_incremental_stage_storage(storage)
        raise


def save_stage_attempts_with_party(
    connection: Connection,
    stage_attempt_records: list[dict[str, object]],
    party_character_ids: list[int],
    party_power_snapshots: list[dict[int, int]],
    user_character_id_by_character_id: dict[int, int],
) -> list[int]:
    """도전과 도전별 파티 snapshot을 호출자의 transaction에 저장한다.

    도전 레코드·반환 ID·snapshot을 입력 위치로 연결한다. 파티 캐릭터와
    슬롯 순서는 세션 내에서 고정하며, commit·rollback은 호출자가 관리한다.

    ops.stage_attempts와 ops.stage_party_members에 INSERT한다. 같은 Connection을 공유하며 RNG는 없다.
    파티 지연 제약과 예외 시 rollback은 caller 책임이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        stage_attempt_records: 입력 순서대로 저장하거나 ID와 대응시킬 도전 record 목록.
        party_character_ids: 슬롯 순서에 대응하는 파티 캐릭터 마스터 ID 목록.
        party_power_snapshots: 도전별 파티 전투력 snapshot. 도전 record 순서와 대응한다.
        user_character_id_by_character_id: 캐릭터 마스터 ID → 보유 캐릭터 저장 ID mapping.

    Returns:
        입력 도전 순서의 stage_attempt_id 목록.

    Raises:
        ValueError: 도전·snapshot·저장된 ID 개수가 다르거나 파티 record가 잘못된 경우.
        KeyError: 도전/파티 record 또는 보유 ID mapping의 필수 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if len(stage_attempt_records) != len(party_power_snapshots):
        raise ValueError(
            "stage attempt records and party power snapshots must have the same length"
        )

    session_ids = [
        stage_attempt_record["session_id"]
        for stage_attempt_record in stage_attempt_records
    ]

    stage_attempt_ids = insert_stage_attempt_records(
        connection=connection,
        stage_attempt_records=stage_attempt_records,
        session_ids=session_ids,
    )

    if len(stage_attempt_ids) != len(stage_attempt_records):
        raise ValueError(
            "inserted stage attempt count does not match stage attempt record count"
        )

    party_member_records = []

    for i, stage_attempt_id in enumerate(stage_attempt_ids):
        party_member_record = build_stage_party_member_records(
            stage_attempt_id=stage_attempt_id,
            party_character_ids=party_character_ids,
            user_character_id_by_character_id=user_character_id_by_character_id,
            power_snapshot_by_character_id=party_power_snapshots[i],
        )

        party_member_records.extend(party_member_record)

    insert_stage_party_member_records(
        connection=connection,
        party_member_records=party_member_records,
    )

    return stage_attempt_ids


def _validate_stage_reward_records(
    stage_attempt_ids: list[int],
    stage_reward_records: list[dict[str, object]],
) -> None:
    """보상 attempt_index가 저장된 ID 목록 범위 안에서 중복되지 않는지 검사한다.

    보상과 실제 Attempt의 연결을 보존하기 위한 저장 전 검증이다. 입력 변경,
    DB/RNG 사용은 없으며 잘못된 범위/중복은 ValueError로 거부한다.
    """
    used_attempt_indexes = set()

    for stage_reward_record in stage_reward_records:
        attempt_index = int(stage_reward_record["attempt_index"])

        if attempt_index < 0 or attempt_index >= len(stage_attempt_ids):
            raise ValueError(
                f"attempt_index out of range: "
                f"attempt_index={attempt_index}, "
                f"stage_attempt_count={len(stage_attempt_ids)}"
            )

        if attempt_index in used_attempt_indexes:
            raise ValueError(f"duplicate stage reward attempt_index: {attempt_index}")

        used_attempt_indexes.add(attempt_index)


def save_stage_reward_transactions(
    connection: Connection,
    user_id: int,
    session_id: int,
    stage_attempt_ids: list[int],
    stage_reward_records: list[dict[str, object]],
) -> list[int]:
    """보상의 attempt_index로 저장된 도전 ID를 찾아 외부 transaction에 기록한다.

    골드·성장 재료 거래를 입력 순서로 저장하고 생성된 거래 ID를 반환한다.
    발생 시각 정렬과 transaction 경계는 호출자가 관리한다.

    RNG는 사용하지 않는다. ops.resource_transactions INSERT와 Trigger의 ops.user_resources 갱신은 같은
    Connection에서 수행하며 중간 실패는 caller에 전파한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        stage_attempt_ids: 저장된 도전 ID 목록. 생성 record의 입력 순서와 대응한다.
        stage_reward_records: attempt_index와 보상·시각이 확정된 record 목록.

    Returns:
        입력 보상 순서로 생성된 골드·재료 거래 ID 목록.

    Raises:
        ValueError: attempt_index가 범위를 벗어나거나 중복되거나 보상이 음수인 경우.
        KeyError: 보상 record의 필수 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    _validate_stage_reward_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_reward_records=stage_reward_records,
    )

    resource_transaction_ids = []

    for stage_reward_record in stage_reward_records:
        attempt_index = int(stage_reward_record["attempt_index"])
        stage_attempt_id = stage_attempt_ids[attempt_index]

        reward_transaction_ids = insert_stage_reward_resource_transactions(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            stage_attempt_id=stage_attempt_id,
            reward_gold=int(stage_reward_record["reward_gold"]),
            reward_growth_material=int(stage_reward_record["reward_growth_material"]),
            occurred_at=stage_reward_record["occurred_at"],
        )

        resource_transaction_ids.extend(reward_transaction_ids)

    return resource_transaction_ids


def save_stage_stamina_cost_transactions(
    connection: Connection,
    user_id: int,
    stage_attempt_ids: list[int],
    stage_attempt_records: list[dict[str, object]],
) -> list[int]:
    """도전 시작 시각의 스태미나 소비 거래를 호출자의 transaction에 저장한다.

    입력 위치로 도전 ID를 연결하고, 소비량이 0인 도전은 건너뛴다.
    저장된 거래 ID를 반환하며 commit·rollback은 호출자가 관리한다.

    RNG는 사용하지 않는다. ops.resource_transactions INSERT와 Trigger의 ops.user_resources 갱신은 같은
    Connection에서 수행하며 중간 실패는 caller에 전파한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        stage_attempt_ids: 저장된 도전 ID 목록. 생성 record의 입력 순서와 대응한다.
        stage_attempt_records: 입력 순서대로 저장하거나 ID와 대응시킬 도전 record 목록.

    Returns:
        소비량이 양수인 도전의 저장된 스태미나 거래 ID 목록.

    Raises:
        ValueError: ID/record 개수가 다르거나 저장할 소비량이 음수인 경우.
        KeyError: 도전 record의 필수 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if len(stage_attempt_ids) != len(stage_attempt_records):
        raise ValueError(
            "stage_attempt_ids and stage_attempt_records " "must have the same length"
        )

    resource_transaction_ids = []

    for index, stage_attempt_record in enumerate(stage_attempt_records):
        stamina_spent = int(stage_attempt_record["stamina_spent"])

        if stamina_spent == 0:
            continue

        stage_attempt_id = stage_attempt_ids[index]
        session_id = int(stage_attempt_record["session_id"])
        occurred_at = stage_attempt_record["attempted_at"]

        resource_transaction_id = insert_stage_stamina_cost_resource_transaction(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            stage_attempt_id=stage_attempt_id,
            stamina_spent=stamina_spent,
            occurred_at=occurred_at,
        )

        resource_transaction_ids.append(resource_transaction_id)

    return resource_transaction_ids


def _validate_stage_growth_retry_records(
    growth_retry_records: list[dict[str, object]],
    user_character_id_by_character_id: dict[int, int],
) -> None:
    """Stage 성장 record 전체를 DB write 전에 검사한다.

    캐릭터 ID의 보유 mapping, ``GROWTH_ACTION_TYPE_PROBABILITIES``에
    포함된 정규 성장 네 종류, 음수가 아닌 gold/material 비용을 확인한다.
    breakthrough를 포함한 비정규 종류는 ``ValueError``로 거부한다.
    입력은 변경하지 않으며 DB·RNG를 사용하지 않는다. ``power_delta`` 검증은
    event repository에 위임하며, 필요한 키 누락·정수 변환 오류는 전파한다.
    """
    for growth_retry_record in growth_retry_records:
        character_id = int(growth_retry_record["character_id"])

        if character_id not in user_character_id_by_character_id:
            raise ValueError(
                f"user_character_id not found for character_id: " f"{character_id}"
            )

        growth_type = str(growth_retry_record["growth_type"])

        if growth_type not in GROWTH_ACTION_TYPE_PROBABILITIES:
            raise ValueError(f"unsupported stage growth_type: {growth_type}")

        gold_cost = int(growth_retry_record["gold_cost"])
        growth_material_cost = int(growth_retry_record["growth_material_cost"])
        if gold_cost < 0 or growth_material_cost < 0:
            raise ValueError("growth costs must be greater than or equal to 0")


def save_stage_growth_retry_records(
    connection: Connection,
    user_id: int,
    session_id: int,
    growth_retry_records: list[dict[str, object]],
    user_character_id_by_character_id: dict[int, int],
) -> list[int]:
    """성장과 metadata의 소비 비용을 입력 순서대로 외부 transaction에 저장한다.

    전체 record의 캐릭터 mapping·정규 종류·비용을 먼저 검증하며 breakthrough는
    거부한다. 모든 record를 ``ops.growth_events``에 INSERT하고 반환 ID를
    참조해 metadata의 gold/material 비용을 resource repository에 전달한다.
    양의 비용은 ``ops.resource_transactions``의 ``growth_cost``로 저장하고
    비용 0의 거래는 생략한다. ID 목록은 record 입력 순서를 유지한다.

    전투력 전후 값과 ``ops.users.current_power``,
    ``ops.user_characters.power_contribution``은 growth trigger가 갱신하고,
    ``balance_after``와 ``ops.user_resources``는 resource trigger가 갱신한다.
    ``ops.user_characters.breakthrough_level``을 UPDATE하지 않는다.
    입력을 변경하거나 RNG를 사용하지 않으며 발생 시각 정렬과 transaction의
    begin/commit/rollback은 caller 책임이다. 중간 저장 예외도 그대로 전파한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        growth_retry_records: 대상·종류·증가량·비용·시각이 확정된 성장 재도전 record 목록.
        user_character_id_by_character_id: 캐릭터 마스터 ID → 보유 캐릭터 저장 ID mapping.

    Returns:
        입력 성장 record 순서의 growth_event_id 목록.

    Raises:
        ValueError: 캐릭터·성장 종류·증가량·비용이 잘못된 경우.
        KeyError: 성장 metadata의 필수 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    _validate_stage_growth_retry_records(
        growth_retry_records=growth_retry_records,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    growth_event_ids = []

    for growth_retry_record in growth_retry_records:
        character_id = int(growth_retry_record["character_id"])
        user_character_id = user_character_id_by_character_id[character_id]

        growth_type = str(growth_retry_record["growth_type"])

        growth_event_id = insert_growth_event(
            connection=connection,
            user_id=user_id,
            user_character_id=user_character_id,
            session_id=session_id,
            growth_type=growth_type,
            power_delta=int(growth_retry_record["power_delta"]),
            occurred_at=growth_retry_record["occurred_at"],
        )

        growth_event_ids.append(growth_event_id)

        insert_growth_cost_resource_transactions(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            growth_event_id=growth_event_id,
            gold_cost=int(growth_retry_record["gold_cost"]),
            growth_material_cost=int(growth_retry_record["growth_material_cost"]),
            occurred_at=growth_retry_record["occurred_at"],
        )

    return growth_event_ids


def generate_and_save_stage_session(
    user_id: int,
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    characters_by_id: dict[int, CharacterConfig],
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
) -> StageSessionGenerationResult:
    """기존 세션의 stage 작업을 하나의 transaction으로 실행하는 owner다.

    ``engine.begin()``의 connection과 전달받은 RNG를
    ``generate_and_save_stage_session_with_connection()``에 그대로 넘긴다.
    조회·생성·저장·진행 갱신은 하위 함수가 수행한다. participant의 tuple에서
    StageSessionGenerationResult만 반환해 기존 standalone 계약을 유지한다.
    이 wrapper는 사건 인자를 주입하지 않으므로 기본값 None의 기존 실행 경로다.
    저장 또는 commit 중 예외가 전파되면 이 transaction의 DB 변경을
    rollback한다. RNG의 소비 상태는 DB rollback으로 되돌아가지 않는다.

    하위 participant가 도전·파티·성장·재화 기록과 사용자 진행을 저장하며 기존 Trigger가 전투력·잔액을 갱신한다.

    Args:
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        player_type: 규칙에 사용할 플레이 성향.
        session_started_at: 대상 Session의 시작 시각.
        session_ended_at: 대상 Session의 종료 시각.
        stage_configs_by_id: 스테이지 ID별 진행·보상 마스터 설정.
        required_exp_by_level: 계정 레벨별 필요 누적 경험치.
        characters_by_id: 캐릭터 ID별 마스터 설정.
        interrupted_attempt_number: 수동으로 interrupted 처리할 도전 순번. None이면 강제 지정하지 않는다.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        저장과 진행 갱신을 마친 StageSessionGenerationResult.

    Raises:
        ValueError: 하위 생성·저장의 Session/상태/파티 입력 검증이 실패한 경우.
        KeyError: 필요한 마스터·상태·record 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    with engine.begin() as connection:
        result, _crash_event_id = generate_and_save_stage_session_with_connection(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            player_type=player_type,
            session_started_at=session_started_at,
            session_ended_at=session_ended_at,
            stage_configs_by_id=stage_configs_by_id,
            required_exp_by_level=required_exp_by_level,
            characters_by_id=characters_by_id,
            interrupted_attempt_number=interrupted_attempt_number,
            rng=rng,
        )

    return result


def generate_and_save_stage_session_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    characters_by_id: dict[int, CharacterConfig],
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
) -> tuple[StageSessionGenerationResult, Optional[int]]:
    """외부 transaction에 참여해 stage 생성·저장·진행 갱신을 수행한다.

    prepare에서 같은 connection으로 player/character 상태를 조회하고 같은 외부
    RNG로 세션 고정 파티와 전투 결과를 생성한다. 보유 ID는 정렬해 seed 재현성을
    유지한다. save는 RNG 없이 도전·파티를 저장한 뒤 stamina,
    reward, growth를 발생 시각순으로 저장한다. 같은 시각이면 reward/growth가
    stamina보다 먼저이며, reward와 growth 사이에서는 reward가 먼저다.

    사용자 진행 스테이지·누적 경험치·계정 레벨은 직접 갱신하고 재화 잔액과
    전투력은 DB trigger가 갱신한다. growth record는 저장 전에 정규 네 종류로
    검증하며 breakthrough를 거부하고 돌파 단계를 UPDATE하지 않는다.
    transaction을 열거나 commit·rollback하지
    않으며, 저장 예외가 발생하면 호출자가 rollback해야 한다.

    Args:
        connection: 호출자가 소유한 transaction의 연결.
        user_id: 생성할 사용자 ID.
        session_id: 이미 INSERT된 Session ID.
        player_type: 전투/파티 생성의 플레이 성향.
        session_started_at: Session 시작 시각.
        session_ended_at: 계획된 종료 시각. Crash면 실제 마지막 도전 시각으로 단축한다.
        stage_configs_by_id: Stage master 설정.
        required_exp_by_level: 레벨별 누적 경험치 기준.
        characters_by_id: 정확히 하나의 ADENA를 포함한 캐릭터 master.
        interrupted_attempt_number: 수동 중단 도전 순번. None이면 수동 중단 없음.
        rng: 파티, 전투, Crash/패배 후 행동에 공유할 외부 RNG.
        platform: 기본값 None. 사건을 주입할 때 필요한 Session 플랫폼.
        game_version_id: 기본값 None. 사건을 주입할 때 필요한 Session 버전.
        incident_rule: 기본값 None이면 Crash 추첨 없음. 설정이 있으면 비대상도
            baseline 확률로 추첨한다.

    Returns:
        (StageSessionGenerationResult, Optional Crash Event ID).
        실제 Crash면 해당 index의 저장된 Stage Attempt ID로 Crash Event를
        INSERT하고 Session의 ended_at/end_reason을 UPDATE한다. Crash가 없으면
        두 번째 값은 None이다. 수동 interrupted는 Crash Event를 만들지 않는다.

    Raises:
        ValueError: 파티/master/보상/성장 또는 Crash 사건 입력이 유효하지 않은 경우.
        SQLAlchemyError: 조회/저장/갱신이 실패한 경우. 지연 제약은 호출자의
            commit 시점에 검증되므로 이 함수 반환만으로 commit 성공을 보장하지 않는다.
    """

    prepared = prepare_stage_session_with_connection(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        player_type=player_type,
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=required_exp_by_level,
        characters_by_id=characters_by_id,
        interrupted_attempt_number=interrupted_attempt_number,
        rng=rng,
        platform=platform,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
    )
    return save_stage_session_with_connection(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        prepared=prepared,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
    )


def prepare_stage_session_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    characters_by_id: dict[int, CharacterConfig],
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
    prepared_payments: Optional[Sequence[PreparedPaymentRecord]] = None,
    allow_stage_deferral: bool = False,
    difficulty_incident_rule: Optional[dict[str, object]] = None,
) -> PreparedStageSession:
    """기존 조회·검증·파티·전투 순서의 일괄 준비 API. 저장/transaction 제어는 없다.

    공통 내부 준비가 상태 조회와 파티를 한 번만 생성한다. 1~2명 보류, 입력 복사,
    Payment 투영, 예외 및 RNG 계약은 기존과 같다. 증분 owner도 같은 준비를 사용한다.
    """
    return cast(PreparedStageSession, _prepare_stage_session_with_connection(
        connection=connection, user_id=user_id, session_id=session_id, player_type=player_type,
        session_started_at=session_started_at, session_ended_at=session_ended_at,
        stage_configs_by_id=stage_configs_by_id, required_exp_by_level=required_exp_by_level,
        characters_by_id=characters_by_id, interrupted_attempt_number=interrupted_attempt_number,
        rng=rng, platform=platform, game_version_id=game_version_id, incident_rule=incident_rule,
        prepared_payments=prepared_payments, allow_stage_deferral=allow_stage_deferral,
        difficulty_incident_rule=difficulty_incident_rule,
    ))


def _prepare_incremental_stage_session_with_connection(
    **kwargs: object,
) -> Union[PreparedStageSession, tuple[PreparedStageSession, _StageSessionExecutionContext, _StageSessionCursor]]:
    """공개 prepare와 같은 keyword 입력으로 파티와 실행 Cursor까지만 준비한다.

    보류 결과는 기존 PreparedStageSession 그대로다. 그 외에는 Result를 공유하는
    (prepared, context, cursor)를 반환한다. 전투는 아직 추첨/저장하지 않는다.
    """
    return _prepare_stage_session_with_connection(**kwargs, _incremental=True)


def _prepare_stage_session_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    player_type: str,
    session_started_at: datetime,
    session_ended_at: datetime,
    stage_configs_by_id: dict[int, StageConfig],
    required_exp_by_level: dict[int, int],
    characters_by_id: dict[int, CharacterConfig],
    interrupted_attempt_number: Optional[int],
    rng: random.Random,
    platform: Optional[str] = None,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
    prepared_payments: Optional[Sequence[PreparedPaymentRecord]] = None,
    allow_stage_deferral: bool = False,
    difficulty_incident_rule: Optional[dict[str, object]] = None,
    *,
    _incremental: bool = False,
) -> Union[PreparedStageSession, tuple[PreparedStageSession, _StageSessionExecutionContext, _StageSessionCursor]]:
    """현재 상태 조회와 기존 세션 전체 Stage 생성을 수행하며 저장하지 않는다.

    기존 파티·전투·Crash·패배 후 행동의 RNG 호출 순서를 그대로 사용한다.
    반환값은 사용자/Session ID, INSERT용 결과, 파티와 보유 ID mapping을 담는다.
    ops.users/user_resources/stage_attempts/sessions/user_characters를 SELECT하며
    INSERT/UPDATE하지 않는다. 외부 Connection의 begin/commit/rollback은 caller
    책임이다. 준비된 Payment가 있으면 사용자/Session 일치를 확인하고 gold/material
    지급 정보만 Generator에 전달한다. Payment 조회/추첨/저장은 하지 않는다.
    정상 종료는 종료 시각까지, Crash는 그 시각 전까지만 상태에 반영한다.
    독립 save는 Stage 재화만 저장하므로 Payment로 지원된 결과에는 통합 원장을
    사용해야 한다. Analysis Period owner도 이 경로를 사용한다. 저장 전 재화/성장
    상태가 달라져도 재계산하지 않으므로 caller가 준비와 저장 사이 상태를 관리한다.

    allow_stage_deferral=True이고 시작 시점의 유효 보유 캐릭터가 1~2명이면
    파티/전투/RNG 없이 빈 Stage 준비 결과를 반환한다. 잘못된 소유 mapping,
    master/획득 기록/상태/Payment는 보류로 숨기지 않는다. 입력 상태는 보존하고
    복사한 종료 예상 상태에만 Session 안의 Payment gold/material을 누적한다.
    이는 지급 저장이나 시작 재화가 아니며 실제 저장은 원본 Payment를 전달한
    통합 원장 책임이다. 0명은 기존 파티 오류이며, 3명 이상은 기존 경로를 사용한다.

    Args:
        connection: 호출자가 소유한 PostgreSQL 연결.
        user_id: 생성할 정수 사용자 ID.
        session_id: 결과 record에 사용할 저장된 정수 Session ID.
        player_type: 파티·전투·패배 후 행동을 결정하는 플레이 성향.
        session_started_at: Session 시작 datetime.
        session_ended_at: 계획 종료 datetime. Crash의 실제 종료는 결과에만 반영한다.
        stage_configs_by_id: Stage ID → StageConfig mapping.
        required_exp_by_level: 레벨 → 누적 경험치 정수 mapping.
        characters_by_id: 캐릭터 ID → CharacterConfig. ADENA가 정확히 하나 필요하다.
        interrupted_attempt_number: 수동 중단할 정수 도전 순번 또는 None.
        rng: 파티·전투·Crash·패배 후 행동에 사용할 외부 RNG.
        platform: 사건 입력에 사용할 플랫폼 str 또는 None.
        game_version_id: 사건 입력에 사용할 정수 버전 ID 또는 None.
        incident_rule: 사건 dict 또는 None. None이면 Crash 추첨 없음.
        prepared_payments: 같은 사용자/Session의 미저장 확정 결제 목록 또는 None.
            기존 모델에서 gold/material만 복사한다. 빈 목록은 기존 호출과 동일하다.
        allow_stage_deferral: True이면 유효 캐릭터 1~2명의 세션에서만 Stage를 보류한다.
            기본값 False는 기존 인원 부족 오류와 호출/RNG 순서를 유지한다.
        difficulty_incident_rule: DB의 권장 전투력 배율 사건. 전투별 실제 시작 시각에 적용한다.
            None이면 기존 호출/RNG 유지. 적 공격력의 별도 효과는 미구현이다.

    Returns:
        미저장 PreparedStageSession. 생성 결과와 mutable 목록/mapping을 그대로 담는다.

    Raises:
        ValueError: ADENA/파티/master/Session 범위/사건 등 생성 조건 위반,
            또는 준비된 결제의 사용자/Session 불일치나 지급 값이 잘못된 경우.
        KeyError: 필요한 master 또는 record 키 누락. 하위 함수 예외는 전파한다.
        SQLAlchemyError: 상태 조회 실패. 예외 전에 소비한 RNG는 되돌리지 않는다.
    """
    payment_grants = []
    for payment in prepared_payments or ():
        if payment.user_id != user_id or payment.session_id != session_id:
            raise ValueError("prepared payment must match user_id and session_id")
        payment_grants.append(StagePaymentGrant(
            paid_at=payment.paid_at,
            gold=payment.grant_gold,
            growth_material=payment.grant_material,
        ))

    player_state = fetch_player_simulation_state(
        connection=connection,
        user_id=user_id,
    )
    (
        breakthrough_level_by_character_id,
        power_contribution_by_character_id,
        user_character_id_by_character_id,
        acquired_at_by_character_id,
    ) = fetch_user_character_state(
        connection=connection,
        user_id=user_id,
    )

    adena_character_ids = [
        character_id
        for character_id, config in characters_by_id.items()
        if config.character_code == "ADENA"
    ]
    if len(adena_character_ids) != 1:
        raise ValueError("characters_by_id must contain exactly one ADENA")

    if allow_stage_deferral:
        owned_ids = set(user_character_id_by_character_id)
        if not owned_ids.issubset(acquired_at_by_character_id):
            raise ValueError("acquired_at is missing for owned characters")
        if any(not isinstance(acquired_at_by_character_id[cid], datetime) for cid in owned_ids):
            raise ValueError("character acquired_at must be a datetime")
        try:
            eligible_ids = [cid for cid in owned_ids if acquired_at_by_character_id[cid] <= session_started_at]
        except TypeError as error:
            raise ValueError("character acquired_at must be comparable with session start") from error
        if 1 <= len(eligible_ids) < 3:
            if any(set(mapping) != owned_ids for mapping in (
                breakthrough_level_by_character_id, power_contribution_by_character_id,
                acquired_at_by_character_id,
            )):
                raise ValueError("owned character state mappings must contain the same character IDs")
            stored_ids = list(user_character_id_by_character_id.values())
            if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
                   for value in list(owned_ids) + stored_ids) or len(set(stored_ids)) != len(stored_ids):
                raise ValueError("owned character IDs must be positive and uniquely mapped")
            if any(not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None
                   for value in (session_started_at, session_ended_at)):
                raise ValueError("deferred Stage session times must be timezone-aware datetimes")
            if session_ended_at < session_started_at:
                raise ValueError("session_ended_at must not be earlier than session_started_at")
            for cid in owned_ids:
                if cid not in characters_by_id or characters_by_id[cid].character_id != cid:
                    raise ValueError("character master is missing or mismatched for owned characters")
                acquired_at = acquired_at_by_character_id[cid]
                released_at = characters_by_id[cid].released_at
                if any(not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None
                       for value in (acquired_at, released_at)) or acquired_at < released_at:
                    raise ValueError("character acquisition must be timezone-aware and not precede release")
                level = breakthrough_level_by_character_id[cid]
                power = power_contribution_by_character_id[cid]
                if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= MAX_BREAKTHROUGH_LEVEL:
                    raise ValueError("invalid breakthrough level for owned character")
                if isinstance(power, bool) or not isinstance(power, int) or power < 0:
                    raise ValueError("invalid power contribution for owned character")
            if player_type not in ADENA_PARTY_SELECTION_PROBABILITIES:
                raise ValueError(f"unsupported player_type: {player_type}")
            if player_state.current_stage_id not in stage_configs_by_id:
                raise ValueError("current_stage_id must exist in stage_configs_by_id")
            if any(value < 0 for value in (
                player_state.current_stamina, player_state.current_gold, player_state.current_growth_material,
            )):
                raise ValueError("Stage resource balances must be non-negative")
            if determine_account_level(player_state.account_exp_total, required_exp_by_level) != player_state.account_level:
                raise ValueError("account_level does not match account_exp_total")
            for payment in prepared_payments or ():
                if (
                    not isinstance(payment.paid_at, datetime)
                    or payment.paid_at.tzinfo is None or payment.paid_at.utcoffset() is None
                ):
                    raise ValueError("payment grant paid_at must be timezone-aware")
                if not session_started_at <= payment.paid_at <= session_ended_at:
                    raise ValueError("payment grant falls outside session time")
                if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in (
                    payment.grant_diamonds, payment.grant_gold, payment.grant_material, payment.grant_tickets,
                )):
                    raise ValueError("payment grant amounts must be non-negative integers")
            updated_state = copy_player_simulation_state(player_state)
            # 전투/성장 소비가 없으므로 종료 예상 잔액만 계산한다. 원본 상태/DB 지급은 변경하지 않는다.
            updated_state.current_gold += sum(grant.gold for grant in payment_grants)
            updated_state.current_growth_material += sum(grant.growth_material for grant in payment_grants)
            return PreparedStageSession(
                user_id=user_id, session_id=session_id, party_character_ids=[],
                user_character_id_by_character_id=user_character_id_by_character_id.copy(),
                result=StageSessionGenerationResult(
                    stage_attempt_records=[], updated_player_state=updated_state,
                    party_power_snapshots=[], growth_retry_records=[],
                    updated_power_contribution_by_character_id=power_contribution_by_character_id.copy(),
                    updated_breakthrough_level_by_character_id=breakthrough_level_by_character_id.copy(),
                ),
            )

    party_character_ids, party_power_snapshot, has_adena_bonus = (
        generate_stage_session_party(
            player_type=player_type,
            owned_character_ids=sorted(user_character_id_by_character_id),
            session_started_at=session_started_at,
            acquired_at_by_character_id=acquired_at_by_character_id,
            power_contribution_by_character_id=power_contribution_by_character_id,
            adena_character_id=adena_character_ids[0],
            rng=rng,
        )
    )
    generate = _create_stage_session_execution if _incremental else generate_stage_attempts_for_session
    generated = generate(
        session_id=session_id,
        player_type=player_type,
        session_started_at=session_started_at,
        session_ended_at=session_ended_at,
        player_state=player_state,
        stage_configs_by_id=stage_configs_by_id,
        required_exp_by_level=required_exp_by_level,
        party_character_ids=party_character_ids,
        power_contribution_by_character_id=party_power_snapshot,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        has_adena_bonus=has_adena_bonus,
        interrupted_attempt_number=interrupted_attempt_number,
        rng=rng,
        platform=platform,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
        **({"payment_grants": payment_grants} if payment_grants else {}),
        **({"difficulty_incident_rule": difficulty_incident_rule}
           if difficulty_incident_rule is not None else {}),
    )

    if _incremental:
        context, cursor = generated
        result = cursor.result
    else:
        result = generated
    prepared = PreparedStageSession(
        user_id=user_id,
        session_id=session_id,
        result=result,
        party_character_ids=party_character_ids,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )
    return (prepared, context, cursor) if _incremental else prepared


def save_stage_session_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    prepared: PreparedStageSession,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
) -> tuple[StageSessionGenerationResult, Optional[int]]:
    """미저장 Stage 결과를 기존 helper/Trigger로 저장한다. RNG를 소비하지 않는다.

    기존 participant의 검증·INSERT·Crash 갱신·시간순 재화 저장·진행 갱신을
    그대로 수행한다. 이 독립 wrapper는 Stage만 저장한다. Analysis Period owner는
    기록 저장과 통합 원장을 직접 호출하여 확정 Payment/Mission을 함께 저장한다.
    begin/commit/rollback은 caller 책임이다. 반환 계약도 기존 participant와 같다.

    ops.stage_attempts/stage_party_members/crash_events/growth_events/
    resource_transactions를 INSERT하고 ops.sessions/users를 UPDATE한다.
    Trigger가 ops.user_resources, ops.user_characters와 사용자 전투력을 갱신한다.
    성장에는 정규 네 종류만 허용하며 breakthrough_level은 갱신하지 않는다.
    Stage 재화 이벤트만 시각순 저장한다. 같은 시각은 reward → growth → stamina,
    같은 종류/시각은 입력 순서다. prepare 뒤 변한 DB 잔액으로 재생성하지 않는다.

    Args:
        connection: 호출자가 소유한 PostgreSQL 연결과 transaction.
        user_id: prepared.user_id와 일치해야 하는 정수 사용자 ID.
        session_id: prepared.session_id와 일치해야 하는 정수 Session ID.
        prepared: prepare가 반환한 미저장 PreparedStageSession.
        game_version_id: 실제 Crash 저장 시 필요한 정수 버전 ID, 기본값 None.
        incident_rule: 실제 Crash 저장 시 crash_code를 제공할 사건 dict, 기본값 None.

    Returns:
        (동일한 StageSessionGenerationResult, 저장된 정수 Crash Event ID 또는 None).
        수동 interrupted는 Crash Event를 만들지 않는다. 중복 저장 방지는 하지 않는다.

    Raises:
        ValueError: 준비 context 불일치, 잘못된 파티/보상/성장 또는 Crash 인자 누락.
        KeyError: 준비 결과 또는 사건의 필수 키 누락.
        SQLAlchemyError: 저장·갱신·Trigger 검증 실패. 중간 write는 caller가 rollback한다.
            지연 제약은 caller의 commit 시 검증되어 반환만으로 성공을 보장하지 않는다.
    """
    saved_records = save_stage_session_records_with_connection(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        prepared=prepared,
        game_version_id=game_version_id,
        incident_rule=incident_rule,
    )
    result = save_stage_session_resources_with_connection(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        saved_records=saved_records,
    )
    return result, saved_records.crash_event_id


def _save_stage_session_crash(
    connection: Connection,
    prepared: PreparedStageSession,
    stage_attempt_ids: list[int],
    game_version_id: Optional[int],
    incident_rule: Optional[dict[str, object]],
) -> Optional[int]:
    """기존 기록 경로의 Crash 저장 순서/검증을 공유한다. 경제 효과는 없다."""
    result, user_id, session_id = prepared.result, prepared.user_id, prepared.session_id
    crash_event_id: Optional[int] = None

    if result.crash_attempt_index is not None:
        if game_version_id is None or incident_rule is None:
            raise ValueError(
                "game_version_id and incident_rule are required when crash occurs"
            )

        crash_record = result.stage_attempt_records[result.crash_attempt_index]

        update_session_after_crash(
            connection=connection,
            session_id=session_id,
            crashed_at=crash_record["ended_at"],
        )

        # 저장된 Session의 실제 플랫폼/버전과 전투 종료 시각으로 원래 확률
        # 분기를 재현한다. Session 시작 시각이나 확률 숫자로 원인을 추측하지 않는다.
        session = connection.execute(text("""
            SELECT platform, game_version_id FROM ops.sessions
            WHERE session_id=:session_id AND user_id=:user_id
        """), dict(session_id=session_id, user_id=user_id)).mappings().one()
        crash_code = determine_crash_code(
            platform=session["platform"],
            game_version_id=session["game_version_id"],
            stage_id=crash_record["stage_id"],
            occurred_at=crash_record["ended_at"],
            incident_rule=incident_rule,
        )

        crash_event_id = insert_crash_event(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            stage_attempt_id=stage_attempt_ids[result.crash_attempt_index],
            game_version_id=game_version_id,
            occurred_at=crash_record["ended_at"],
            crash_code=crash_code,
        )

    return crash_event_id


def _close_incremental_stage_records(
    connection: Connection,
    storage: _IncrementalStageRecordsCursor,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
) -> SavedStageSessionRecords:
    """모든 시작 기록과 Stage 최종화 뒤 기록 입력을 닫는다. 반복 호출은 SQL 없는 캐시다."""
    _check_incremental_stage_connection(connection, storage)
    if storage.closed:
        return storage.records
    if (storage.cursor.phase is not _StageSessionPhase.FINALIZED or storage.cursor.pending_attempt is not None
            or len(storage.records.stage_attempt_ids) != len(storage.cursor.result.stage_attempt_records)):
        raise RuntimeError("incremental Stage records require all attempts saved and finalized")
    try:
        prepared, ids = storage.records.prepared, storage.records.stage_attempt_ids
        _validate_stage_growth_retry_records(prepared.result.growth_retry_records,
            prepared.user_character_id_by_character_id)
        crash_id = _save_stage_session_crash(connection, prepared, ids, game_version_id, incident_rule)
        _validate_stage_reward_records(ids, prepared.result.stage_reward_records)
        storage.records = SavedStageSessionRecords(prepared, ids, crash_id)
        storage.closed = True
        return storage.records
    except Exception:
        _fail_incremental_stage_storage(storage)
        raise


def save_stage_session_records_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    prepared: PreparedStageSession,
    game_version_id: Optional[int] = None,
    incident_rule: Optional[dict[str, object]] = None,
) -> SavedStageSessionRecords:
    """Stage Attempt/Party/Crash와 실제 Crash Session 종료만 저장한다.

    기존 검증·INSERT 순서를 유지한다. 성장 metadata는 기록 저장 전에 검증하고,
    보상 index는 기록/Crash 저장 뒤 검증한다. 재화 잔액이나 최종 준비 잔액을
    지급/덮어쓰기 하지 않으므로 미저장 Payment가 포함된 준비 결과도 전달할 수 있다.

    ops.stage_attempts/stage_party_members/crash_events를 INSERT하고 실제 Crash만
    ops.sessions의 ended_at/end_reason을 UPDATE한다. Party 3명과 Crash 참조는
    기존 지연 Trigger의 검증 대상이다. 성장/재화 Trigger는 실행하지 않는다.
    다음 단계도 같은 외부 Connection/transaction에서 실행해야 한다.

    Args:
        connection: 호출자가 관리하는 Connection과 사용자 transaction.
        user_id: prepared.user_id와 일치해야 하는 사용자 ID.
        session_id: prepared.session_id와 일치해야 하는 Session ID.
        prepared: 변경하지 않고 저장할 Stage 준비 결과.
        game_version_id: 실제 Crash 저장에 필요한 버전 ID.
        incident_rule: 실제 Crash 저장에 필요한 crash_code 설정.

    Returns:
        준비 결과, 입력 순서의 Stage Attempt ID 목록, Crash ID를 묶은 결과.
        실제 Crash가 아니면 Crash ID는 None이며 정상 Session 종료는 변경하지 않는다.
        반환만으로 commit이나 재화/진행 저장 완료를 보장하지 않는다.

    Raises:
        ValueError: 준비 context/파티/성장/보상 또는 Crash 인자가 잘못된 경우.
        KeyError: 준비 결과 또는 사건의 필수 키 누락.
        SQLAlchemyError: 기록 INSERT/Session UPDATE/제약 검증 실패.
            RNG와 begin/commit/rollback/savepoint는 사용하지 않고 예외를 전파한다.
            중간 write와 이후 단계 실패의 rollback은 호출자 책임이다.
    """
    if prepared.user_id != user_id or prepared.session_id != session_id:
        raise ValueError("prepared stage session must match user_id and session_id")
    result = prepared.result
    party_character_ids = prepared.party_character_ids
    user_character_id_by_character_id = prepared.user_character_id_by_character_id

    _validate_stage_growth_retry_records(
        growth_retry_records=result.growth_retry_records,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )
    stage_attempt_ids = save_stage_attempts_with_party(
        connection=connection,
        stage_attempt_records=result.stage_attempt_records,
        party_character_ids=party_character_ids,
        party_power_snapshots=result.party_power_snapshots,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    crash_event_id = _save_stage_session_crash(
        connection, prepared, stage_attempt_ids, game_version_id, incident_rule,
    )

    _validate_stage_reward_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_reward_records=result.stage_reward_records,
    )

    return SavedStageSessionRecords(
        prepared=prepared,
        stage_attempt_ids=stage_attempt_ids,
        crash_event_id=crash_event_id,
    )


def save_stage_session_resources_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    saved_records: SavedStageSessionRecords,
) -> StageSessionGenerationResult:
    """기록 저장 결과의 ID로 Stage 재화/성장과 진행 상태만 저장한다.

    보상/성장/스태미나는 기존과 같은 시각순이며 동시각 reward → growth → stamina,
    같은 종류/시각은 입력 순서다. 성장 INSERT 후 해당 ID로 비용을 저장한다.
    ops.growth_events/resource_transactions INSERT의 Trigger가 전투력/재화를
    갱신하고, 마지막에 ops.users의 진행 Stage/경험치/레벨만 UPDATE한다.
    준비 결과의 최종 잔액/전투력을 DB에 직접 덮어쓰지 않는다.

    Payment 지급은 저장하지 않는다. 미저장 Payment에 의존한 성장은 이 단계만으로
    저장할 수 없으며 통합 원장 경로를 사용해야 한다. 원장 뒤 이 함수를 다시
    호출하면 Stage 보상/비용이 중복되므로 함께 호출하지 않는다. 기록 저장 함수와 같은 외부
    Connection/transaction에서 사용하고 prepared/ID 목록을 중간에 변경하지 않는다.
    별도 SELECT나 RNG/transaction 관리, 중복 실행 방지는 수행하지 않는다.

    Args:
        connection: 기록 저장과 공유할 호출자 소유 Connection.
        user_id: 저장 결과의 prepared.user_id와 일치하는 사용자 ID.
        session_id: 저장 결과의 prepared.session_id와 일치하는 Session ID.
        saved_records: 기록 저장 함수가 반환한 원래 준비 결과와 ID 매핑.

    Returns:
        동일한 StageSessionGenerationResult. commit 성공을 뜻하지 않는다.

    Raises:
        ValueError: context/ID 매핑 또는 성장/보상 metadata가 잘못된 경우.
        KeyError: 준비 데이터 필수 키 누락.
        SQLAlchemyError: 재화/성장/진행 저장이나 Trigger 검증 실패.
            commit/rollback/savepoint는 만들지 않으며 호출자가 기록까지 함께 rollback한다.
    """
    prepared = saved_records.prepared
    if prepared.user_id != user_id or prepared.session_id != session_id:
        raise ValueError("prepared stage session must match user_id and session_id")
    result = prepared.result
    stage_attempt_ids = saved_records.stage_attempt_ids
    user_character_id_by_character_id = prepared.user_character_id_by_character_id
    if len(stage_attempt_ids) != len(result.stage_attempt_records):
        raise ValueError("saved stage attempt IDs must match prepared stage attempt count")
    if len(set(stage_attempt_ids)) != len(stage_attempt_ids) or any(
        isinstance(attempt_id, bool) or not isinstance(attempt_id, int) or attempt_id <= 0
        for attempt_id in stage_attempt_ids
    ):
        raise ValueError("saved stage attempt IDs must be unique positive integers")
    _validate_stage_growth_retry_records(
        growth_retry_records=result.growth_retry_records,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )
    _validate_stage_reward_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_reward_records=result.stage_reward_records,
    )

    events = [
        (record["attempted_at"], 1, "stamina", index)
        for index, record in enumerate(result.stage_attempt_records)
    ]
    events.extend(
        (record["occurred_at"], 0, "reward", record)
        for record in result.stage_reward_records
    )
    events.extend(
        (record["occurred_at"], 0, "growth", record)
        for record in result.growth_retry_records
    )
    # Stable sort also preserves input order among growth records at the same time.
    events.sort(key=lambda event: (event[0], event[1]))

    for _, _, event_type, payload in events:
        if event_type == "stamina":
            save_stage_stamina_cost_transactions(
                connection=connection,
                user_id=user_id,
                stage_attempt_ids=[stage_attempt_ids[payload]],
                stage_attempt_records=[result.stage_attempt_records[payload]],
            )
        elif event_type == "reward":
            # Keep the original attempt_index and the full returned ID mapping.
            save_stage_reward_transactions(
                connection=connection,
                user_id=user_id,
                session_id=session_id,
                stage_attempt_ids=stage_attempt_ids,
                stage_reward_records=[payload],
            )
        else:
            save_stage_growth_retry_records(
                connection=connection,
                user_id=user_id,
                session_id=session_id,
                growth_retry_records=[payload],
                user_character_id_by_character_id=user_character_id_by_character_id,
            )

    updated_state = result.updated_player_state

    update_player_progress_state(
        connection=connection,
        user_id=user_id,
        current_stage_id=updated_state.current_stage_id,
        account_exp_total=updated_state.account_exp_total,
        account_level=updated_state.account_level,
    )

    return result
