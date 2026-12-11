from datetime import datetime

from sqlalchemy import (
    text,
    update,
)
from sqlalchemy.engine import Connection
from src.db_tables import user_characters


def insert_initial_user_character_records(
    connection: Connection,
    user_character_records: list[dict[str, object]],
) -> list[int]:
    """외부 트랜잭션에서 초기 보유 캐릭터를 입력 순서대로 저장한다.

    ops.user_characters에 INSERT한다. RNG를 사용하거나 별도 transaction을 열지 않으며 저장 실패는 호출자에게 전파한다.

    Args:
        connection: 상위 저장 작업이 트랜잭션을 관리하는 SQLAlchemy 연결.
        user_character_records: 입력 순서대로 저장할 보유 캐릭터 레코드.
            입력 레코드는 변경하지 않는다.

    Returns:
        입력 순서에 대응하는 생성된 ``user_character_id`` 목록. 입력이
        비어 있으면 데이터베이스에 접근하지 않고 빈 목록.

    Raises:
        SQLAlchemyError: INSERT 또는 생성 ID 조회가 실패한 경우.
    """
    if not user_character_records:
        return []

    query = text(
        """
            INSERT INTO ops.user_characters(
                user_id,
                character_id,
                acquired_at,
                acquisition_source,
                breakthrough_level,
                power_contribution
            )
            VALUES(
                :user_id,
                :character_id,
                :acquired_at,
                :acquisition_source,
                :breakthrough_level,
                :power_contribution
            )
            RETURNING user_character_id
        """
    )

    user_character_ids = []

    for user_character in user_character_records:
        user_character_id = connection.execute(query, user_character).scalar_one()

        user_character_ids.append(user_character_id)

    return user_character_ids


def insert_gacha_user_character(
    connection: Connection,
    user_id: int,
    character_id: int,
    acquired_at: datetime,
    acquisition_source: str,
    power_contribution: int,
) -> int:
    """신규 gacha 캐릭터를 돌파 0으로 저장하고 생성 ID를 반환한다.

    ops.user_characters에 INSERT한다. 외부 Connection을 사용하며 commit/rollback은 호출자 책임이다. 사용자
    current_power는 직접 갱신하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        character_id: 대상 캐릭터의 마스터 ID.
        acquired_at: 캐릭터 획득 시각.
        acquisition_source: 캐릭터 획득 원인 코드.
        power_contribution: 신규 보유 캐릭터의 초기 전투력 기여도.

    Returns:
        생성된 user_character_id.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = text(
        """
            INSERT INTO ops.user_characters(
                user_id,
                character_id,
                acquired_at,
                acquisition_source,
                breakthrough_level,
                power_contribution
            )
            VALUES(
                :user_id,
                :character_id,
                :acquired_at,
                :acquisition_source,
                :breakthrough_level,
                :power_contribution
            )
            RETURNING user_character_id
        """
    )

    insert_value = {
        "user_id": user_id,
        "character_id": character_id,
        "acquired_at": acquired_at,
        "acquisition_source": acquisition_source,
        "breakthrough_level": 0,
        "power_contribution": power_contribution,
    }

    user_character_id = connection.execute(query, insert_value).scalar_one()

    return int(user_character_id)


def update_user_character_breakthrough_level(
    connection: Connection,
    user_character_id: int,
    breakthrough_level_before: int,
    breakthrough_level_after: int,
) -> None:
    """기존 돌파 단계가 일치하는 보유 캐릭터의 단계만 외부 transaction에서 갱신한다.

    전투력은 변경하지 않는다. 일치하는 행이 없으면 ID 조회에서 예외가
    발생하며 commit·rollback은 호출자가 관리한다.

    UPDATE 대상은 ops.user_characters이며 RNG는 사용하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_character_id: 대상 보유 캐릭터의 저장 ID.
        breakthrough_level_before: UPDATE 조건으로 확인할 기존 돌파 단계.
        breakthrough_level_after: 소환 또는 갱신 이후의 돌파 단계.

    Raises:
        NoResultFound: ID와 기존 돌파 단계가 일치하는 행이 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    query = (
        update(user_characters)
        .where(
            user_characters.c.user_character_id == user_character_id,
            user_characters.c.breakthrough_level == breakthrough_level_before,
        )
        .values(
            breakthrough_level=breakthrough_level_after,
        )
        .returning(user_characters.c.user_character_id)
    )

    connection.execute(query).scalar_one()


def fetch_user_character_state(
    connection: Connection,
    user_id: int,
) -> tuple[
    dict[int, int],
    dict[int, int],
    dict[int, int],
    dict[int, datetime],
]:
    """사용자의 보유 캐릭터 상태를 캐릭터 ID별 mapping으로 조회한다.

    ops.user_characters만 SELECT한다. 외부 transaction을 관리하거나 상태를 변경하지 않으며 미보유이면 네 mapping 모두
    비어 있다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.

    Returns:
        돌파 단계, 전투력 기여도, 보유 캐릭터 ID, 획득 시각
        mapping 순서의 tuple.

    Raises:
        SQLAlchemyError: 조회 또는 행 잠금이 실패한 경우. 호출자에게 전파한다.
    """
    query = text(
        """
            SELECT
                user_character_id,
                character_id,
                breakthrough_level,
                power_contribution,
                acquired_at
            FROM
                ops.user_characters
            WHERE
                user_id = :user_id
        """
    )

    user_characters = connection.execute(
        query,
        {"user_id": user_id},
    ).mappings().all()

    breakthrough_level_by_character_id = {}
    power_contribution_by_character_id = {}
    user_character_id_by_character_id = {}
    acquired_at_by_character_id = {}

    for user_character in user_characters:
        character_id = user_character["character_id"]
        breakthrough_level_by_character_id[character_id] = user_character[
            "breakthrough_level"
        ]
        power_contribution_by_character_id[character_id] = user_character[
            "power_contribution"
        ]
        user_character_id_by_character_id[character_id] = user_character[
            "user_character_id"
        ]
        acquired_at_by_character_id[character_id] = user_character[
            "acquired_at"
        ]

    return (
        breakthrough_level_by_character_id,
        power_contribution_by_character_id,
        user_character_id_by_character_id,
        acquired_at_by_character_id,
    )
