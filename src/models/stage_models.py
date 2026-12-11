from dataclasses import dataclass


@dataclass(frozen=True)
class StageConfig:
    """스테이지 전투 생성에 필요한 진행·보상 기준 정보를 보관한다.

    ``stage_id``는 저장 식별자이고 ``stage_order``는 순차 진행 판단에
    사용하는 별도 순서다. 보상과 권장 전투력은 전투 생성 시점의 기준값이다.
    """

    stage_id: int
    stage_order: int
    base_recommended_power: int
    retry_stamina_cost: int
    first_clear_gold: int
    repeat_clear_gold: int
    first_clear_material: int
    repeat_clear_material: int
    account_exp: int
