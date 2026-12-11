import random
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence

from src.models.character_models import CharacterConfig
from src.models.user_models import GeneratedUser
from src.generation_config import (
    ANALYSIS_START,
    CRASH_SENSITIVITY_BASE,
    FAILURE_SENSITIVITY_BASE,
    KST,
    LOGIN_PROBABILITIES,
    PAYER_ALLOCATION,
    PAYER_PROGRESS_MODIFIERS,
    PLATFORM_COUNTS,
    PLAYER_PROGRESS_MODIFIERS,
    PLAYER_TYPE_COUNTS,
    RARITY_GACHA_WEIGHTS,
    SIGNUP_BUCKETS,
    SPECIAL_CHARACTER_GACHA_WEIGHTS,
    USER_COUNT,
    SignupBucket,
)


def clamp(value: float, minimum: float, maximum: float) -> float:
    """값을 코드에 지정된 최소·최대 경계 안으로 제한한다.

    Args:
        value: 제한할 값.
        minimum: 반환값의 하한으로 사용할 값.
        maximum: 반환값의 상한으로 사용할 값.

    Returns:
        ``max(minimum, min(value, maximum))``으로 계산한 값.
    """
    return max(minimum, min(value, maximum))


def interpolate_integer(
    minimum: int,
    maximum: int,
    score: float,
) -> int:
    """두 정수 경계를 score 비율로 선형 보간해 정수로 반올림한다.

    Args:
        minimum: score가 0일 때의 기준값.
        maximum: score가 1일 때의 기준값.
        score: 두 경계 사이 위치를 계산할 비율. 함수 자체는 범위를
            0 이상 1 이하로 제한하지 않는다.

    Returns:
        두 경계가 같으면 그 값, 아니면 선형 보간 후 반올림한 정수.
    """
    if minimum == maximum:
        return minimum

    value = minimum + ((maximum - minimum) * score)
    return int(round(value))


def create_exact_labels(
    counts: Dict[str, int],
    rng: random.Random,
) -> List[str]:
    """라벨별 지정 개수만큼 목록을 만든 뒤 순서를 섞는다.

    Args:
        counts: 라벨을 키, 생성할 개수를 값으로 가진 딕셔너리.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        각 라벨이 지정 개수만큼 포함된 무작위 순서의 새 목록.
    """
    labels: List[str] = []

    for label, count in counts.items():
        labels.extend([label] * count)

    rng.shuffle(labels)
    return labels


def create_signup_bucket_list(
    rng: random.Random,
) -> List[SignupBucket]:
    """가입 기간 버킷을 설정 인원수만큼 복제해 순서를 섞는다.

    Args:
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        각 ``SignupBucket``이 자체 ``count``만큼 포함된 무작위 순서의
        새 목록.
    """
    buckets: List[SignupBucket] = []

    for bucket in SIGNUP_BUCKETS:
        buckets.extend([bucket] * bucket.count)

    rng.shuffle(buckets)
    return buckets


def assign_payer_profiles(
    player_types: Sequence[str],
    rng: random.Random,
) -> List[str]:
    """플레이 성향별 고정 배정표에 맞춰 결제 성향을 할당한다.

    Args:
        player_types: 사용자 순서와 같은 플레이 성향 시퀀스.
        rng: 성향별 사용자 인덱스를 재현 가능하게 섞는 난수 생성기.

    Returns:
        입력 사용자 순서를 유지한 결제 성향 목록. 배정되지 않은 사용자는
        ``"non_payer"``이고, 설정된 인원만 ``low``, ``middle``, ``high``로
        바뀐다. 입력 시퀀스는 변경하지 않는다.

    Raises:
        KeyError: 설정에 없는 플레이 성향이 입력되거나 성향별 결제 배정
            설정이 없는 경우.
    """
    payer_profiles = ["non_payer"] * len(player_types)

    indexes_by_player_type: Dict[str, List[int]] = {
        player_type: []
        for player_type in PLAYER_TYPE_COUNTS
    }

    for index, player_type in enumerate(player_types):
        indexes_by_player_type[player_type].append(index)

    for player_type, indexes in indexes_by_player_type.items():
        rng.shuffle(indexes)

        allocation = PAYER_ALLOCATION[player_type]
        cursor = 0

        for payer_profile in ("low", "middle", "high"):
            count = allocation[payer_profile]

            selected_indexes = indexes[cursor : cursor + count]

            for selected_index in selected_indexes:
                payer_profiles[selected_index] = payer_profile

            cursor += count

    return payer_profiles


def generate_signup_at(
    bucket: SignupBucket,
    rng: random.Random,
) -> datetime:
    """가입 기간 버킷 안에서 KST 기준 가입 일시를 생성한다.

    Args:
        bucket: 분석 시작일 전 최소·최대 경과 일수가 담긴 가입 버킷.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        선택된 경과 일수의 날짜에서 00:00:00부터 23:59:59 사이로 생성한
        ``Asia/Seoul`` timezone-aware 가입 일시.
    """
    days_before = rng.randint(
        bucket.min_days,
        bucket.max_days,
    )

    seconds_after_midnight = rng.randint(0, 86_399)

    signup_day = ANALYSIS_START - timedelta(days=days_before)

    return signup_day + timedelta(seconds=seconds_after_midnight)


def generate_initial_state(
    bucket: SignupBucket,
    player_type: str,
    payer_profile: str,
    rng: random.Random,
) -> tuple[int, int, int]:
    """가입 버킷과 사용자 성향을 반영한 초기 성장 상태를 생성한다.

    동일한 기본 beta 분포 점수에 플레이·결제 보정과 항목별 작은 난수
    편차를 적용하되, 각 점수는 0 이상 1 이하로 제한한다.

    Args:
        bucket: 레벨·전투력·스테이지의 최소·최대값이 담긴 가입 버킷.
        player_type: 초기 진행도 보정에 사용할 플레이 성향.
        payer_profile: 초기 진행도 보정에 사용할 결제 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        ``(계정 레벨, 현재 전투력, 현재 진행 스테이지 ID)`` 순서의 tuple.

    Raises:
        KeyError: 플레이 성향이나 결제 성향에 대응하는 보정값이 없는 경우.
    """
    # 중앙값 부근이 상대적으로 많이 생성되는 분포
    base_score = rng.betavariate(2.2, 2.2)

    progress_modifier = (
        PLAYER_PROGRESS_MODIFIERS[player_type]
        + PAYER_PROGRESS_MODIFIERS[payer_profile]
    )

    level_score = clamp(
        base_score
        + progress_modifier
        + rng.uniform(-0.05, 0.05),
        0.0,
        1.0,
    )

    power_score = clamp(
        base_score
        + progress_modifier
        + rng.uniform(-0.08, 0.08),
        0.0,
        1.0,
    )

    stage_score = clamp(
        base_score
        + progress_modifier
        + rng.uniform(-0.10, 0.05),
        0.0,
        1.0,
    )

    account_level = interpolate_integer(
        bucket.level_min,
        bucket.level_max,
        level_score,
    )

    current_power = interpolate_integer(
        bucket.power_min,
        bucket.power_max,
        power_score,
    )

    current_stage_id = interpolate_integer(
        bucket.stage_min,
        bucket.stage_max,
        stage_score,
    )

    return account_level, current_power, current_stage_id

def determine_initial_account_exp_total(
    account_level: int,
    required_exp_by_level: dict[int, int],
    rng: random.Random,
) -> int:
    """초기 계정 레벨 범위에 맞는 누적 계정 경험치를 생성한다.

    현재 레벨의 필요 누적 경험치부터 더 높은 레벨 중 가장 가까운 레벨의
    필요 누적 경험치 직전까지에서 값을 선택한다. 마스터 딕셔너리의 삽입
    순서에는 의존하지 않으며, 최고 레벨에는 해당 레벨의 최소 경험치를
    그대로 사용한다.

    Args:
        account_level: 초기 누적 경험치를 생성할 계정 레벨.
        required_exp_by_level: 계정 레벨을 키로, 해당 레벨의 필요 누적
            경험치를 값으로 갖는 마스터 데이터.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        현재 레벨 이상이면서 다음 레벨 미만인 초기 누적 계정 경험치. 최고
        레벨이면 현재 레벨의 필요 누적 경험치.

    Raises:
        ValueError: 마스터 데이터가 비어 있거나 ``account_level``이 마스터
            데이터에 없는 경우.
    """

    if required_exp_by_level == {}:
        raise ValueError("required_exp_by_level cannot be empty")

    if account_level not in required_exp_by_level:
        raise ValueError("account_level must exist in required_exp_by_level")

    min_exp = required_exp_by_level[account_level]

    if account_level == max(required_exp_by_level):
        return min_exp

    level_list = []

    for level in required_exp_by_level:
        if account_level < level:
            level_list.append(level)

    next_exp = required_exp_by_level[min(level_list)]

    return rng.randint(min_exp, next_exp - 1)


def generate_sensitivity(
    base_value: float,
    rng: random.Random,
) -> float:
    """기준 민감도에 작은 편차를 더해 허용 범위로 제한한다.

    Args:
        base_value: 민감도 생성의 기준값.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        기준값에 -0.05 이상 0.05 이하 편차를 더하고 0.05 이상 0.95
        이하로 제한한 뒤 소수점 넷째 자리로 반올림한 값.
    """
    value = base_value + rng.uniform(-0.05, 0.05)
    return round(clamp(value, 0.05, 0.95), 4)


def build_users(
    seed: int,
    required_exp_by_level: dict[int, int],
) -> List[GeneratedUser]:
    """고정 분포와 전역 seed로 합성 사용자 100명을 생성한다.

    하나의 전역 RNG를 분포 배정과 모든 사용자의 초기 상태 생성에 공유한다.
    사용자별 ``random_seed``는 후속 생성용으로 계산해 프로필에 기록하며,
    이 함수의 초기 상태 생성에는 사용하지 않는다.

    Args:
        seed: 전체 사용자 분포와 초기 상태를 재현하기 위한 난수 seed.
        required_exp_by_level: 생성된 계정 레벨에 맞는 초기 누적 경험치를
            결정할 레벨별 필요 누적 경험치 마스터 데이터.

    Returns:
        사용자 ID 1부터 100까지의 계정 상태와 내부 행동 프로필을 담은
        ``GeneratedUser`` 목록. 각 사용자의 전용 seed는 전역 seed와
        사용자 ID로 계산한다.

    Raises:
        RuntimeError: 가입 버킷·플랫폼·플레이·결제 성향 목록의 길이가 모두
            설정 사용자 수 100과 일치하지 않는 경우.
        ValueError: 레벨 마스터가 비어 있거나 생성된 계정 레벨이 마스터에
            없는 경우.
        KeyError: 사용자 성향에 필요한 설정값이 없는 경우.
    """
    rng = random.Random(seed)

    signup_buckets = create_signup_bucket_list(rng)
    platforms = create_exact_labels(PLATFORM_COUNTS, rng)
    player_types = create_exact_labels(PLAYER_TYPE_COUNTS, rng)

    payer_profiles = assign_payer_profiles(
        player_types=player_types,
        rng=rng,
    )

    if not (
        len(signup_buckets)
        == len(platforms)
        == len(player_types)
        == len(payer_profiles)
        == USER_COUNT
    ):
        raise RuntimeError("사용자 분포 설정의 합계가 100명이 아닙니다.")

    generated_users: List[GeneratedUser] = []

    for index in range(USER_COUNT):
        user_id = index + 1

        bucket = signup_buckets[index]
        platform = platforms[index]
        player_type = player_types[index]
        payer_profile = payer_profiles[index]

        signup_at = generate_signup_at(
            bucket=bucket,
            rng=rng,
        )

        (
            account_level,
            current_power,
            current_stage_id,
        ) = generate_initial_state(
            bucket=bucket,
            player_type=player_type,
            payer_profile=payer_profile,
            rng=rng,
        )
        account_exp_total = determine_initial_account_exp_total(
            account_level=account_level,
            required_exp_by_level=required_exp_by_level,
            rng=rng,
        )

        generated_users.append(
            GeneratedUser(
                user_id=user_id,
                signup_at=signup_at,
                platform=platform,
                account_level=account_level,
                account_exp_total=account_exp_total,
                current_power=current_power,
                current_stage_id=current_stage_id,
                player_type=player_type,
                payer_profile=payer_profile,
                login_probability=LOGIN_PROBABILITIES[player_type],
                failure_sensitivity=generate_sensitivity(
                    FAILURE_SENSITIVITY_BASE[player_type],
                    rng,
                ),
                crash_sensitivity=generate_sensitivity(
                    CRASH_SENSITIVITY_BASE[player_type],
                    rng,
                ),
                random_seed=(seed * 10_000) + user_id,
            )
        )

    return generated_users


def determine_initial_user_character_count(
    account_age_days: int,
    has_historical_stage_attempts: bool,
    rng: random.Random,
) -> int:
    """계정 연령과 과거 전투 유무로 초기 보유 캐릭터 수를 정한다.

    과거 전투가 있는 사용자는 3인 파티 구성이 가능하도록 연령 구간의
    최솟값을 3까지 올린다.

    Args:
        account_age_days: 가입 후 지난 0 이상의 일수.
        has_historical_stage_attempts: 분석 시작 전 전투 이력이 있는지 여부.
        rng: 재현 가능한 초기 캐릭터 수 생성을 위해 주입한 난수 생성기.

    Returns:
        계정 연령 구간에 설정된 최소·최대 보유 수 사이의 정수.

    Raises:
        ValueError: 계정 연령이 음수인 경우.
    """

    if account_age_days < 0:
        raise ValueError("account_age_days cannot be negative")

    if 0 <= account_age_days <= 7:
        min_value, max_value = 1, 3
    elif 8 <= account_age_days <= 30:
        min_value, max_value = 2, 5
    elif 31 <= account_age_days <= 90:
        min_value, max_value = 3, 7
    elif 91 <= account_age_days <= 180:
        min_value, max_value = 5, 8
    else:
        min_value, max_value = 6, 8

    if has_historical_stage_attempts and min_value < 3:
        min_value = 3

    return rng.randint(min_value, max_value)


def determine_initial_starter_character_id(
    characters_by_id: dict[int, CharacterConfig],
) -> int:
    """캐릭터 마스터에서 튜토리얼 기본 캐릭터 ARON의 ID를 찾는다.

    Args:
        characters_by_id: 캐릭터 ID별 ``CharacterConfig`` 딕셔너리.

    Returns:
        ``character_code``가 ``"ARON"``인 캐릭터 ID.

    Raises:
        ValueError: ARON 캐릭터가 없는 경우.
    """

    for character_id, character in characters_by_id.items():
        if character.character_code == "ARON":
            return character_id

    raise ValueError("ARON starter character not found")


def select_initial_additional_character_id(
    owned_character_ids: list[int],
    reference_time: datetime,
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> int:
    """획득 가능한 미보유 캐릭터 중 초기 추가 캐릭터 하나를 선택한다.

    출시 시각이 기준 시각 이하이고 활성 상태인 미보유 캐릭터만 후보로
    삼는다. 일반 캐릭터는 등급별 전체 가중치를 같은 등급의 후보 수로
    나누며, ADENA는 일반 5성 후보 수에서 제외하고 전용 가중치를 적용한다.

    Args:
        owned_character_ids: 이미 보유한 캐릭터 ID 목록. 변경하지 않는다.
        reference_time: 출시 여부를 판정할 기준 시각.
        characters_by_id: 캐릭터 ID별 ``CharacterConfig`` 딕셔너리.
        rng: 재현 가능한 가중 선택을 위해 주입한 난수 생성기.

    Returns:
        가중 선택된 추가 캐릭터 ID.

    Raises:
        ValueError: 출시·활성·미보유 조건을 만족하는 후보가 없는 경우.
        KeyError: 일반 캐릭터 등급 또는 특별 캐릭터 코드의 가중치 설정이
            없는 경우.
        TypeError: 캐릭터 출시 시각과 기준 시각을 비교할 수 없는 경우.
    """

    unowned_characters = {
        character_id: character
        for character_id, character in characters_by_id.items()
        if (
            character_id not in owned_character_ids
            and character.released_at <= reference_time
            and character.is_active is True
        )
    }

    if not unowned_characters:
        raise ValueError("no eligible additional characters")

    rarity_counts = {}

    for character in unowned_characters.values():
        if character.character_code == "ADENA":
            continue

        rarity_counts[character.rarity] = (
            rarity_counts.get(character.rarity, 0) + 1
        )

    candidate_ids = []
    candidate_weights = []

    for character_id, character in unowned_characters.items():
        if character.character_code == "ADENA":
            candidate_ids.append(character_id)
            candidate_weights.append(
                SPECIAL_CHARACTER_GACHA_WEIGHTS[character.character_code]
            )
        else:
            candidate_ids.append(character_id)
            candidate_weights.append(
                RARITY_GACHA_WEIGHTS[character.rarity]
                / rarity_counts[character.rarity]
            )

    return rng.choices(
        candidate_ids,
        weights=candidate_weights,
        k=1,
    )[0]


def determine_initial_owned_character_ids(
    target_character_count: int,
    reference_time: datetime,
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> list[int]:
    """초기 보유 목표 수에 맞추어 캐릭터 ID를 선택한다.

    ARON을 시작 캐릭터로 먼저 포함하고, 기준 시각까지 출시된 활성
    캐릭터만 추가한다. 후보가 목표보다 적으면 가능한 캐릭터만 반환한다.

    Args:
        target_character_count: starter를 포함한 1 이상의 목표 보유 수.
        reference_time: 캐릭터 출시 여부를 판정할 기준 시각.
        characters_by_id: 캐릭터 ID별 ``CharacterConfig`` 딕셔너리.
        rng: 재현 가능한 합성 데이터 생성용 난수 생성기.

    Returns:
        starter ID가 맨 앞에 있는 중복 없는 캐릭터 ID 목록.

    Raises:
        ValueError: 목표 보유 수가 양수가 아니거나 ARON이 없는 경우.
        KeyError: 추가 캐릭터의 가중치 설정이 없는 경우.
        TypeError: 캐릭터 출시 시각과 기준 시각을 비교할 수 없는 경우.
    """
    if target_character_count <= 0:
        raise ValueError("target_character_count must be greater than 0")

    starter_id = determine_initial_starter_character_id(
        characters_by_id=characters_by_id
    )

    owned_character_ids = [starter_id]

    eligible_additional_count = sum(
        1
        for character_id, character in characters_by_id.items()
        if (
            character_id != starter_id
            and character.released_at <= reference_time
            and character.is_active is True
        )
    )

    max_character_count = 1 + eligible_additional_count

    final_target_count = min(
        target_character_count,
        max_character_count,
    )

    for _ in range(final_target_count - 1):
        owned_character_ids.append(
            select_initial_additional_character_id(
                owned_character_ids=owned_character_ids,
                reference_time=reference_time,
                characters_by_id=characters_by_id,
                rng=rng,
            )
        )

    return owned_character_ids


def determine_initial_character_acquired_at(
    signup_at: datetime,
    reference_time: datetime,
    must_exist_before: Optional[datetime],
    rng: random.Random,
    released_at: Optional[datetime] = None,
) -> datetime:
    """초기 캐릭터 획득 시각을 초 단위로 생성한다.

    Args:
        signup_at: 획득 시각의 inclusive lower bound.
        reference_time: 기본적인 inclusive upper bound.
        must_exist_before: 캐릭터가 반드시 해당 시각 이전에 존재해야 하는
            경우의 exclusive upper bound. ``reference_time``보다 늦으면
            upper bound로 사용하지 않는다.
        rng: 재현 가능한 합성 데이터 생성용 난수 생성기.
        released_at: 최초 획득 가능 시각. 지정하면 signup_at과의 최댓값을
            포함 하한으로 사용한다. None은 기존 결과와 RNG 동작을 유지한다.

    Returns:
        적용되는 포함 하한에서 정수 초 오프셋을 더한 획득 시각.
        reference_time 이하여야 하며 must_exist_before가 있으면 그보다 빠르다.

    Raises:
        ValueError: 기준 시각이 가입 시각보다 빠르거나
            ``must_exist_before``가 가입 시각보다 늦지 않은 경우,
            또는 출시 하한을 만족하는 추첨 구간이 없는 경우.
    """

    if reference_time < signup_at:
        raise ValueError(
            "reference_time cannot be earlier than signup_at"
        )

    if must_exist_before is not None and must_exist_before <= signup_at:
        raise ValueError(
            "must_exist_before must be later than signup_at"
        )

    if released_at is not None:
        lower_bound = max(signup_at, released_at)
        if lower_bound > reference_time:
            raise ValueError("no valid acquisition time: released_at is after reference_time")
        if must_exist_before is not None and lower_bound >= must_exist_before:
            raise ValueError("no valid acquisition time before must_exist_before")
        if must_exist_before is not None and must_exist_before <= reference_time:
            # 1초 미만의 유효 구간도 포함하되 배타적 상한에 도달하는 오프셋은 제외한다.
            maximum_offset = (
                must_exist_before - lower_bound - timedelta(microseconds=1)
            ) // timedelta(seconds=1)
        else:
            maximum_offset = (reference_time - lower_bound) // timedelta(seconds=1)
        return lower_bound + timedelta(seconds=rng.randint(0, maximum_offset))

    if must_exist_before is None:
        result_date = signup_at + timedelta(
            seconds=rng.randint(
                0,
                int((reference_time - signup_at).total_seconds()),
            )
        )
    elif must_exist_before <= reference_time:
        result_date = signup_at + timedelta(
            seconds=rng.randint(
                0,
                int((must_exist_before - signup_at).total_seconds()) - 1,
            )
        )
    else:
        result_date = signup_at + timedelta(
            seconds=rng.randint(
                0,
                int((reference_time - signup_at).total_seconds()),
            )
        )

    return result_date


def generate_initial_character_acquired_at_by_id(
    owned_character_ids: list[int],
    signup_at: datetime,
    reference_time: datetime,
    first_historical_attempt_at: Optional[datetime],
    rng: random.Random,
    released_at_by_id: Optional[dict[int, datetime]] = None,
) -> dict[int, datetime]:
    """초기 보유 캐릭터별 획득 시각을 생성한다.

    Args:
        owned_character_ids: starter가 첫 번째인 초기 보유 캐릭터 ID
            목록. 입력 순서를 유지하고 변경하지 않는다.
        signup_at: starter 획득 시각이자 나머지 획득 시각의 inclusive
            lower bound.
        reference_time: 일반 획득 시각의 inclusive upper bound.
        first_historical_attempt_at: 분석 시작 전 stage attempt가 있을
            경우 조기 확보 대상 3명에게 적용할 exclusive upper bound.
            출시 매핑이 없으면 기존 첫 3명, 있으면 목록 순서의 적격 3명이다.
            이력이 없으면 ``None``.
        rng: 재현 가능한 합성 데이터 생성용 난수 생성기.
        released_at_by_id: 보유 ID별 출시 datetime. None은 기존 결과·RNG를
            유지한다. 지정 시 모든 보유 ID의 유효한 정보가 필요하며 추가 키는
            허용한다. starter는 목록 첫 번째 ARON이라는 기존 계약을 따른다.

    Returns:
        보유 캐릭터 ID별 획득 시각 딕셔너리. starter는
        ``signup_at``을 사용한다.

    Raises:
        ValueError: 보유 목록이 비어 있거나 기준 시각이 가입 시각보다
            빠른 경우, 또는 historical attempt가 있지만 보유 캐릭터가
            3명 미만이거나 제한 시각을 적용할 수 없는 경우. 새 출시 경로는
            중복/무효 ID, 누락/무효 출시 정보, 가입 시 미출시 starter,
            빈 획득 구간과 조기 확보 적격 3명 부족도 추첨 전에 거부한다.
        TypeError: 기존 경로에서 서로 비교할 수 없는 datetime이 전달된 경우.
    """
    if not owned_character_ids:
        raise ValueError("owned_character_ids cannot be empty")

    if reference_time < signup_at:
        raise ValueError(
            "reference_time cannot be earlier than signup_at"
        )

    if (
        first_historical_attempt_at is not None
        and len(owned_character_ids) < 3
    ):
        raise ValueError(
            "at least 3 owned characters are required for historical attempts"
        )

    if released_at_by_id is not None:
        if not isinstance(released_at_by_id, dict):
            raise ValueError("released_at_by_id must be a dictionary")
        if (
            any(isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0 for cid in owned_character_ids)
            or len(set(owned_character_ids)) != len(owned_character_ids)
        ):
            raise ValueError("owned character IDs must be distinct positive integers")
        for cid in owned_character_ids:
            if cid not in released_at_by_id or not isinstance(released_at_by_id[cid], datetime):
                raise ValueError(f"valid released_at is required for owned character_id={cid}")
        if first_historical_attempt_at is not None and not isinstance(first_historical_attempt_at, datetime):
            raise ValueError("first_historical_attempt_at must be a datetime")
        try:
            if released_at_by_id[owned_character_ids[0]] > signup_at:
                raise ValueError("ARON starter must be released by signup_at")
            available_from_by_id = {
                cid: max(signup_at, released_at_by_id[cid]) for cid in owned_character_ids
            }
            if any(at > reference_time for at in available_from_by_id.values()):
                raise ValueError("no valid acquisition time: owned character released after reference_time")
            early_ids = (
                [cid for cid in owned_character_ids if available_from_by_id[cid] < first_historical_attempt_at]
                if first_historical_attempt_at is not None else []
            )
        except TypeError as error:
            raise ValueError("release times must be comparable with acquisition bounds") from error
        if first_historical_attempt_at is not None and len(early_ids) < 3:
            raise ValueError("at least 3 characters must be acquirable before first_historical_attempt_at")
        early_ids = set(early_ids[:3])
        acquired_at_by_id = {owned_character_ids[0]: signup_at}
        for cid in owned_character_ids[1:]:
            acquired_at_by_id[cid] = determine_initial_character_acquired_at(
                signup_at=signup_at,
                reference_time=reference_time,
                must_exist_before=first_historical_attempt_at if cid in early_ids else None,
                rng=rng,
                released_at=released_at_by_id[cid],
            )
        return acquired_at_by_id

    acquired_at_by_id = {}
    acquired_at_by_id[owned_character_ids[0]] = signup_at

    if first_historical_attempt_at is None:
        for index in range(1, len(owned_character_ids)):
            acquired_at = determine_initial_character_acquired_at(
                signup_at=signup_at,
                reference_time=reference_time,
                must_exist_before=None,
                rng=rng,
            )
            acquired_at_by_id[owned_character_ids[index]] = acquired_at
    else:
        for index in range(1, len(owned_character_ids)):
            if index < 3:
                acquired_at = determine_initial_character_acquired_at(
                    signup_at=signup_at,
                    reference_time=reference_time,
                    must_exist_before=first_historical_attempt_at,
                    rng=rng,
                )
            else:
                acquired_at = determine_initial_character_acquired_at(
                    signup_at=signup_at,
                    reference_time=reference_time,
                    must_exist_before=None,
                    rng=rng,
                )
            acquired_at_by_id[owned_character_ids[index]] = acquired_at

    return acquired_at_by_id


def determine_initial_character_acquisition_source(
    character_id: int,
    starter_character_id: int,
) -> str:
    """초기 보유 캐릭터의 획득 경로를 결정한다.

    Args:
        character_id: 획득 경로를 결정할 캐릭터 ID.
        starter_character_id: 튜토리얼로 지급된 starter 캐릭터 ID.

    Returns:
        starter면 ``"tutorial"``, 나머지 초기 bootstrap 캐릭터면
        ``"historical"``.
    """
    if character_id == starter_character_id:
        return "tutorial"

    return "historical"


def determine_initial_character_power_contributions(
    owned_character_ids: list[int],
    current_user_power: int,
) -> dict[int, int]:
    """초기 보유 캐릭터별 현재 전투력 기여도를 결정한다.

    Args:
        owned_character_ids: 기여도를 분배할 보유 캐릭터 ID 목록.
            입력 순서를 유지하고 변경하지 않는다.
        current_user_power: 첫 최대 3명의 기여도 합과 일치시킬 현재
            사용자 전투력.

    Returns:
        보유 캐릭터 ID별 전투력 기여도. 나머지는 앞쪽부터
        1씩 배분하며, 4번째 이후는 3인 기준 기본 몫을 사용한다.

    Raises:
        ValueError: 보유 목록이 비어 있거나 현재 사용자 전투력이
            0 이하인 경우.
    """
    if not owned_character_ids:
        raise ValueError("owned_character_ids cannot be empty")

    if current_user_power <= 0:
        raise ValueError("current_user_power must be greater than 0")

    divisor = min(3, len(owned_character_ids))

    power_contribution_by_id = {}

    for character_id in owned_character_ids:
        power_contribution_by_id[character_id] = current_user_power // divisor

    remainder = current_user_power % divisor

    if remainder != 0:
        for index in range(remainder):
            power_contribution_by_id[owned_character_ids[index]] += 1

    return power_contribution_by_id


def build_initial_user_character_records(
    user_id: int,
    owned_character_ids: list[int],
    starter_character_id: int,
    acquired_at_by_id: dict[int, datetime],
    power_contribution_by_id: dict[int, int],
) -> list[dict[str, object]]:
    """초기 보유 캐릭터를 저장할 record 목록을 생성한다.

    Args:
        user_id: 캐릭터를 보유한 사용자 ID.
        owned_character_ids: record 생성 순서를 결정하는 보유 캐릭터
            ID 목록.
        starter_character_id: ``"tutorial"`` 획득 경로를 적용할 starter ID.
        acquired_at_by_id: 캐릭터 ID별 획득 시각 lookup.
        power_contribution_by_id: 캐릭터 ID별 전투력 기여도 lookup.

    Returns:
        보유 목록 순서대로 생성된 독립적인 record 딕셔너리
        목록. lookup의 추가 key는 무시한다.

    Raises:
        ValueError: 보유 목록이 비어 있거나, 보유 캐릭터의 획득 시각
            또는 전투력 기여도가 누락되었거나, starter가 보유 목록에
            없는 경우.
    """
    if not owned_character_ids:
        raise ValueError("owned_character_ids cannot be empty")

    if not set(owned_character_ids).issubset(acquired_at_by_id):
        raise ValueError("acquired_at is missing for owned characters")

    if not set(owned_character_ids).issubset(power_contribution_by_id):
        raise ValueError("power_contribution is missing for owned characters")

    if starter_character_id not in owned_character_ids:
        raise ValueError("starter_character_id must be owned")

    result = []

    for character_id in owned_character_ids:
        record = {}

        record["user_id"] = user_id
        record["character_id"] = character_id
        record["acquired_at"] = acquired_at_by_id[character_id]
        record["acquisition_source"] = determine_initial_character_acquisition_source(
            character_id=character_id,
            starter_character_id=starter_character_id,
        )
        record["breakthrough_level"] = 0
        record["power_contribution"] = power_contribution_by_id[character_id]

        result.append(record)

    return result


def build_initial_user_character_id_by_character_id(
    owned_character_ids: list[int],
    user_character_ids: list[int],
) -> dict[int, int]:
    """입력 순서에 따라 캐릭터 ID를 저장된 보유 캐릭터 ID에 연결한다.

    Args:
        owned_character_ids: 보유 캐릭터 레코드를 생성한 캐릭터 ID 순서.
        user_character_ids: 같은 순서로 INSERT가 반환한 보유 캐릭터 ID.

    Returns:
        캐릭터 ID를 키로 하는 ``user_character_id`` 매핑. 두 입력이
        비어 있으면 빈 딕셔너리.

    Raises:
        ValueError: 두 ID 목록의 길이가 다른 경우.
    """

    if len(owned_character_ids) != len(user_character_ids):
        raise ValueError(
            "owned_character_ids and user_character_ids must have the same length"
        )

    if not owned_character_ids and not user_character_ids:
        return {}

    result = {}

    for index in range(len(owned_character_ids)):
        result[owned_character_ids[index]] = user_character_ids[index]

    return result


def determine_initial_current_stage_cleared(
    account_age_days: int,
) -> bool:
    """분석 시작 시점의 계정 나이로 현재 스테이지 클리어 여부를 정한다.

    Args:
        account_age_days: 0 이상인 계정 경과 일수.

    Returns:
        0~180일이면 ``False``, 181일 이상이면 ``True``.

    Raises:
        ValueError: 계정 경과 일수가 음수인 경우.
    """

    if account_age_days < 0:
        raise ValueError("account_age_days must be greater than or equal to 0")

    return 180 < account_age_days


def calculate_account_age_days(
    signup_at: datetime,
    analysis_start: datetime,
) -> int:
    """KST 달력 날짜를 기준으로 분석 시작일의 계정 나이를 계산한다.

    Args:
        signup_at: 계정 가입 일시.
        analysis_start: 계정 나이를 계산할 분석 시작 일시.

    Returns:
        두 일시를 KST 날짜로 변환한 뒤 계산한 경과 일수.

    Raises:
        ValueError: 가입 일시가 분석 시작 일시보다 늦은 경우.
    """
    signup_date = signup_at.astimezone(KST).date()
    analysis_date = analysis_start.astimezone(KST).date()

    if analysis_start < signup_at:
        raise ValueError("signup_at cannot be later than analysis_start")

    return (analysis_date - signup_date).days


def generate_initial_user_character_data(
    user_id: int,
    signup_at: datetime,
    analysis_start: datetime,
    current_user_power: int,
    stage_attempt_histories: list[dict[str, object]],
    characters_by_id: dict[int, CharacterConfig],
    rng: random.Random,
) -> tuple[
    list[dict[str, object]],
    list[int],
    dict[int, datetime],
]:
    """사용자의 초기 보유 캐릭터 데이터와 후속 저장용 값을 생성한다.

    기존 보유 수·가중 선택을 유지하고 선택된 CharacterConfig의 released_at을
    획득 시각 helper에 전달한다. 출시 하한과 과거 전투 전 3인 확보는 해당
    helper가 검증하며, 추가 캐릭터 선택이나 별도 RNG 추첨은 수행하지 않는다.

    Args:
        user_id: 초기 캐릭터를 생성할 사용자 ID.
        signup_at: 사용자 가입 일시.
        analysis_start: 초기 상태의 기준이 되는 분석 시작 일시.
        current_user_power: 초기 파티 전투력의 기준값.
        stage_attempt_histories: 시각순으로 정렬된 과거 스테이지 도전 이력.
        characters_by_id: 캐릭터 ID별 마스터 데이터.
        rng: 캐릭터 수·보유 목록·획득 시각 생성에 공유할 난수 생성기.

    Returns:
        ``(보유 캐릭터 저장 레코드, 캐릭터 ID 목록, 캐릭터 ID별 획득
        시각)`` tuple.

    Raises:
        ValueError: 계정 나이, 선택된 캐릭터 master 또는 출시·획득 조건이
            유효하지 않은 경우.
        KeyError: 도전 이력이나 캐릭터 설정에 필요한 값이 없는 경우.
        TypeError: 입력 datetime끼리 비교할 수 없는 경우.
    """
    account_age_days = calculate_account_age_days(
        signup_at=signup_at,
        analysis_start=analysis_start,
    )

    target_character_count = determine_initial_user_character_count(
        account_age_days=account_age_days,
        has_historical_stage_attempts=bool(stage_attempt_histories),
        rng=rng,
    )

    owned_character_ids = determine_initial_owned_character_ids(
        target_character_count=target_character_count,
        reference_time=analysis_start,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    starter_character_id = owned_character_ids[0]

    first_historical_attempt_at = (
        stage_attempt_histories[0]["attempted_at"]
        if stage_attempt_histories
        else None
    )

    released_at_by_id = {}
    for character_id in owned_character_ids:
        character = characters_by_id[character_id]
        if not isinstance(character, CharacterConfig) or character.character_id != character_id:
            raise ValueError(f"invalid character master for character_id={character_id}")
        released_at_by_id[character_id] = character.released_at

    acquired_at_by_id = generate_initial_character_acquired_at_by_id(
        owned_character_ids=owned_character_ids,
        signup_at=signup_at,
        reference_time=analysis_start,
        first_historical_attempt_at=first_historical_attempt_at,
        rng=rng,
        released_at_by_id=released_at_by_id,
    )

    power_contribution_by_id = determine_initial_character_power_contributions(
        owned_character_ids=owned_character_ids,
        current_user_power=current_user_power,
    )

    user_character_records = build_initial_user_character_records(
        user_id=user_id,
        owned_character_ids=owned_character_ids,
        starter_character_id=starter_character_id,
        acquired_at_by_id=acquired_at_by_id,
        power_contribution_by_id=power_contribution_by_id,
    )

    return (
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
    )
