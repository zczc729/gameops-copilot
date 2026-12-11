from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Tuple
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

ANALYSIS_START = datetime(2026, 9, 25, 0, 0, 0, tzinfo=KST)

USER_COUNT = 100
DEFAULT_RANDOM_SEED = 42
MAX_BREAKTHROUGH_LEVEL = 6


@dataclass(frozen=True)
class SignupBucket:
    """가입 경과일별 사용자 수와 초기 성장 범위를 정의한다."""

    name: str
    count: int
    min_days: int
    max_days: int
    level_min: int
    level_max: int
    stage_min: int
    stage_max: int
    power_min: int
    power_max: int


SIGNUP_BUCKETS: Tuple[SignupBucket, ...] = (
    SignupBucket(
        name="days_1_7",
        count=15,
        min_days=1,
        max_days=7,
        level_min=1,
        level_max=12,
        stage_min=1,
        stage_max=4,
        power_min=700,
        power_max=1300,
    ),
    SignupBucket(
        name="days_8_30",
        count=30,
        min_days=8,
        max_days=30,
        level_min=8,
        level_max=30,
        stage_min=3,
        stage_max=8,
        power_min=1100,
        power_max=2300,
    ),
    SignupBucket(
        name="days_31_90",
        count=35,
        min_days=31,
        max_days=90,
        level_min=20,
        level_max=55,
        stage_min=5,
        stage_max=10,
        power_min=1800,
        power_max=3800,
    ),
    SignupBucket(
        name="days_91_180",
        count=15,
        min_days=91,
        max_days=180,
        level_min=40,
        level_max=75,
        stage_min=8,
        stage_max=10,
        power_min=3000,
        power_max=5000,
    ),
    SignupBucket(
        name="days_181_plus",
        count=5,
        min_days=181,
        max_days=240,
        level_min=60,
        level_max=90,
        stage_min=10,
        stage_max=10,
        power_min=4500,
        power_max=6500,
    ),
)


PLATFORM_COUNTS: Dict[str, int] = {
    "android": 55,
    "ios": 45,
}


PLAYER_TYPE_COUNTS: Dict[str, int] = {
    "light": 35,
    "normal": 40,
    "hardcore": 15,
    "churn_risk": 10,
}

LOGIN_PROBABILITIES: Dict[str, float] = {
    "light": 0.60,
    "normal": 0.82,
    "hardcore": 0.96,
    "churn_risk": 0.50,
}

DAILY_SESSION_COUNT_DISTRIBUTIONS: Dict[
    str,
    Tuple[Tuple[int, int], ...],
] = {
    "light": (
        (1, 85),
        (2, 15),
    ),
    "normal": (
        (1, 55),
        (2, 40),
        (3, 5),
    ),
    "hardcore": (
        (2, 30),
        (3, 45),
        (4, 25),
    ),
    "churn_risk": (
        (1, 90),
        (2, 10),
    ),
}

SESSION_DURATION_RANGES: Dict[str, Tuple[int, int]] = {
    "light": (6, 15),
    "normal": (15, 35),
    "hardcore": (40, 90),
    "churn_risk": (4, 15),
}

# 각 사용자 유형에서 가장 자주 생성될 세션 지속시간(분)
SESSION_DURATION_MODES: Dict[str, int] = {
    "light": 9,
    "normal": 22,
    "hardcore": 55,
    "churn_risk": 7,
}

SESSION_TIME_WINDOWS: Dict[
    str,
    Tuple[Tuple[int, int, int], ...],
] = {
    "light": (
        (12, 14, 20),
        (18, 22, 60),
        (22, 24, 20),
    ),
    "normal": (
        (7, 10, 15),
        (12, 14, 20),
        (18, 22, 45),
        (22, 1, 20),
    ),
    "hardcore": (
        (0, 3, 15),
        (7, 10, 15),
        (12, 18, 25),
        (18, 23, 35),
        (23, 1, 10),
    ),
    "churn_risk": ((0, 24, 100),),
}

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")

# 사용자 프로필에 저장할 패배 민감도의 생성 기준값이다.
FAILURE_SENSITIVITY_BASE: Dict[str, float] = {
    "light": 0.55,
    "normal": 0.35,
    "hardcore": 0.15,
    "churn_risk": 0.85,
}


# 사용자 프로필에 저장할 강제 종료 민감도의 생성 기준값이다.
CRASH_SENSITIVITY_BASE: Dict[str, float] = {
    "light": 0.45,
    "normal": 0.30,
    "hardcore": 0.20,
    "churn_risk": 0.80,
}


# 가입 기간이 같더라도 플레이 성향에 따라 초기 성장 상태를 조정한다.
PLAYER_PROGRESS_MODIFIERS: Dict[str, float] = {
    "light": -0.12,
    "normal": 0.00,
    "hardcore": 0.15,
    "churn_risk": -0.20,
}


PAYER_PROGRESS_MODIFIERS: Dict[str, float] = {
    "non_payer": 0.00,
    "low": 0.04,
    "middle": 0.08,
    "high": 0.14,
}


# 플레이 유형별 결제 성향을 정확한 인원수로 배정한다.
PAYER_ALLOCATION: Dict[str, Dict[str, int]] = {
    "light": {
        "low": 2,
        "middle": 0,
        "high": 0,
    },
    "normal": {
        "low": 3,
        "middle": 2,
        "high": 0,
    },
    "hardcore": {
        "low": 1,
        "middle": 1,
        "high": 1,
    },
    "churn_risk": {
        "low": 0,
        "middle": 0,
        "high": 0,
    },
}

# 내부 payer_profile별 7일 결제 횟수 범위(양 끝값 포함).
# 성공 결제 합계로 계산하는 calculated_payment_grade와는 별개의 생성 설정이다.
PAYMENT_COUNT_RANGES_7_DAYS: Dict[str, tuple[int, int]] = {
    "non_payer": (0, 0),
    "low": (1, 2),
    "middle": (2, 4),
    "high": (5, 7),
}

# 사용 가능한 상품 유형으로 필터링한 뒤 상대 가중치로 선택한다.
# 후보 순서는 RNG 재현성을 위해 이 mapping의 설정 순서를 유지한다.
PAYMENT_PRODUCT_TYPE_WEIGHTS: Dict[str, Dict[str, float]] = {
    "low": {
        "monthly_pass": 0.45,
        "starter_pack": 0.40,
        "diamond": 0.10,
        "gacha_pack": 0.05,
    },
    "middle": {
        "monthly_pass": 0.15,
        "starter_pack": 0.15,
        "diamond": 0.35,
        "gacha_pack": 0.35,
    },
    "high": {
        "monthly_pass": 0.05,
        "starter_pack": 0.05,
        "diamond": 0.40,
        "gacha_pack": 0.50,
    },
}

RARITY_GACHA_WEIGHTS: Dict[int, int] = {
    3: 65,
    4: 27,
    5: 5,
}

SPECIAL_CHARACTER_GACHA_WEIGHTS: Dict[str, int] = {
    "ADENA": 3,
}

MAX_STAMINA = 240

GROWTH_ACTION_WEIGHTS = {
    "character_level": 45,
    "equipment_upgrade": 30,
    "skill_upgrade": 15,
    "rarity_upgrade": 10,
}

GROWTH_RESOURCE_COSTS = {
    "character_level": {
        "gold": 1000,
        "growth_material": 30,
    },
    "equipment_upgrade": {
        "gold": 1500,
        "growth_material": 40,
    },
    "skill_upgrade": {
        "gold": 1200,
        "growth_material": 50,
    },
    "rarity_upgrade": {
        "gold": 5000,
        "growth_material": 180,
    },
}

INITIAL_GROWTH_RESERVE_COUNT_RANGE = (2, 5)
INITIAL_REPEAT_REWARD_BUFFER_RANGE = (1, 3)

INITIAL_STAMINA_BALANCE_RANGES = {
    "light": (160, 240),
    "normal": (120, 220),
    "hardcore": (60, 180),
    "churn_risk": (140, 240),
}

GACHA_GROUP_WEIGHTS = {
    "rarity_3": 65,
    "rarity_4": 27,
    "rarity_5": 5,
    "pickup_5": 3,
}

BREAKTHROUGH_POWER_INCREASE_RANGE = (200, 350)

NEW_GACHA_CHARACTER_POWER_MULTIPLIERS = {
    3: (0.85, 0.95),
    4: (0.95, 1.05),
    5: (1.05, 1.20),
}

GACHA_TICKET_USE_PROBABILITIES = {
    "light": 0.65,
    "normal": 0.88,
    "hardcore": 0.98,
    "churn_risk": 0.55,
}

GACHA_TICKET_USE_COUNT_RANGES = {
    "light": (1, 1),
    "normal": (1, 2),
    "hardcore": (2, 4),
    "churn_risk": (1, 1),
}

# 5-4C-7-11: separately approved synthetic diamond-spend policy.
DIAMOND_GACHA_COST = 100
DIAMOND_GACHA_PROBABILITIES = {
    "light": 0.15,
    "normal": 0.30,
    "hardcore": 0.45,
    "churn_risk": 0.10,
}

# 5-4C-7-12: independent free summons, never reuse ticket-use probabilities.
FREE_GACHA_PROBABILITIES = {
    "light": 0.20,
    "normal": 0.35,
    "hardcore": 0.50,
    "churn_risk": 0.10,
}

DAILY_MISSION_COMPLETION_PROBABILITIES = {
    "light": 0.60,
    "normal": 0.88,
    "hardcore": 0.97,
    "churn_risk": 0.40,
}

ADENA_PARTY_SELECTION_PROBABILITIES = {
    "light": 0.70,
    "normal": 0.85,
    "hardcore": 0.95,
    "churn_risk": 0.65,
}

# schema에 저장할 수 있는 이벤트 종류이며 정규 성장 선택 후보와 구분한다.
GROWTH_TYPES: tuple[str, ...] = (
    "character_level",
    "equipment_upgrade",
    "skill_upgrade",
    "rarity_upgrade",
    "breakthrough",
)

# 분석 기간 owner가 Gacha participant에 전달하는 기본 banner.
DEFAULT_GACHA_BANNER_CODE = "standard"

# user_behavior_rules.md 12절의 독립 성장 행동 설정. 기존 비용 설정을 공유한다.
DAILY_GROWTH_ACTION_PROBABILITIES: dict[str, float] = {
    "light": 0.35,
    "normal": 0.65,
    "hardcore": 0.88,
    "churn_risk": 0.28,
}

GROWTH_ACTION_LOSS_BONUS_PROBABILITIES: dict[str, float] = {
    "light": 0.10,
    "normal": 0.20,
    "hardcore": 0.25,
    "churn_risk": 0.05,
}

# Daily Growth와 Stage growth retry가 공유하는 정규 성장 후보·확률.
# breakthrough는 위 GROWTH_TYPES/schema 허용 목록과 Gacha duplicate 경로에만 유지한다.
GROWTH_ACTION_TYPE_PROBABILITIES: dict[str, float] = {
    "character_level": 0.45,
    "equipment_upgrade": 0.30,
    "skill_upgrade": 0.15,
    "rarity_upgrade": 0.10,
}

# Daily Growth와 Stage growth retry가 공유하는 inclusive power 증가 범위.
GROWTH_ACTION_POWER_INCREASE_RANGES: dict[str, tuple[int, int]] = {
    "character_level": (20, 50),
    "equipment_upgrade": (40, 100),
    "skill_upgrade": (30, 70),
    "rarity_upgrade": (150, 250),
}

POST_CRASH_BEHAVIORS = (
    "reconnect_within_10_minutes",
    "stop_playing_same_day",
    "skip_next_day",
)

# 결제 성향별 다이아 상품 선택 가중치
PAYMENT_DIAMOND_PRODUCT_WEIGHTS: Dict[str, Dict[str, float]] = {
    "low": {
        "DIAMOND_SMALL": 1.0,
        "DIAMOND_MEDIUM": 0.0,
    },
    "middle": {
        "DIAMOND_SMALL": 0.7,
        "DIAMOND_MEDIUM": 0.3,
    },
    "high": {
        "DIAMOND_SMALL": 0.2,
        "DIAMOND_MEDIUM": 0.8,
    },
}

PAYMENT_PRODUCT_AVAILABLE_FROM: dict[str, datetime] = {
    "ADENA_GACHA_PACK": datetime(
        2026,
        9,
        26,
        10,
        0,
        tzinfo=GAME_TIMEZONE,
    ),
}

# 확정된 A안. player_type과 독립인 payer_profile 확률이며 잔여 7일 목표가 상한이다.
PAYMENT_SESSION_PROBABILITIES: dict[str, float] = {
    "non_payer": 0.0,
    "low": 0.1452,
    "middle": 0.2904,
    "high": 0.5807,
}

# 결제 판정 성공 후의 조건부 횟수 가중치. 목표 미달분을 강제로 보충하지 않는다.
PAYMENT_SESSION_COUNT_WEIGHTS: dict[int, float] = {
    1: 0.8,
    2: 0.2,
}

REFUND_ADDITIONAL_PROBABILITIES: dict[str, float] = {
    "low": 0.01,
    "middle": 0.03,
    "high": 0.05,
}

REFUND_REASON_MAP: dict[str, str] = {
    "payment_error": "payment_error",
    "balance_complaint": "balance_complaint",
    "additional": "purchase_regret",
}

REFUND_FULL_REQUEST_PROBABILITIES: dict[str, float] = {
    "payment_error": 1.0,
    "balance_complaint": 0.7,
    "additional": 0.7,
}

REFUND_PARTIAL_REQUEST_PERCENTS: tuple[int, ...] = (25, 50, 75)

# 환불 심사 대기 확률 (15%)
REFUND_REVIEW_PENDING_PROBABILITY: float = 0.15

# 심사가 진행된 환불의 사유별 승인 확률
REFUND_APPROVAL_PROBABILITIES: dict[str, float] = {
    "payment_error": 0.9,
    "balance_complaint": 0.2,
    "additional": 0.5,
}

# 승인된 환불의 완료 처리 확률 (90%)
REFUND_COMPLETION_PROBABILITY: float = 0.9

# 환불 요청부터 완료까지 걸리는 시간 (1~72시간)
REFUND_COMPLETION_DELAY_HOURS_RANGE: tuple[int, int] = (1, 72)

REQUIRED_REFUND_PAYMENT_RULES = {
    "payment_error": {
        "product_type": "diamond",
        "product_code": None,
    },
    "balance_complaint": {
        "product_type": "gacha_pack",
        "product_code": "ADENA_GACHA_PACK",
    },
}
