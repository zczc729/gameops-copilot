import random
from datetime import datetime
from typing import Optional

from sqlalchemy.engine import Connection

from src.repositories.growth_event_repository import insert_growth_event
from src.generators.growth_action_generator import (
    generate_daily_growth_action,
)
from src.repositories.resource_repository import insert_growth_cost_resource_transactions
from src.repositories.stage_attempt_repository import (
    fetch_player_simulation_state,
)
from src.repositories.user_character_repository import (
    fetch_user_character_state,
)


def save_daily_growth_action(
    connection: Connection,
    user_id: int,
    session_id: int,
    growth_action: dict[str, object],
) -> int:
    """Daily Growth event와 metadata의 소비 비용을 외부 transaction에 저장한다.

    ``ops.growth_events``에 INSERT한 ID를 참조해 골드·성장 재료 비용을
    ``ops.resource_transactions``에 ``growth_cost``로 저장한다. 비용 0의
    거래는 repository가 생략한다. ``ops.apply_growth_event()`` trigger가
    전투력 전후 값과 ``ops.users.current_power``,
    ``ops.user_characters.power_contribution``을 갱신하고,
    ``ops.apply_resource_transaction()``이 ``balance_after``와
    ``ops.user_resources``를 갱신한다. 돌파 단계를 UPDATE하지 않는다.

    정규 종류 선택·재화 가용성 판정은 generator 책임이다. 이 함수는
    metadata를 변경하지 않고 RNG를 사용하지 않는다. 같은 Connection을
    두 저장에 전달하며 begin/commit/rollback을 수행하지 않는다. 비용 저장
    등 중간 실패가 전파되면 caller가 event와 trigger 변경까지 rollback해야 한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        growth_action: 대상·종류·전투력·비용·시각이 확정된 일일 성장 metadata.

    Returns:
        저장한 ``growth_event_id``.

    Raises:
        KeyError: metadata에 필요한 키가 없는 경우.
        ValueError: repository가 성장 종류·증가량 또는 비용을 거부한 경우.
        SQLAlchemyError: INSERT나 DB 제약/trigger 처리가 실패한 경우.
    """
    growth_event_id = insert_growth_event(
        connection=connection,
        user_id=user_id,
        user_character_id=growth_action["user_character_id"],
        session_id=session_id,
        growth_type=growth_action["growth_type"],
        power_delta=growth_action["power_delta"],
        occurred_at=growth_action["occurred_at"],
    )

    insert_growth_cost_resource_transactions(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        growth_event_id=growth_event_id,
        gold_cost=growth_action["gold_cost"],
        growth_material_cost=growth_action["growth_material_cost"],
        occurred_at=growth_action["occurred_at"],
    )

    return growth_event_id


def generate_and_save_daily_growth_action_with_connection(
    connection: Connection,
    user_id: int,
    session_id: int,
    player_type: str,
    has_current_stage_loss: bool,
    occurred_at: datetime,
    rng: random.Random,
    is_long_stay: bool = False,
) -> Optional[int]:
    """외부 Connection의 현재 상태로 Daily Growth를 생성하고 저장한다.

    ``ops.users``, ``ops.user_resources``, ``ops.stage_attempts``와
    ``ops.sessions``에서 player 상태를 조회하고 ``ops.user_characters``에서
    보유 캐릭터를 읽는다. 정렬한 ``user_character_id`` 목록과 현재 골드·재료를
    pure generator에 전달하므로 같은 DB 상태와 외부 RNG 상태에서 재현된다.
    발생 시각과 현재 스테이지 패배 여부는 owner가 전달한다.

    발생하지 않거나 선택한 종류의 재화가 부족하면 저장 없이 ``None``을
    반환한다. 생성되면 ``save_daily_growth_action()``에 event·비용 저장과
    trigger 반영을 위임한다. transaction을 직접 관리하지 않으며 조회·생성·
    저장 예외를 caller에 전파한다. DB rollback은 소비한 RNG를 복원하지 않는다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID.
        player_type: 규칙에 사용할 플레이 성향.
        has_current_stage_loss: 현재 스테이지에서 패배했는지 여부.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        저장한 ``growth_event_id`` 또는 행동이 생성되지 않은 경우 ``None``.

    Raises:
        ValueError: 성장 성향·대상·증가량·비용이 잘못된 경우.
        KeyError: 필수 상태 또는 metadata 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    playerstate = fetch_player_simulation_state(
        connection=connection,
        user_id=user_id,
    )

    current_gold = playerstate.current_gold
    current_growth_material = playerstate.current_growth_material

    _, _, user_character_id_by_character_id, _ = fetch_user_character_state(
        connection=connection,
        user_id=user_id,
    )

    user_character_ids = sorted(user_character_id_by_character_id.values())

    metadata = generate_daily_growth_action(
        player_type=player_type,
        has_current_stage_loss=has_current_stage_loss,
        current_gold=current_gold,
        current_growth_material=current_growth_material,
        user_character_ids=user_character_ids,
        occurred_at=occurred_at,
        rng=rng,
        **({"is_long_stay": True} if is_long_stay else {}),
    )

    if metadata:
        growth_event_id = save_daily_growth_action(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            growth_action=metadata,
        )

        return growth_event_id
