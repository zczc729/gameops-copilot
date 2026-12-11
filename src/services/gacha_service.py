import random
from datetime import datetime
from typing import Optional

from sqlalchemy.engine import Connection

from src.database import engine
from src.models.character_models import CharacterConfig
from src.generators.gacha_generator import (
    determine_gacha_pull_count,
    generate_gacha_pull_results,
)
from src.repositories.gacha_repository import insert_gacha_pull
from src.repositories.growth_event_repository import (
    insert_gacha_breakthrough_growth_event,
)
from src.repositories.resource_transaction_repository import (
    fetch_user_gacha_ticket_balance,
    insert_gacha_cost_resource_transaction,
)
from src.repositories.user_character_repository import (
    fetch_user_character_state,
    insert_gacha_user_character,
    update_user_character_breakthrough_level,
)
from src.repositories.user_repository import fetch_user_current_power


def save_duplicate_gacha_pull_result(
    connection: Connection,
    user_id: int,
    user_character_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    cost_resource_type: str,
    cost_amount: int,
    character_id: int,
    breakthrough_level_after: int,
    breakthrough_power_increase: int,
) -> int:
    """중복 소환 결과와 돌파 성장 이벤트를 호출자 transaction에 저장한다.

    돌파 단계만 직접 갱신하며, 전투력 증가는 growth event INSERT에 연결된
    DB trigger가 사용자와 보유 캐릭터에 한 번씩 적용한다.

    같은 Connection으로 ops.gacha_pulls/growth_events에 INSERT하고 ops.user_characters의 돌파 단계를
    UPDATE한다. RNG를 쓰거나 transaction을 열지 않으며 예외 시 caller가 전체 변경을 rollback한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        user_character_id: 대상 보유 캐릭터의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        cost_resource_type: 소환 비용 유형(free, gacha_ticket 또는 diamond).
        cost_amount: 해당 소환의 비용 수량.
        character_id: 대상 캐릭터의 마스터 ID.
        breakthrough_level_after: 소환 또는 갱신 이후의 돌파 단계.
        breakthrough_power_increase: 중복 획득으로 증가할 전투력.

    Returns:
        생성된 gacha pull ID.

    Raises:
        NoResultFound: 기존 돌파 단계와 일치하는 캐릭터가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    gacha_pull_id = insert_gacha_pull(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        pulled_at=pulled_at,
        banner_code=banner_code,
        cost_resource_type=cost_resource_type,
        cost_amount=cost_amount,
        result_character_id=character_id,
        is_duplicate=True,
        breakthrough_level_after=breakthrough_level_after,
    )

    update_user_character_breakthrough_level(
        connection=connection,
        user_character_id=user_character_id,
        breakthrough_level_before=breakthrough_level_after - 1,
        breakthrough_level_after=breakthrough_level_after,
    )

    insert_gacha_breakthrough_growth_event(
        connection=connection,
        user_id=user_id,
        user_character_id=user_character_id,
        session_id=session_id,
        power_delta=breakthrough_power_increase,
        occurred_at=pulled_at,
    )

    return gacha_pull_id


def save_new_gacha_pull_result(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    cost_resource_type: str,
    cost_amount: int,
    character_id: int,
    new_character_power_contribution: int,
    acquisition_source: str,
) -> tuple[int, int]:
    """신규 소환 결과와 보유 캐릭터를 호출자 transaction에 저장한다.

    신규 캐릭터는 돌파 0과 계산된 power contribution으로 저장한다.
    growth event와 사용자 current power 변경은 만들지 않는다.

    같은 Connection으로 ops.gacha_pulls와 ops.user_characters에 INSERT한다. RNG와 내부 transaction
    관리는 없으며 예외는 전파하고 caller가 rollback한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        cost_resource_type: 소환 비용 유형(free, gacha_ticket 또는 diamond).
        cost_amount: 해당 소환의 비용 수량.
        character_id: 대상 캐릭터의 마스터 ID.
        new_character_power_contribution: 신규 캐릭터에 부여할 초기 전투력 기여도.
        acquisition_source: 캐릭터 획득 원인 코드.

    Returns:
        생성된 gacha pull ID와 user character ID.

    Raises:
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    gacha_pull_id = insert_gacha_pull(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        pulled_at=pulled_at,
        banner_code=banner_code,
        cost_resource_type=cost_resource_type,
        cost_amount=cost_amount,
        result_character_id=character_id,
        is_duplicate=False,
        breakthrough_level_after=0,
    )

    user_character_id = insert_gacha_user_character(
        connection=connection,
        user_id=user_id,
        character_id=character_id,
        acquired_at=pulled_at,
        acquisition_source=acquisition_source,
        power_contribution=new_character_power_contribution,
    )

    return gacha_pull_id, user_character_id


def save_gacha_pull_result(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    cost_resource_type: str,
    cost_amount: int,
    acquisition_source: str,
    pull_result: dict[str, object],
    user_character_id_by_character_id: dict[int, int],
) -> int:
    """한 pull 결과를 신규·중복 branch로 저장하고 비용을 기록한다.

    free는0, ticket은1, diamond는100만 허용한다. 유료 재화 pull은
    실제 pull을 참조하는 ticket -1 또는 diamond -100 비용을 한 행 저장한다.
    다이아 실행의 실제 Session/시각/잔액·후보 사전 검증은 diamond Service가 담당한다.
    신규 획득으로 생성한 user character ID는 공유 mapping에 추가한다.
    모든 저장은 전달받은 connection을 사용하며 commit·rollback은 호출자가
    담당한다.

    RNG를 쓰지 않는다. 하위 저장의 DB 예외는 전파하며 caller가 pull·캐릭터·성장·비용 전체를 rollback한다. 비용 Trigger가
    ops.user_resources를 갱신한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        cost_resource_type: 소환 비용 유형(free, gacha_ticket 또는 diamond).
        cost_amount: 해당 소환의 비용 수량.
        acquisition_source: 캐릭터 획득 원인 코드.
        pull_result: 신규/중복 및 전투력 계산이 완료된 소환 결과.
        user_character_id_by_character_id: 캐릭터 마스터 ID → 보유 캐릭터 저장 ID mapping.

    Returns:
        생성된 gacha pull ID.

    Raises:
        ValueError: 비용 타입과 금액의 조합이 지원되지 않는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    if cost_resource_type == "free":
        if cost_amount != 0:
            raise ValueError("free gacha must have cost_amount 0")
    elif cost_resource_type == "gacha_ticket":
        if cost_amount != 1:
            raise ValueError("gacha ticket pull must have cost_amount 1")
    elif cost_resource_type == "diamond":
        from src.generation_config import DIAMOND_GACHA_COST
        if isinstance(cost_amount, bool) or not isinstance(cost_amount, int) or cost_amount != DIAMOND_GACHA_COST:
            raise ValueError("diamond gacha must have cost_amount 100")
    else:
        raise ValueError(
            f"unsupported gacha cost resource type: {cost_resource_type}"
        )

    character_id = pull_result["character_id"]

    if pull_result["is_new_character"]:
        gacha_pull_id, user_character_id = save_new_gacha_pull_result(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            pulled_at=pulled_at,
            banner_code=banner_code,
            cost_resource_type=cost_resource_type,
            cost_amount=cost_amount,
            character_id=character_id,
            new_character_power_contribution=pull_result["new_character_power_contribution"],
            acquisition_source=acquisition_source,
        )

        user_character_id_by_character_id[character_id] = user_character_id
    else:
        user_character_id = user_character_id_by_character_id[character_id]

        gacha_pull_id = save_duplicate_gacha_pull_result(
            connection=connection,
            user_id=user_id,
            user_character_id=user_character_id,
            session_id=session_id,
            pulled_at=pulled_at,
            banner_code=banner_code,
            cost_resource_type=cost_resource_type,
            cost_amount=cost_amount,
            character_id=character_id,
            breakthrough_level_after=pull_result["breakthrough_level_after"],
            breakthrough_power_increase=pull_result["breakthrough_power_increase"],
        )

    if cost_resource_type in ("gacha_ticket", "diamond"):
        insert_gacha_cost_resource_transaction(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            gacha_pull_id=gacha_pull_id,
            occurred_at=pulled_at,
            **({"cost_resource_type": "diamond", "cost_amount": cost_amount}
               if cost_resource_type == "diamond" else {}),
        )

    return gacha_pull_id


def save_gacha_pull_results(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    cost_resource_type: str,
    cost_amount: int,
    acquisition_source: str,
    pull_results: list[dict[str, object]],
    user_character_id_by_character_id: dict[int, int],
) -> list[int]:
    """공유 character ID mapping을 갱신하며 외부 transaction에 pull을 저장한다.

    입력 순서대로 같은 connection을 사용한다. 신규 획득의 mapping 변경은
    in-memory 변경이므로 DB transaction의 rollback으로 되돌아가지 않는다.

    하위 단건 저장의 pull/캐릭터/성장/비용 변경과 Trigger 효과를 같은 Connection에 누적한다. RNG나 내부 transaction
    관리는 없으며 중간 예외의 rollback은 caller 책임이다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        cost_resource_type: 소환 비용 유형(free, gacha_ticket 또는 diamond).
        cost_amount: 해당 소환의 비용 수량.
        acquisition_source: 캐릭터 획득 원인 코드.
        pull_results: 입력 순서대로 저장할 소환 결과 목록.
        user_character_id_by_character_id: 캐릭터 마스터 ID → 보유 캐릭터 저장 ID mapping.

    Returns:
        입력 소환 결과와 같은 순서의 생성된 pull ID 목록. 빈 입력이면 빈 목록.

    Raises:
        ValueError: 소환 비용 조합이 지원되지 않는 경우.
        KeyError: 소환 결과 또는 보유 ID mapping의 필수 키가 없는 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    gacha_pull_ids = []

    for pull_result in pull_results:
        gacha_pull_id = save_gacha_pull_result(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            pulled_at=pulled_at,
            banner_code=banner_code,
            cost_resource_type=cost_resource_type,
            cost_amount=cost_amount,
            acquisition_source=acquisition_source,
            pull_result=pull_result,
            user_character_id_by_character_id=user_character_id_by_character_id,
        )

        gacha_pull_ids.append(gacha_pull_id)

    return gacha_pull_ids


def generate_and_save_gacha_pull_results(
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    player_type: str,
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> tuple[list[dict[str, object]], list[int], int]:
    """소환 횟수 결정부터 결과 저장과 ticket 차감까지 원자적으로 수행한다.

    이 함수가 ``engine.begin()`` transaction을 소유하고, 조회·생성·저장은
    ``generate_and_save_gacha_pull_results_with_connection()``에 위임한다.
    같은 외부 RNG와 connection을 전달하며, 예외가 전파되면 DB 변경을
    rollback한다. pull 횟수가 0이어도 transaction은 열고 종료한다.

    하위 함수가 사용자/재화/보유 캐릭터를 조회하고 pull·캐릭터·성장·비용과 Trigger 상태를 변경한다. DB rollback으로 RNG 상태는
    복원되지 않는다.

    Args:
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        player_type: 규칙에 사용할 플레이 성향.
        characters_by_id: 캐릭터 ID별 마스터 설정.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        pull result 목록, 생성된 gacha pull ID 목록, in-memory 최종 user power.

    Raises:
        ValueError: 플레이 성향·소환권 잔액·소환 후보 또는 전투력 입력이 잘못된 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    with engine.begin() as connection:
        return generate_and_save_gacha_pull_results_with_connection(
            connection=connection,
            user_id=user_id,
            session_id=session_id,
            pulled_at=pulled_at,
            banner_code=banner_code,
            player_type=player_type,
            characters_by_id=characters_by_id,
            rng=rng,
        )


def generate_and_save_gacha_pull_results_with_connection(
    connection: Connection,
    user_id: int,
    session_id: Optional[int],
    pulled_at: datetime,
    banner_code: str,
    player_type: str,
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> tuple[list[dict[str, object]], list[int], int]:
    """호출자의 transaction에서 소환 횟수 결정·생성·저장을 수행한다.

    현재 전투력과 ticket 잔액을 조회한 뒤 같은 외부 RNG로 사용 여부·횟수와
    연속 pull 결과를 생성한다. pull 횟수가 0이면 캐릭터 상태 조회와 INSERT를
    생략한다. 생성한 pull과 ticket -1 거래는 같은 connection에 저장하며,
    transaction을 열거나 commit·rollback하지 않는다.

    ops.users/user_resources/user_characters를 조회하고 pull·캐릭터·돌파 성장·비용을 저장한다. 성장/재화
    Trigger가 전투력·잔액을 갱신한다. 예외 시 caller가 rollback해야 하며 소비한 RNG는 복원되지 않는다.

    연속 pull 전체를 먼저 생성·검증한 뒤 저장하므로 후보가 없거나 아데나만
    남으면 ValueError가 최초 INSERT/비용 차감 전에 전파된다. 별도 무결과,
    재추첨·재화 보상은 만들지 않는다. 생성 도중의 잠정 mapping은 폐기한다.

    Args:
        connection: 호출자가 transaction과 commit/rollback을 관리하는 SQLAlchemy 연결.
        user_id: 대상 사용자의 저장 ID.
        session_id: 이벤트가 속한 실제 Session ID. None이면 연결할 Session이 없다.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        banner_code: 소환 banner 코드.
        player_type: 규칙에 사용할 플레이 성향.
        characters_by_id: 캐릭터 ID별 마스터 설정.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        pull result 목록, 생성된 pull ID 목록, in-memory 최종 사용자 전투력.
        pull 횟수가 0이면 ``([], [], current_user_power)``.

    Raises:
        ValueError: 플레이 성향·소환권 잔액·소환 후보 또는 전투력 입력이 잘못된 경우.
        SQLAlchemyError: 하위 DB 작업 또는 제약/Trigger 처리가 실패한 경우. 호출자에게 전파한다.
    """
    current_user_power = fetch_user_current_power(
        connection=connection,
        user_id=user_id,
    )

    gacha_ticket_balance = fetch_user_gacha_ticket_balance(
        connection=connection,
        user_id=user_id,
    )

    gacha_pull_count = determine_gacha_pull_count(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )

    if gacha_pull_count == 0:
        return [], [], current_user_power

    (
        breakthrough_level_by_character_id,
        power_contribution_by_character_id,
        user_character_id_by_character_id,
        _,
    ) = fetch_user_character_state(
        connection=connection,
        user_id=user_id,
    )

    pull_results, updated_current_user_power = generate_gacha_pull_results(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        pull_count=gacha_pull_count,
        rng=rng,
    )

    gacha_pull_ids = save_gacha_pull_results(
        connection=connection,
        user_id=user_id,
        session_id=session_id,
        pulled_at=pulled_at,
        banner_code=banner_code,
        cost_resource_type="gacha_ticket",
        cost_amount=1,
        acquisition_source="ticket_gacha",
        pull_results=pull_results,
        user_character_id_by_character_id=user_character_id_by_character_id,
    )

    return pull_results, gacha_pull_ids, updated_current_user_power
