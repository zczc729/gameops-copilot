import random
from datetime import datetime

from src.models.character_models import CharacterConfig
from src.generation_config import (
    BREAKTHROUGH_POWER_INCREASE_RANGE,
    GACHA_GROUP_WEIGHTS,
    GACHA_TICKET_USE_COUNT_RANGES,
    GACHA_TICKET_USE_PROBABILITIES,
    MAX_BREAKTHROUGH_LEVEL,
    NEW_GACHA_CHARACTER_POWER_MULTIPLIERS,
)


def determine_gacha_candidate_character_ids(
    characters_by_id: dict[int, CharacterConfig],
    breakthrough_level_by_character_id: dict[int, int],
    pulled_at: datetime,
) -> list[int]:
    """소환 시점에 실제 후보가 될 수 있는 캐릭터 ID를 반환한다.

    출시되었고 활성 상태인 캐릭터 중 미보유 캐릭터와 돌파 단계 0~5인
    보유 캐릭터만 포함한다. 돌파 단계 6인 캐릭터는 후보에서 제외한다.

    Args:
        characters_by_id: 캐릭터 ID별 마스터 데이터.
        breakthrough_level_by_character_id: 보유 캐릭터별 현재 돌파 단계.
        pulled_at: 후보의 출시 여부를 판단할 소환 시각.

    Returns:
        입력 캐릭터 순서를 유지한 소환 후보 character ID 목록.
    """
    available_character_ids = [
        character_id
        for character_id, character in characters_by_id.items()
        if character.released_at <= pulled_at and character.is_active
    ]

    candidate_character_ids = []

    for character_id in available_character_ids:
        if character_id not in breakthrough_level_by_character_id:
            candidate_character_ids.append(character_id)

        if character_id in breakthrough_level_by_character_id and (
            breakthrough_level_by_character_id[character_id]
            < MAX_BREAKTHROUGH_LEVEL
        ):
            candidate_character_ids.append(character_id)

    return candidate_character_ids


def determine_gacha_group_weights(candidate_groups: list[str]) -> list[int]:
    """실제 후보 그룹의 선택 가중치로 아데나 3%를 고정한다.

    원본 seed에서 pickup_5는 유일한 아데나 그룹이다. 함께 남은 비아데나에
    97%를 기존 상대 가중치로 배분한다. 정수 비례값을 사용하며 네 그룹이
    모두 있거나 아데나가 없으면 기존 벡터를 그대로 반환한다. RNG 미사용.

    Raises:
        ValueError: 후보가 없거나 아데나만 남아 고정 확률을 배분할 수 없는 경우.
        KeyError: 기존 설정에 없는 그룹인 경우.
    """
    if not candidate_groups:
        raise ValueError("candidate groups must not be empty")
    weights = [GACHA_GROUP_WEIGHTS[group] for group in candidate_groups]
    if "pickup_5" not in candidate_groups:
        return weights
    ordinary_total = sum(weight for group, weight in zip(candidate_groups, weights) if group != "pickup_5")
    if ordinary_total == 0:
        raise ValueError("gacha requires a non-Adena candidate when Adena is eligible")
    pickup_weight = GACHA_GROUP_WEIGHTS["pickup_5"]
    ordinary_budget = sum(GACHA_GROUP_WEIGHTS.values()) - pickup_weight
    if ordinary_total == ordinary_budget:
        return weights
    return [pickup_weight * ordinary_total if group == "pickup_5" else weight * ordinary_budget
            for group, weight in zip(candidate_groups, weights)]


def select_gacha_character_id(
    candidate_character_ids: list[int],
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> int:
    """후보를 실제 존재하는 rarity/pickup group으로 가중 선택한다.

    후보가 없는 group은 제외하고 아데나/비아데나가 함께 남으면 픽업3%를
    고정한다. 아데나만 남으면 추첨 전에 소환 불가로 처리한다. 그룹 선택1회와
    그룹 내 character 선택1회를 유지하며 네 그룹 정상 시 기존 RNG 결과가 같다.

    Args:
        candidate_character_ids: 사전 필터링된 소환 후보 character ID 목록.
        characters_by_id: 캐릭터 ID별 마스터 데이터.
        rng: group과 character 선택에 사용할 외부 난수 생성기.

    Returns:
        선택된 character ID.

    Raises:
        ValueError: 소환 후보가 없거나 아데나만 남은 경우.
        KeyError: 후보 character 또는 생성된 group의 설정이 없는 경우.
    """

    if not candidate_character_ids:
        raise ValueError("candidate_character_ids must not be empty")

    character_ids_by_group: dict[str, list[int]] = {}

    for character_id in candidate_character_ids:
        if characters_by_id[character_id].is_pickup:
            key = f"pickup_{characters_by_id[character_id].rarity}"
        else:
            key = f"rarity_{characters_by_id[character_id].rarity}"

        if key not in character_ids_by_group:
            character_ids_by_group[key] = []

        character_ids_by_group[key].append(character_id)

    if not character_ids_by_group:
        raise ValueError("character_ids_by_group must not be empty")

    population = list(character_ids_by_group.keys())

    candidate_group = rng.choices(
        population=population,
        weights=determine_gacha_group_weights(population),
        k=1,
    )[0]

    return rng.choice(character_ids_by_group[candidate_group])


def determine_gacha_acquisition_result(
    character_id: int,
    breakthrough_level_by_character_id: dict[int, int],
) -> tuple[bool, int]:
    """소환 캐릭터의 신규 획득 여부와 소환 후 돌파 단계를 반환한다.

    미보유 캐릭터는 신규 획득과 돌파 0을 반환하고, 보유 캐릭터는
    중복 획득과 현재 단계보다 1 높은 단계를 반환한다.

    Args:
        character_id: 대상 캐릭터의 마스터 ID.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.

    Returns:
        (신규 획득 여부, 소환 후 돌파 단계).

    Raises:
        ValueError: 이미 최대 돌파 단계 6인 캐릭터를 중복 획득한 경우.
    """
    is_new_character = True
    breakthrough_level_after = 0

    if character_id not in breakthrough_level_by_character_id:
        return (is_new_character, breakthrough_level_after)
    else:
        if (
            breakthrough_level_by_character_id[character_id]
            < MAX_BREAKTHROUGH_LEVEL
        ):
            is_new_character = False
            breakthrough_level_after = (
                breakthrough_level_by_character_id[character_id] + 1
            )
            return (is_new_character, breakthrough_level_after)
        else:
            raise ValueError(
                "cannot increase breakthrough level beyond "
                f"{MAX_BREAKTHROUGH_LEVEL}"
            )


def determine_breakthrough_power_increase(
    is_new_character: bool,
    rng: random.Random,
) -> int:
    """중복 획득의 돌파 전투력 증가량을 생성한다.

    신규 획득은 돌파가 아니므로 0을 반환한다. 중복 획득은
    ``BREAKTHROUGH_POWER_INCREASE_RANGE``의 폐구간에서 정수를 생성한다.

    Args:
        is_new_character: 이번 소환이 신규 획득인지 여부.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        중복 획득의 정수 증가량. 신규 획득이면 RNG 소비 없이 0.
    """
    if is_new_character:
        return 0
    else:
        return rng.randint(
            BREAKTHROUGH_POWER_INCREASE_RANGE[0],
            BREAKTHROUGH_POWER_INCREASE_RANGE[1],
        )


def generate_gacha_pull_result(
    characters_by_id: dict[int, CharacterConfig],
    breakthrough_level_by_character_id: dict[int, int],
    current_user_power: int,
    pulled_at: datetime,
    rng: random.Random,
) -> dict[str, object]:
    """소환 후보 선정부터 신규·중복 전투력 결과까지 생성한다.

    신규 캐릭터는 현재 user power와 희귀도 배율로 초기
    power contribution을 생성하고, 중복 캐릭터는 돌파 power
    증가량을 생성한다. 상태를 변경하거나 DB에 저장하지는 않는다.

    같은 RNG를 후보 가중 선택 뒤 신규 배율 또는 중복 돌파 증가량 선택에 사용한다.

    Args:
        characters_by_id: 캐릭터 ID별 마스터 설정.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.
        current_user_power: 소환 직전의 현재 사용자 전투력.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        캐릭터 ID·신규 여부·돌파 단계/증가량·신규 전투력 기여도를 담은 dict.

    Raises:
        ValueError: 유효한 소환 후보가 없거나 돌파/전투력 입력이 잘못된 경우.
        KeyError: 후보에 필요한 캐릭터 마스터 정보가 없는 경우.
    """
    candidate_character_ids = determine_gacha_candidate_character_ids(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        pulled_at=pulled_at,
    )

    character_id = select_gacha_character_id(
        candidate_character_ids=candidate_character_ids,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    is_new_character, breakthrough_level_after = determine_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )

    if is_new_character:
        new_character_power_contribution = (
            determine_new_gacha_character_power_contribution(
                rarity=characters_by_id[character_id].rarity,
                current_user_power=current_user_power,
                rng=rng,
            )
        )
    else:
        new_character_power_contribution = 0

    breakthrough_power_increase = determine_breakthrough_power_increase(
        is_new_character=is_new_character,
        rng=rng,
    )

    return {
        "character_id": character_id,
        "is_new_character": is_new_character,
        "breakthrough_level_after": breakthrough_level_after,
        "breakthrough_power_increase": breakthrough_power_increase,
        "new_character_power_contribution": new_character_power_contribution,
    }


def apply_gacha_acquisition_result(
    character_id: int,
    breakthrough_level_after: int,
    breakthrough_level_by_character_id: dict[int, int],
) -> None:
    """소환 결과의 돌파 변경을 in-memory 보유 상태에 반영한다.

    DB 저장은 하지 않으며, 신규 획득은 0으로 시작하고 중복 획득은
    현재 단계에서 정확히 1만 증가해야 한다.

    Args:
        character_id: 대상 캐릭터의 마스터 ID.
        breakthrough_level_after: 소환 또는 갱신 이후의 돌파 단계.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.

    Raises:
        ValueError: 돌파 범위나 신규/중복 단계 전이가 잘못된 경우.
    """
    if not (0 <= breakthrough_level_after <= MAX_BREAKTHROUGH_LEVEL):
        raise ValueError(
            "breakthrough_level_after must be between 0 and "
            f"{MAX_BREAKTHROUGH_LEVEL}"
        )

    if character_id not in breakthrough_level_by_character_id:
        if breakthrough_level_after != 0:
            raise ValueError("new character must start at breakthrough level 0")
        breakthrough_level_by_character_id[character_id] = breakthrough_level_after
    else:
        if (
            breakthrough_level_by_character_id[character_id]
            == MAX_BREAKTHROUGH_LEVEL
        ):
            raise ValueError("character already reached maximum breakthrough level")
        if breakthrough_level_by_character_id[character_id] + 1 != breakthrough_level_after:
            raise ValueError("invalid breakthrough level transition")
        breakthrough_level_by_character_id[character_id] = breakthrough_level_after


def apply_gacha_pull_result_to_user_character_state(
    character_id: int,
    is_new_character: bool,
    breakthrough_level_after: int,
    breakthrough_power_increase: int,
    breakthrough_level_by_character_id: dict[int, int],
    power_contribution_by_character_id: dict[int, int],
    new_character_power_contribution: int,
) -> None:
    """한 번의 소환 결과를 in-memory 캐릭터 상태에 반영한다.

    신규·중복 상태가 두 mapping에서 일관되는지 검증한 뒤 돌파
    단계와 전투력 기여도를 변경한다. DB 저장은 하지 않는다.

    Args:
        character_id: 대상 캐릭터의 마스터 ID.
        is_new_character: 이번 소환이 신규 획득인지 여부.
        breakthrough_level_after: 소환 또는 갱신 이후의 돌파 단계.
        breakthrough_power_increase: 중복 획득으로 증가할 전투력.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.
        power_contribution_by_character_id: 캐릭터 ID별 현재 전투력 기여도.
        new_character_power_contribution: 신규 캐릭터에 부여할 초기 전투력 기여도.

    Raises:
        ValueError: 신규/중복 mapping 상태나 돌파 단계 전이가 잘못된 경우.
    """
    if (
        is_new_character
        and (
            character_id in breakthrough_level_by_character_id
            or character_id in power_contribution_by_character_id
        )
    ):
        raise ValueError(
            "new character must not already exist in user character state"
        )
    if (
        not is_new_character
        and (
            character_id not in breakthrough_level_by_character_id
            or character_id not in power_contribution_by_character_id
        )
    ):
        raise ValueError(
            "duplicate character must exist in all user character state mappings"
        )

    apply_gacha_acquisition_result(
        character_id=character_id,
        breakthrough_level_after=breakthrough_level_after,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
    )
    if is_new_character:
        power_contribution_by_character_id[character_id] = new_character_power_contribution
    else:
        power_contribution_by_character_id[character_id] += breakthrough_power_increase


def determine_new_gacha_character_power_contribution(
    rarity: int,
    current_user_power: int,
    rng: random.Random,
) -> int:
    """신규 캐릭터의 초기 전투력 기여도를 생성한다.

    현재 사용자 전투력의 1/3에 희귀도별
    ``NEW_GACHA_CHARACTER_POWER_MULTIPLIERS`` 범위에서 선택한 배율을
    곱하고 정수로 내림한다. 사용자의 ``current_power``는 변경하지 않는다.

    Args:
        rarity: 신규 캐릭터의 희귀도.
        current_user_power: 소환 직전의 현재 사용자 전투력.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        선택한 배율로 계산한 정수 전투력 기여도.

    Raises:
        ValueError: 희귀도가 지원되지 않거나 사용자 전투력이 양수가 아닌 경우.
    """
    if rarity not in NEW_GACHA_CHARACTER_POWER_MULTIPLIERS:
        raise ValueError(f"unsupported character rarity: {rarity}")

    if current_user_power <= 0:
        raise ValueError("current_user_power must be greater than 0")

    min_multiplier, max_multiplier = NEW_GACHA_CHARACTER_POWER_MULTIPLIERS[rarity]

    multiplier = rng.uniform(min_multiplier, max_multiplier)

    return int(current_user_power / 3 * multiplier)


def generate_and_apply_gacha_pull_result(
    characters_by_id: dict[int, CharacterConfig],
    breakthrough_level_by_character_id: dict[int, int],
    power_contribution_by_character_id: dict[int, int],
    current_user_power: int,
    pulled_at: datetime,
    rng: random.Random,
) -> tuple[dict[str, object], int]:
    """한 번의 소환을 생성하고 공유 in-memory 상태에 반영한다.

    신규 획득은 캐릭터 power contribution만 추가하고 user power는
    변경하지 않는다. 중복 획득은 돌파 power 증가량만큼 user power를
    증가시켜 다음 pull에 전달한다.

    같은 RNG를 하위 생성에 공유하며, 두 상태 mapping을 직접 변경한다.

    Args:
        characters_by_id: 캐릭터 ID별 마스터 설정.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.
        power_contribution_by_character_id: 캐릭터 ID별 현재 전투력 기여도.
        current_user_power: 소환 직전의 현재 사용자 전투력.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        pull result와 반영 후 user power.

    Raises:
        ValueError: 소환 후보·돌파·전투력 또는 캐릭터 상태가 잘못된 경우.
        KeyError: 소환에 필요한 마스터/상태 키가 없는 경우.
    """
    pull_result = generate_gacha_pull_result(
        characters_by_id=characters_by_id,
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        current_user_power=current_user_power,
        pulled_at=pulled_at,
        rng=rng,
    )

    apply_gacha_pull_result_to_user_character_state(
        character_id=pull_result["character_id"],
        is_new_character=pull_result["is_new_character"],
        breakthrough_level_after=pull_result["breakthrough_level_after"],
        breakthrough_power_increase=pull_result["breakthrough_power_increase"],
        breakthrough_level_by_character_id=breakthrough_level_by_character_id,
        power_contribution_by_character_id=power_contribution_by_character_id,
        new_character_power_contribution=pull_result["new_character_power_contribution"],
    )

    if pull_result["is_new_character"] is False:
        current_user_power += pull_result["breakthrough_power_increase"]

    return (pull_result, current_user_power)


def generate_gacha_pull_results(
    characters_by_id: dict[int, CharacterConfig],
    breakthrough_level_by_character_id: dict[int, int],
    power_contribution_by_character_id: dict[int, int],
    current_user_power: int,
    pulled_at: datetime,
    pull_count: int,
    rng: random.Random,
) -> tuple[list[dict[str, object]], int]:
    """공유된 캐릭터 상태와 user power로 연속 pull을 생성한다.

    입력 캐릭터 상태 mapping을 직접 갱신하고, 같은 외부 RNG를 모든 pull에
    순서대로 사용한다. 각 pull의 돌파·power 결과를 다음 pull의 후보 선정과
    전투력 계산에 즉시 반영한다. 사용자 전투력은 중복 획득의 돌파 증가량만
    누적하며 신규 획득에서는 변경하지 않는다.

    Args:
        characters_by_id: 캐릭터 ID별 마스터 설정.
        breakthrough_level_by_character_id: 캐릭터 ID별 현재 돌파 단계. 미보유 ID는 포함하지 않는다.
        power_contribution_by_character_id: 캐릭터 ID별 현재 전투력 기여도.
        current_user_power: 소환 직전의 현재 사용자 전투력.
        pulled_at: 소환 시각. 후보 출시 조건과 저장 시각의 기준이다.
        pull_count: 순서대로 생성할 양의 소환 횟수.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        순서대로 생성된 pull result 목록과 최종 user power.

    Raises:
        ValueError: pull_count가 양수가 아닌 경우.
    """
    if pull_count <= 0:
        raise ValueError("pull_count must be greater than 0")

    pull_results = []

    for _ in range(pull_count):
        pull_result, current_user_power = generate_and_apply_gacha_pull_result(
            characters_by_id=characters_by_id,
            breakthrough_level_by_character_id=breakthrough_level_by_character_id,
            power_contribution_by_character_id=power_contribution_by_character_id,
            current_user_power=current_user_power,
            pulled_at=pulled_at,
            rng=rng,
        )

        pull_results.append(pull_result)

    return pull_results, current_user_power


def should_use_gacha_ticket(
    player_type: str,
    rng: random.Random,
) -> bool:
    """플레이 성향별 확률로 소환권 사용 여부를 결정한다.

    유효한 성향은 rng.random()을 한 번 소비하고, 미지원 성향은 소비 없이 거부한다.

    Args:
        player_type: 규칙에 사용할 플레이 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        이번 기회에 소환권을 사용할지 여부.

    Raises:
        ValueError: 지원하지 않는 player_type인 경우.
    """
    if player_type not in GACHA_TICKET_USE_PROBABILITIES:
        raise ValueError(
            f"unsupported player type for gacha ticket use: {player_type}"
        )

    probability = GACHA_TICKET_USE_PROBABILITIES[player_type]

    return rng.random() < probability


def determine_gacha_ticket_use_count(
    gacha_ticket_balance: int,
    player_type: str,
    rng: random.Random,
) -> int:
    """플레이 성향별 범위에서 실제 소환권 사용량을 결정한다.

    보유량이 0이면 RNG를 소비하지 않고 0을 반환하며, 생성된
    수량은 실제 보유량을 초과하지 않는다.

    양의 잔액에서는 rng.randint()를 한 번 호출하며 입력 검증 실패 시 RNG를 소비하지 않는다.

    Args:
        gacha_ticket_balance: 현재 소환권 잔액.
        player_type: 규칙에 사용할 플레이 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        실제 잔액을 넘지 않는 정수 사용 수량. 잔액 0이면 0.

    Raises:
        ValueError: 플레이 성향이 지원되지 않거나 보유량이 음수인 경우.
    """
    if player_type not in GACHA_TICKET_USE_COUNT_RANGES:
        raise ValueError(
            f"unsupported player type for gacha ticket use count: {player_type}"
        )

    if gacha_ticket_balance < 0:
        raise ValueError("gacha_ticket_balance must not be negative")

    if gacha_ticket_balance == 0:
        return 0

    min_count, max_count = GACHA_TICKET_USE_COUNT_RANGES[player_type]

    use_count = rng.randint(min_count, max_count)

    return min(gacha_ticket_balance, use_count)


def determine_gacha_pull_count(
    gacha_ticket_balance: int,
    player_type: str,
    rng: random.Random,
) -> int:
    """소환권 보유량과 사용 행동을 실제 gacha pull 횟수로 변환한다.

    보유량이 0이면 행동 확률을 판단하지 않고 0을 반환한다.

    양의 잔액에서는 사용 여부 random() 뒤 성공한 경우에만 횟수 randint()를 호출한다.

    Args:
        gacha_ticket_balance: 현재 소환권 잔액.
        player_type: 규칙에 사용할 플레이 성향.
        rng: 호출자가 전달한 난수 생성기. 같은 입력과 RNG 상태에서 재현한다.

    Returns:
        실제 소환 횟수. 잔액 0 또는 사용 판정 실패이면 0.

    Raises:
        ValueError: 보유량이 음수이거나, 보유량이 양수일 때 플레이 성향이
            지원되지 않는 경우.
    """
    if gacha_ticket_balance < 0:
        raise ValueError("gacha_ticket_balance must not be negative")

    if gacha_ticket_balance == 0:
        return 0

    should_use_gacha = should_use_gacha_ticket(
        player_type=player_type,
        rng=rng,
    )

    if not should_use_gacha:
        return 0
    ticket_use_count = determine_gacha_ticket_use_count(
        gacha_ticket_balance=gacha_ticket_balance,
        player_type=player_type,
        rng=rng,
    )

    return ticket_use_count


def generate_gacha_session_and_pulled_at(
    session_records: list[tuple[int, dict[str, object]]],
    rng: random.Random,
) -> tuple[int, datetime]:
    """전달받은 후보 중 session 하나를 선택해 종료 시각을 소환 시각으로 쓴다.

    외부 RNG의 ``choice()``를 한 번 사용한다. 날짜별 후보 필터링과 실제
    ticket 사용 여부·pull 횟수 판정은 호출자와 Gacha service의 책임이다.

    Args:
        session_records: 호출자가 준비한 ``(실제 session_id, record)`` 후보 목록.
        rng: 후보 선택에 사용할 외부 난수 생성기.

    Returns:
        선택된 ``(session_id, session_record["ended_at"])``.

    Raises:
        IndexError: 후보 목록이 비어 있는 경우.
        KeyError: 선택된 record에 ``ended_at``이 없는 경우.
    """
    session_id, session_record = rng.choice(session_records)

    pulled_at = session_record["ended_at"]

    return session_id, pulled_at
