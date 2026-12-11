import random
from datetime import datetime
from typing import Optional

from src.generation_config import (
    DAILY_GROWTH_ACTION_PROBABILITIES,
    GROWTH_ACTION_LOSS_BONUS_PROBABILITIES,
    GROWTH_ACTION_TYPE_PROBABILITIES,
    GROWTH_ACTION_POWER_INCREASE_RANGES,
    GROWTH_RESOURCE_COSTS,
)


def should_generate_daily_growth_action(
    player_type: str,
    has_current_stage_loss: bool,
    rng: random.Random,
    is_long_stay: bool = False,
) -> bool:
    """일일 성장 확률에 현재 스테이지 패배 보정을 더해 한 번 판정한다.

    is_long_stay는 owner가 현재까지 실제 확인한 조건이며 21절의 +10%p를
    일일 판정에만 더한다. 접속일별 호출 여부는 owner가 관리한다. 확률은 1.0을 상한으로
    제한하며 외부 RNG의 ``random()`` 한 번을
    소비한다. 지원하지 않는 플레이 성향은 RNG 소비 전에 거부한다.

    Args:
        player_type: 규칙에 사용할 플레이 성향.
        has_current_stage_loss: 현재 스테이지에서 패배했는지 여부.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        일일 성장 행동을 생성할지 여부.

    Raises:
        ValueError: 지원하지 않는 플레이 성향인 경우.
    """
    if player_type not in DAILY_GROWTH_ACTION_PROBABILITIES:
        raise ValueError(f"unsupported player_type: {player_type}")

    action_probability = DAILY_GROWTH_ACTION_PROBABILITIES[player_type]

    if has_current_stage_loss:
        action_probability += GROWTH_ACTION_LOSS_BONUS_PROBABILITIES[player_type]

    if is_long_stay:
        action_probability += 0.10  # 행동 규칙 21절: 일일 성장에만 적용.

    action_probability = min(1.0, action_probability)

    return rng.random() < action_probability


def determine_growth_action_type(
    rng: random.Random,
) -> str:
    """설정의 정규 성장 네 종류를 외부 RNG로 가중 선택한다.

    ``GROWTH_ACTION_TYPE_PROBABILITIES``의 character_level 0.45,
    equipment_upgrade 0.30, skill_upgrade 0.15, rarity_upgrade 0.10을
    사용한다. 중복 소환으로 발생하는 ``breakthrough``는 후보에 포함하지 않는다.

    전달된 RNG의 choices(k=1)를 한 번 호출한다.

    Args:
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        선택된 정규 성장 종류 코드.
    """
    return rng.choices(
        population=list(GROWTH_ACTION_TYPE_PROBABILITIES.keys()),
        weights=list(GROWTH_ACTION_TYPE_PROBABILITIES.values()),
        k=1,
    )[0]


def determine_growth_action_power_increase(
    growth_type: str,
    rng: random.Random,
) -> int:
    """정규 성장 종류별 inclusive 범위에서 전투력 증가량을 생성한다.

    ``GROWTH_ACTION_POWER_INCREASE_RANGES``를 사용한다. breakthrough 등
    지원하지 않는 종류는 RNG 소비 전에 ``ValueError``로 거부한다.

    Args:
        growth_type: 적용할 성장 종류 코드.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        해당 종류의 inclusive 설정 범위에서 생성한 정수 증가량.

    Raises:
        ValueError: 설정에 없는 성장 종류인 경우.
    """
    if growth_type not in GROWTH_ACTION_POWER_INCREASE_RANGES:
        raise ValueError(f"unsupported growth_type: {growth_type}")

    min_power, max_power = GROWTH_ACTION_POWER_INCREASE_RANGES[growth_type]

    return rng.randint(min_power, max_power)


def select_growth_action_user_character_id(
    user_character_ids: list[int],
    rng: random.Random,
) -> int:
    """보유 캐릭터 ID 목록을 변경하지 않고 성장 대상을 하나 선택한다.

    빈 목록은 RNG 소비 전에 ``ValueError``로 거부한다.

    전달된 RNG의 choice()를 한 번 호출한다.

    Args:
        user_character_ids: 선택 후보인 보유 캐릭터 ID 목록.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        선택된 보유 캐릭터 ID.

    Raises:
        ValueError: 선택할 보유 캐릭터 목록이 비어 있는 경우.
    """
    if not user_character_ids:
        raise ValueError("user_character_ids must not be empty")

    return rng.choice(user_character_ids)


def determine_growth_action_resource_cost(
    growth_type: str,
) -> tuple[int, int]:
    """기존 비용 설정의 ``(gold, growth_material)``을 반환한다.

    정규 성장 비용이 없는 종류는 ``ValueError``로 거부한다.

    Args:
        growth_type: 적용할 성장 종류 코드.

    Returns:
        골드 비용과 성장 재료 비용 순서의 tuple.

    Raises:
        ValueError: 설정에 없는 성장 종류인 경우.
    """
    if growth_type not in GROWTH_RESOURCE_COSTS:
        raise ValueError(f"unsupported growth_type: {growth_type}")

    gold_cost = GROWTH_RESOURCE_COSTS[growth_type]["gold"]
    growth_material_cost = GROWTH_RESOURCE_COSTS[growth_type]["growth_material"]

    return (gold_cost, growth_material_cost)


def can_afford_growth_action(
    growth_type: str,
    current_gold: int,
    current_growth_material: int,
) -> bool:
    """두 재화 잔액이 선택한 정규 성장 비용 이상인지 판정한다.

    잔액과 비용을 변경하지 않으며 RNG나 DB를 사용하지 않는다.
    지원하지 않는 종류는 비용 helper의 ``ValueError``를 그대로 전파한다.

    Args:
        growth_type: 적용할 성장 종류 코드.
        current_gold: 현재 사용 가능한 골드 잔액.
        current_growth_material: 현재 사용 가능한 성장 재료 잔액.

    Returns:
        두 잔액이 모두 해당 성장 비용 이상인지 여부.

    Raises:
        ValueError: 비용 설정에 없는 성장 종류인 경우.
    """
    gold_cost, growth_material_cost = determine_growth_action_resource_cost(
        growth_type=growth_type,
    )

    return (
        gold_cost <= current_gold
        and growth_material_cost <= current_growth_material
    )


def generate_daily_growth_action(
    player_type: str,
    has_current_stage_loss: bool,
    current_gold: int,
    current_growth_material: int,
    user_character_ids: list[int],
    occurred_at: datetime,
    rng: random.Random,
    is_long_stay: bool = False,
) -> Optional[dict[str, object]]:
    """Stage growth retry와 별개인 일일 성장 metadata를 순수 생성한다.

    같은 외부 RNG를 발생 판정 → 종류 → 보유 캐릭터 → 증가량 순서로
    전달한다. 발생하지 않거나 선택한 종류의 재화가 부족하면 ``None``이며,
    다른 종류를 재추첨하지 않고 대상·증가량 RNG도 소비하지 않는다.
    보유 캐릭터 목록은 실제 행동을 생성할 때 검사하며 입력을 변경하지 않는다.
    접속일별 session 선택과 중복 호출 관리는 owner의 책임이다. 전달받은
    발생 시각을 그대로 사용한다. DB 저장·재화 차감·전투력 갱신은 수행하지 않는다.

    Args:
        player_type: 규칙에 사용할 플레이 성향.
        has_current_stage_loss: 현재 스테이지에서 패배했는지 여부.
        current_gold: 현재 사용 가능한 골드 잔액.
        current_growth_material: 현재 사용 가능한 성장 재료 잔액.
        user_character_ids: 선택 후보인 보유 캐릭터 ID 목록.
        occurred_at: 발생 시각. 전달된 값을 그대로 사용한다.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        ``user_character_id``, ``growth_type``, ``power_delta``, ``gold_cost``,
        ``growth_material_cost``, ``occurred_at``을 담은 새 dict 또는 ``None``.

    Raises:
        ValueError: 플레이 성향·성장 종류가 지원되지 않거나 실제 성장
            생성 시 보유 캐릭터 목록이 비어 있는 경우.
    """
    action_probability = should_generate_daily_growth_action(
        player_type=player_type,
        has_current_stage_loss=has_current_stage_loss,
        rng=rng,
        **({"is_long_stay": True} if is_long_stay else {}),
    )

    if not action_probability:
        return None

    growth_type = determine_growth_action_type(
        rng=rng,
    )

    gold_cost, growth_material_cost = determine_growth_action_resource_cost(
        growth_type=growth_type,
    )

    growth_action = can_afford_growth_action(
        growth_type=growth_type,
        current_gold=current_gold,
        current_growth_material=current_growth_material,
    )

    if not growth_action:
        return None

    user_character_id = select_growth_action_user_character_id(
        user_character_ids=user_character_ids,
        rng=rng,
    )

    power_delta = determine_growth_action_power_increase(
        growth_type=growth_type,
        rng=rng,
    )

    metadata = {
        "user_character_id": user_character_id,
        "growth_type": growth_type,
        "power_delta": power_delta,
        "gold_cost": gold_cost,
        "growth_material_cost": growth_material_cost,
        "occurred_at": occurred_at,
    }

    return metadata


def generate_daily_growth_session_and_occurred_at(
    session_records: list[tuple[int, dict[str, object]]],
    rng: random.Random,
) -> tuple[int, datetime]:
    """후보 session 하나를 선택해 실제 ID와 종료 시각을 반환한다.

    외부 RNG의 ``choice()``를 한 번 소비하며 입력 목록·record를 변경하지
    않는다. 날짜 필터링과 성장 발생 판정은 수행하지 않는다. owner가 같은
    접속 시작 날짜의 후보를 전달하고, 선택된 session에서 발생 여부를 판정한다.
    자정을 넘는 session도 ``ended_at``을 그대로 사용한다.

    Args:
        session_records: 후보 (실제 Session ID, 시각 record) 목록.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        ``(session_id, occurred_at)``. 발생 시각은 선택한 record의 ``ended_at``.

    Raises:
        ValueError: 후보 목록이 비어 있는 경우. RNG 소비 전에 거부한다.
        KeyError: 선택한 record에 ``ended_at``이 없는 경우.
    """
    if not session_records:
        raise ValueError("session_records must not be empty")

    session_id, session_record = rng.choice(session_records)

    return (session_id, session_record["ended_at"])
