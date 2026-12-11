from dataclasses import dataclass
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class SessionUserProfile:
    """세션 생성에 필요한 사용자 행동 프로필을 보관한다."""

    user_id: int
    platform: str
    player_type: str
    login_probability: float
    random_seed: int


@dataclass(frozen=True)
class GameVersion:
    """플랫폼별 게임 버전의 적용 기간을 보관한다."""

    game_version_id: int
    platform: str
    version_name: str
    released_at: datetime
    retired_at: Optional[datetime]
