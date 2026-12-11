from sqlalchemy import (
    text,
    update
)
from sqlalchemy.engine import Connection
from src.db_tables import users

from src.models.user_models import PlayerSimulationState


def fetch_player_simulation_state(
    connection: Connection,
    user_id: int,
) -> PlayerSimulationState:
    """사용자의 현재 진행·자원·전투 이력을 시뮬레이션 상태로 조회한다.

    ops.users/user_resources/stage_attempts/sessions를 SELECT한다. 같은 외부 Connection만 사용하며
    DB 변경이나 commit/rollback은 없다.

    Args:
        connection: 호출자가 transaction을 관리하는 SQLAlchemy 연결.
        user_id: 상태를 조회할 양의 사용자 ID.

    Returns:
        현재 스테이지와 전투력, 클리어 스테이지, 스테이지별 도전 횟수,
        스태미나·골드·성장 재료, 계정 경험치와 레벨을 담은
        ``PlayerSimulationState``.

    Raises:
        ValueError: 사용자 ID가 양수가 아니거나 사용자가 없거나 필수 사용자
            자원 중 하나라도 없는 경우.
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    if user_id <= 0:
        raise ValueError("user_id must be positive")

    user_query = text(
        """
        SELECT
            u.current_stage_id,
            u.current_power,
            u.account_exp_total,
            u.account_level
        FROM ops.users AS u
        WHERE u.user_id = :user_id
        """
    )

    resource_query = text(
        """
        SELECT
            resource_type,
            balance
        FROM ops.user_resources
        WHERE user_id = :user_id
        AND resource_type IN (
            'stamina',
            'gold',
            'growth_material'
        )
        """
    )

    stage_query = text(
        """
        SELECT DISTINCT
            sa.stage_id
        FROM ops.stage_attempts AS sa
        JOIN ops.sessions AS s
            ON sa.session_id = s.session_id
        WHERE s.user_id = :user_id
        AND sa.result = 'win'
        ORDER BY sa.stage_id
        """
    )

    attempt_query = text(
        """
        SELECT
            sa.stage_id,
            COUNT(*) AS attempt_count
        FROM ops.stage_attempts AS sa
        JOIN ops.sessions AS s
            ON sa.session_id = s.session_id
        WHERE s.user_id = :user_id
        GROUP BY sa.stage_id
        """
    )

    user_result = connection.execute(
        user_query,
        {"user_id": user_id},
    )

    user_row = user_result.mappings().one_or_none()

    if user_row is None:
        raise ValueError("user not found")

    resource_result = connection.execute(
        resource_query,
        {"user_id": user_id},
    )
    resource_rows = resource_result.mappings().all()

    resource = {
        row["resource_type"]: row["balance"]
        for row in resource_rows
    }

    required_resources = {
        "stamina",
        "gold",
        "growth_material",
    }

    if not required_resources.issubset(resource):
        raise ValueError("required user resources are missing")

    stage_result = connection.execute(
        stage_query,
        {"user_id": user_id},
    ).mappings().all()

    cleared_stage_ids = [
        row["stage_id"]
        for row in stage_result
    ]

    attempt_result = connection.execute(
        attempt_query,
        {"user_id": user_id},
    )

    attempt_rows = attempt_result.mappings().all()

    attempt_counts_by_stage_id = {
        row["stage_id"]: row["attempt_count"]
        for row in attempt_rows
    }

    return PlayerSimulationState(
        current_stage_id=user_row["current_stage_id"],
        cleared_stage_ids=cleared_stage_ids,
        attempt_counts_by_stage_id=attempt_counts_by_stage_id,
        current_stamina=resource["stamina"],
        user_power=user_row["current_power"],
        current_gold=resource["gold"],
        current_growth_material=resource["growth_material"],
        account_exp_total=user_row["account_exp_total"],
        account_level=user_row["account_level"],
    )


def insert_stage_attempt_records(
    connection: Connection,
    stage_attempt_records: list[dict[str, object]],
    session_ids: list[int],
) -> list[int]:
    """외부 transaction에서 스테이지 도전을 저장하고 ID를 반환한다.

    입력 record와 세션 ID를 같은 인덱스로 연결해 순차 삽입한다. 전달받은
    ``connection``의 트랜잭션을 직접 commit하거나 rollback하지 않는다.

    INSERT 대상은 ops.stage_attempts이며 RNG는 사용하지 않는다.

    Args:
        connection: 세션·파티 저장과 공유할 SQLAlchemy 연결 객체.
        stage_attempt_records: ``stage_id``, 도전·종료 시각, 결과, 전투력
            스냅샷, 최초 여부, 도전 번호와 소비 스태미나를 가진 record 목록.
        session_ids: 각 record와 같은 순서로 대응하는 저장된 세션 ID 목록.

    Returns:
        입력 record 순서에 대응하는 생성된 ``stage_attempt_id`` 목록. 두 입력이
        모두 비어 있으면 빈 목록.

    Raises:
        ValueError: record와 세션 ID 목록의 길이가 다른 경우.
        SQLAlchemyError: INSERT 또는 생성 ID 조회가 실패한 경우.
    """

    if stage_attempt_records == [] and session_ids == []:
        return []

    if len(stage_attempt_records) != len(session_ids):
        raise ValueError(
            "stage_attempt_records and session_ids must have the same length"
        )

    query = text(
        """
            INSERT INTO ops.stage_attempts(
                session_id,
                stage_id,
                attempted_at,
                ended_at,
                result,
                user_power_snapshot,
                recommended_power_snapshot,
                is_first_attempt,
                attempt_number,
                stamina_spent
            )
            VALUES(
                :session_id,
                :stage_id,
                :attempted_at,
                :ended_at,
                :result,
                :user_power_snapshot,
                :recommended_power_snapshot,
                :is_first_attempt,
                :attempt_number,
                :stamina_spent
            )
            RETURNING stage_attempt_id

        """
    )

    stage_attempt_ids = []

    for index, stage_attempt_record in enumerate(stage_attempt_records):
        params = {
            **stage_attempt_record,
            "session_id": session_ids[index],
        }

        stage_attempt_id = connection.execute(query, params).scalar_one()

        stage_attempt_ids.append(stage_attempt_id)

    return stage_attempt_ids


def insert_stage_party_member_records(
    connection: Connection,
    party_member_records: list[dict[str, object]],
) -> None:
    """외부 transaction에서 도전 파티 구성원을 일괄 저장한다.

    ops.stage_party_members에 INSERT한다. 파티 소유권/3인 구성은 관련 Trigger가
    검증하며, commit/rollback은 caller 책임이다.

    Args:
        connection: 세션·캐릭터·도전 저장과 공유하는 SQLAlchemy 연결.
        party_member_records: ``stage_attempt_id``, 슬롯 번호, 보유 캐릭터
            ID와 전투력 스냅샷을 담은 레코드 목록.

    Returns:
        반환값 없음. 입력이 비어 있으면 데이터베이스에 접근하지 않는다.

    Raises:
        SQLAlchemyError: 일괄 INSERT가 실패한 경우.
    """

    if not party_member_records:
        return

    query = text(
        """
            INSERT INTO ops.stage_party_members(
                stage_attempt_id,
                slot_number,
                user_character_id,
                character_power_snapshot
            )
            VALUES(
                :stage_attempt_id,
                :slot_number,
                :user_character_id,
                :character_power_snapshot
            )
        """
    )

    connection.execute(query, party_member_records)

def update_player_progress_state(
    connection: Connection,
    user_id: int,
    current_stage_id: int,
    account_exp_total: int,
    account_level: int,
) -> None:
    """호출자의 transaction에서 진행 스테이지·누적 경험치·계정 레벨을 갱신한다.

    재화 잔액과 전투력은 변경하지 않으며 commit·rollback은 호출자가 관리한다.
    사용자 행이 없으면 ``ValueError``를 발생시킨다.

    UPDATE 대상은 ops.users이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        current_stage_id: 갱신할 현재 진행 스테이지 ID.
        account_exp_total: 갱신할 누적 계정 경험치.
        account_level: 갱신할 계정 레벨.

    Raises:
        ValueError: 갱신할 사용자 행이 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        update(users)
        .where(users.c.user_id == user_id)
        .values(
            current_stage_id=current_stage_id,
            account_exp_total=account_exp_total,
            account_level=account_level,
        )
        .returning(users.c.user_id)
    )

    updated_user_id = connection.execute(query).scalar_one_or_none()

    if updated_user_id is None:
        raise ValueError(f"user not found: user_id={user_id}")
