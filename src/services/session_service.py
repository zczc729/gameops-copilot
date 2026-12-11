import random
from typing import Optional
from datetime import date, datetime

from sqlalchemy.engine import Connection

from src.database import engine
from src.models.character_models import CharacterConfig
from src.generators.session_generator import (
    generate_initial_stage_session_records,
    generate_session_records_for_users,
    generate_session_records_for_user,
)
from src.models.session_models import GameVersion, SessionUserProfile
from src.repositories.session_repository import (
    fetch_game_versions,
    fetch_users_with_profiles,
    insert_initial_stage_session_records,
    insert_session_records,
)
from src.generators.stage_attempt_generator import (
    generate_initial_stage_attempt_histories,
    generate_initial_stage_party_member_records,
)
from src.repositories.stage_attempt_repository import (
    insert_stage_attempt_records,
    insert_stage_party_member_records,
)
from src.models.stage_models import StageConfig
from src.repositories.user_character_repository import (
    insert_initial_user_character_records,
)
from src.generators.initial_user_generator import (
    build_initial_user_character_id_by_character_id,
    calculate_account_age_days,
    determine_initial_current_stage_cleared,
    generate_initial_user_character_data,
)


def generate_and_save_sessions(
    start_date: date,
    end_date: date,
) -> list[int]:
    """Generate sessions for a date range and save them in one transaction.

    When records were generated, this service owns the save transaction via
    ``engine.begin()`` and passes that connection to the repository. It does
    not open a transaction when generation produces no records. User/version
    lookups precede this transaction, and each user's profile seed supplies
    the RNG for generation.

    Args:
        start_date: First date included in session generation.
        end_date: Last date included in session generation.

    Returns:
        Saved ``session_id`` values. Returns ``[]`` when no sessions were
        generated.

    Raises:
        ValueError: The date range or session/version inputs violate a
            generation rule.
        RuntimeError: Non-overlapping sessions cannot be generated within the
            retry limit.
        SQLAlchemyError: User/version lookup or transactional session storage
            failed.
    """
    user_profiles = fetch_users_with_profiles()
    game_versions = fetch_game_versions()

    session_records = generate_session_records_for_users(
        user_profiles,
        start_date,
        end_date,
        game_versions,
    )

    if not session_records:
        return []

    with engine.begin() as connection:
        session_ids = insert_session_records(
            connection=connection,
            session_records=session_records,
        )

    return session_ids


def save_initial_stage_history(
    connection: Connection,
    session_records: list[dict[str, object]],
    stage_attempt_histories: list[dict[str, object]],
    user_character_records: list[dict[str, object]],
    owned_character_ids: list[int],
    acquired_at_by_id: dict[int, datetime],
    rng: random.Random,
) -> None:
    """과거 세션·캐릭터·도전·파티를 주입된 connection에 저장한다.

    transaction은 호출자가 소유한다. 모든 repository에 같은 connection을
    전달하고, INSERT가 반환한 ID를 입력 순서대로 다음 단계에 연결한다.

    Args:
        connection: 호출자가 transaction을 관리하는 DB 연결.
        session_records: 과거 도전과 입력 순서로 대응하는 세션 레코드.
        stage_attempt_histories: 세션과 입력 순서로 대응하는 도전 이력.
        user_character_records: 보유 캐릭터 INSERT용 레코드 목록.
        owned_character_ids: 보유 캐릭터 레코드와 같은 순서의 캐릭터 ID.
        acquired_at_by_id: 캐릭터 ID별 획득 시각.
        rng: 각 과거 도전의 파티 선택에 사용할 난수 생성기.

    Returns:
        반환값 없음. 성공한 INSERT는 호출자의 transaction에 남는다.

    Raises:
        ValueError: 세션과 도전 이력의 수가 다르거나 ID 매핑·파티 입력이
            유효하지 않은 경우.
        SQLAlchemyError: INSERT가 실패한 경우.
    """

    if len(session_records) != len(stage_attempt_histories):
        raise ValueError(
            "session_records and stage_attempt_histories must have the same length"
        )
    session_ids = insert_initial_stage_session_records(
        connection=connection,
        session_records=session_records,
    )

    user_character_ids = insert_initial_user_character_records(
        connection=connection,
        user_character_records=user_character_records,
    )

    user_character_id_by_character_id = build_initial_user_character_id_by_character_id(
        owned_character_ids=owned_character_ids,
        user_character_ids=user_character_ids,
    )

    stage_attempt_ids = insert_stage_attempt_records(
        connection=connection,
        stage_attempt_records=stage_attempt_histories,
        session_ids=session_ids,
    )

    party_member_records = generate_initial_stage_party_member_records(
        stage_attempt_ids=stage_attempt_ids,
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id=user_character_id_by_character_id,
        rng=rng,
    )

    insert_stage_party_member_records(
        connection=connection,
        party_member_records=party_member_records,
    )


def generate_initial_stage_attempt_histories_for_user(
    signup_at: datetime,
    analysis_start: datetime,
    current_stage_id: int,
    player_type: str,
    user_power: int,
    rng: random.Random,
    stage_configs_by_id: dict[int, StageConfig],
) -> list[dict[str, object]]:
    """계정 나이에서 현재 스테이지 상태를 정해 과거 도전 이력을 생성한다.

    Args:
        signup_at: 사용자 가입 일시.
        analysis_start: 과거 이력 생성의 종료 기준 일시.
        current_stage_id: 분석 시작 시점의 현재 스테이지 ID.
        player_type: 도전 패턴에 반영할 플레이 성향.
        user_power: 도전 이력의 전투력 기준값.
        rng: 하위 이력 생성기에 그대로 전달할 난수 생성기.
        stage_configs_by_id: 스테이지 ID별 마스터 데이터.

    Returns:
        하위 생성기가 반환한 과거 스테이지 도전 이력 목록.

    Raises:
        ValueError: 계정 나이 또는 도전 이력 생성 입력이 유효하지 않은 경우.
        KeyError: 현재 스테이지나 필요한 스테이지 설정이 없는 경우.
    """
    account_age_days = calculate_account_age_days(
        signup_at=signup_at,
        analysis_start=analysis_start,
    )

    is_current_stage_cleared = determine_initial_current_stage_cleared(
        account_age_days=account_age_days,
    )

    stage_attempt_histories = generate_initial_stage_attempt_histories(
        current_stage_id=current_stage_id,
        signup_at=signup_at,
        analysis_start=analysis_start,
        player_type=player_type,
        user_power=user_power,
        stage_configs_by_id=stage_configs_by_id,
        is_current_stage_cleared=is_current_stage_cleared,
        rng=rng,
    )

    return stage_attempt_histories


def generate_and_save_initial_stage_history(
    connection: Connection,
    user_id: int,
    platform: str,
    signup_at: datetime,
    analysis_start: datetime,
    current_stage_id: int,
    player_type: str,
    current_user_power: int,
    stage_configs_by_id: dict[int, StageConfig],
    characters_by_id: dict[int, CharacterConfig],
    game_versions: list[GameVersion],
    rng: random.Random,
) -> None:
    """한 사용자의 과거 도전 관련 데이터를 생성·저장한다.

    모든 DB 작업은 호출자가 주입한 connection을 사용하며 transaction을
    열거나 commit·rollback하지 않는다. 도전·캐릭터·파티 생성에는 같은
    외부 RNG를 순서대로 사용한다. 과거 세션 생성은 도전 시각과 버전을
    연결하는 과정으로 RNG를 소비하지 않는다.

    Args:
        connection: 호출자가 transaction을 관리하는 DB 연결.
        user_id: 이력과 캐릭터를 생성할 사용자 ID.
        platform: 과거 세션에 기록할 사용자 플랫폼.
        signup_at: 사용자 가입 일시.
        analysis_start: 초기 과거 이력의 종료 기준 일시.
        current_stage_id: 분석 시작 시점의 현재 스테이지 ID.
        player_type: 과거 도전 패턴에 반영할 플레이 성향.
        current_user_power: 도전과 캐릭터 전투력의 기준값.
        stage_configs_by_id: 스테이지 ID별 마스터 데이터.
        characters_by_id: 캐릭터 ID별 마스터 데이터.
        game_versions: 과거 세션 시각에 적용할 게임 버전 목록.
        rng: 도전·캐릭터·파티 생성 전 과정에 공유할 난수 생성기.

    Returns:
        반환값 없음. 생성된 데이터는 주입된 connection으로 저장된다.

    Raises:
        ValueError: 생성 또는 저장 입력이 유효하지 않은 경우.
        KeyError: 생성에 필요한 이력이나 마스터 데이터가 없는 경우.
        RuntimeError: 과거 세션 생성 제약을 충족하지 못한 경우.
        SQLAlchemyError: 데이터 저장이 실패한 경우.
    """
    stage_attempt_histories = generate_initial_stage_attempt_histories_for_user(
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_stage_id=current_stage_id,
        player_type=player_type,
        user_power=current_user_power,
        rng=rng,
        stage_configs_by_id=stage_configs_by_id,
    )

    session_records = generate_initial_stage_session_records(
        user_id=user_id,
        platform=platform,
        stage_attempt_histories=stage_attempt_histories,
        game_versions=game_versions,
    )

    (
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
    ) = generate_initial_user_character_data(
        user_id=user_id,
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_user_power=current_user_power,
        stage_attempt_histories=stage_attempt_histories,
        characters_by_id=characters_by_id,
        rng=rng,
    )

    save_initial_stage_history(
        connection=connection,
        session_records=session_records,
        stage_attempt_histories=stage_attempt_histories,
        user_character_records=user_character_records,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )


def generate_and_save_user_sessions(
    connection: Connection,
    user_profile: SessionUserProfile,
    start_date: date,
    end_date: date,
    game_versions: list[GameVersion],
    rng: random.Random,
    login_probability_override: Optional[float] = None,
    existing_session_timings: Optional[list[tuple[datetime, datetime, int]]] = None,
) -> list[tuple[int, dict[str, object]]]:
    """한 사용자의 세션을 외부 RNG로 생성해 호출자의 transaction에 저장한다.

    전달받은 RNG를 사용자별 생성기에 그대로 넘기고, 같은 connection으로
    저장한다. transaction을 열거나 commit·rollback하지 않는다.

    Args:
        connection: 호출자의 transaction에 참여할 SQLAlchemy 연결.
        user_profile: session 생성에 필요한 사용자 행동 프로필.
        start_date: 생성에 포함할 첫 날짜.
        end_date: 생성에 포함할 마지막 날짜.
        game_versions: session 시점별 버전 선택에 사용할 게임 버전 목록.
        rng: 사용자별 생성기에 그대로 전달할 외부 난수 생성기.
        login_probability_override: 기본값 None이면 프로필 확률을 사용한다.
        existing_session_timings: 기본값 None이면 기존 점유 범위가 없으며,
            전달하면 생성기의 중복 방지 입력으로 그대로 넘긴다.

    Returns:
        입력 레코드 순서에 대응하는 ``(session_id, session_record)`` 목록.
        생성 결과가 없으면 INSERT 없이 빈 목록을 반환한다.

    Raises:
        ValueError: 생성 입력이 유효하지 않거나 저장된 ID 수와 레코드 수가
            다른 경우. 저장 이후의 예외에 대한 rollback은 호출자가 담당한다.
    """

    session_records = generate_session_records_for_user(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_versions,
        rng=rng,
        login_probability_override=login_probability_override,
        existing_session_timings=existing_session_timings,
    )

    if not session_records:
        return []

    session_ids = insert_session_records(
        connection=connection,
        session_records=session_records,
    )

    if len(session_records) != len(session_ids):
        raise ValueError(
            "session record count does not match inserted session ID count"
        )

    result = []

    for session_id, session_record in zip(session_ids, session_records):
        result.append((session_id, session_record))

    return result
