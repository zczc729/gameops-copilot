from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class CharacterConfig:
    """캐릭터 선택에 필요한 기준 정보 스냅샷을 보관한다.

    ``released_at``은 캐릭터가 획득 후보에 포함될 수 있는 최초 시각이며,
    ``is_active``는 현재 생성 대상 포함 여부를 나타낸다. ``is_pickup``은
    소환의 rarity/pickup 그룹 구분에 사용한다. 초기 캐릭터 선택에서는
    ``is_pickup`` 대신 등급과 ADENA 캐릭터 코드를 기준으로 가중치를 정한다.
    """

    character_id: int
    character_code: str
    name: str
    rarity: int
    role: str
    released_at: datetime
    is_pickup: bool
    is_active: bool
