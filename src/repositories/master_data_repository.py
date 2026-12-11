from sqlalchemy import text

from src.database import engine
from src.models.character_models import CharacterConfig
from src.models.stage_models import StageConfig


def fetch_required_exp_by_level() -> dict[int, int]:
    """계정 레벨별 필요 누적 경험치 마스터 데이터를 조회한다.

    ``ops.account_levels``를 계정 레벨 오름차순으로 읽고 계정 레벨을 키,
    필요 누적 경험치를 값으로 갖는 딕셔너리로 변환한다.

    내부 engine.connect()로 ops.account_levels를 SELECT하고 연결을 닫는다. DB 변경과 transaction
    commit은 수행하지 않는다.

    Returns:
        ``{account_level: required_total_exp}`` 형태의 레벨 마스터 딕셔너리.

    Raises:
        ValueError: 조회된 계정 레벨 마스터 데이터가 없는 경우.
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    query = text(
        """
        SELECT
            a.account_level,
            a.required_total_exp
        FROM ops.account_levels AS a
        ORDER BY a.account_level
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query)
        rows = result.mappings().all()

    level_info = {
        row["account_level"]: row["required_total_exp"]
        for row in rows
    }

    if not level_info:
        raise ValueError("account_levels master data is empty")

    return level_info


def fetch_stage_configs_by_id() -> dict[int, StageConfig]:
    """스테이지 마스터를 ID별 전투 생성 설정으로 조회한다.

    내부 engine.connect()로 ops.stages 전체를 stage_order 순서로 SELECT한다. 활성 조건 필터와 DB 변경은 없으며
    연결 종료 시 읽기 transaction을 닫는다.

    Returns:
        ``stage_id``를 키로 하고 진행 순서, 권장 전투력, 재도전 비용,
        최초·반복 보상과 계정 경험치를 담은 ``StageConfig``를 값으로 하는
        딕셔너리.

    Raises:
        ValueError: 조회된 스테이지 마스터 데이터가 없는 경우.
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    query = text(
        """
        SELECT
            s.stage_id,
            s.stage_order,
            s.base_recommended_power,
            s.retry_stamina_cost,
            s.first_clear_gold,
            s.repeat_clear_gold,
            s.first_clear_material,
            s.repeat_clear_material,
            s.account_exp
        FROM ops.stages AS s
        ORDER BY s.stage_order
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query)
        rows = result.mappings().all()

    stages: dict[int, StageConfig] = {}

    for row in rows:
        stages[row["stage_id"]] = StageConfig(
            stage_id=row["stage_id"],
            stage_order=row["stage_order"],
            base_recommended_power=row["base_recommended_power"],
            retry_stamina_cost=row["retry_stamina_cost"],
            first_clear_gold=row["first_clear_gold"],
            repeat_clear_gold=row["repeat_clear_gold"],
            first_clear_material=row["first_clear_material"],
            repeat_clear_material=row["repeat_clear_material"],
            account_exp=row["account_exp"],
        )

    if not stages:
        raise ValueError("stages master data is empty")

    return stages


def fetch_character_configs_by_id() -> dict[int, CharacterConfig]:
    """초기 캐릭터·소환·파티 생성에 사용할 캐릭터 마스터를 ID별로 조회한다.

    내부 engine.connect()로 ops.characters 전체를 character_id 순서로 SELECT한다. 활성/출시 필터는 호출자가
    적용하며 DB 변경이나 commit은 없다.

    Returns:
        ``character_id``를 키로 하고 코드, 이름, 등급, 역할, 출시 시각,
        픽업·활성 상태를 담은 ``CharacterConfig``를 값으로 하는 딕셔너리.

    Raises:
        ValueError: 조회된 캐릭터 마스터 데이터가 없는 경우.
        SQLAlchemyError: 데이터베이스 연결 또는 조회가 실패한 경우.
    """

    query = text(
        """
        SELECT
            c.character_id,
            c.character_code,
            c.name,
            c.rarity,
            c.role,
            c.released_at,
            c.is_pickup,
            c.is_active
        FROM ops.characters AS c
        ORDER BY c.character_id
        """
    )

    with engine.connect() as connection:
        result = connection.execute(query)
        rows = result.mappings().all()

    characters: dict[int, CharacterConfig] = {}

    for row in rows:
        characters[row["character_id"]] = CharacterConfig(
            character_id=row["character_id"],
            character_code=row["character_code"],
            name=row["name"],
            rarity=row["rarity"],
            role=row["role"],
            released_at=row["released_at"],
            is_pickup=row["is_pickup"],
            is_active=row["is_active"],
        )

    if not characters:
        raise ValueError("characters master data is empty")

    return characters
