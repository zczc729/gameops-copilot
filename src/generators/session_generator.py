import random
from datetime import date, datetime, timedelta
from typing import Optional

from src.generation_config import (
    DAILY_SESSION_COUNT_DISTRIBUTIONS,
    GAME_TIMEZONE,
    SESSION_DURATION_MODES,
    SESSION_DURATION_RANGES,
    SESSION_TIME_WINDOWS,
)
from src.models.session_models import GameVersion, SessionUserProfile

MAX_SESSION_GENERATION_ATTEMPTS = 100


def should_login(
    login_probability: float,
    rng: random.Random,
) -> bool:
    """사용자의 일일 로그인 확률로 해당 날짜의 접속 여부를 결정한다.

    Args:
        login_probability: 0 이상 1 이하의 로그인 확률.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        난수가 로그인 확률보다 작으면 ``True``, 그렇지 않으면 ``False``.

    Raises:
        ValueError: 로그인 확률이 0 이상 1 이하가 아닌 경우.
    """
    if login_probability < 0 or login_probability > 1:
        raise ValueError("login_probability must be between 0 and 1")

    random_value = rng.random()

    return random_value < login_probability


def determine_session_count(
    player_type: str,
    rng: random.Random,
) -> int:
    """플레이 성향별 가중 분포에서 하루 세션 수를 선택한다.

    Args:
        player_type: 세션 수 분포를 조회할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        선택된 하루 세션 수.

    Raises:
        ValueError: 플레이 성향에 대응하는 세션 수 분포가 없는 경우.
    """

    if player_type not in DAILY_SESSION_COUNT_DISTRIBUTIONS:
        raise ValueError("player_type must exist in DAILY_SESSION_COUNT_DISTRIBUTIONS")

    session_distribution = DAILY_SESSION_COUNT_DISTRIBUTIONS[player_type]
    session_counts, weights = zip(*session_distribution)

    selected_session_count = rng.choices(
        population=session_counts,
        weights=weights,
        k=1,
    )[0]

    return selected_session_count


def determine_session_duration(
    player_type: str,
    rng: random.Random,
) -> int:
    """플레이 성향별 삼각분포로 세션 지속시간을 정한다.

    Args:
        player_type: 지속시간 범위와 최빈값을 조회할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        삼각분포에서 뽑아 반올림한 세션 지속시간(분).

    Raises:
        ValueError: 플레이 성향의 지속시간 범위 또는 최빈값 설정이 없는 경우.
    """

    if player_type not in SESSION_DURATION_RANGES:
        raise ValueError("player_type not in SESSION_DURATION_RANGES")

    if player_type not in SESSION_DURATION_MODES:
        raise ValueError("player_type not in SESSION_DURATION_MODES")

    min_duration_minutes, max_duration_minutes = SESSION_DURATION_RANGES[player_type]
    mode_duration_minutes = SESSION_DURATION_MODES[player_type]

    session_duration_minutes = round(
        rng.triangular(
            min_duration_minutes,
            max_duration_minutes,
            mode_duration_minutes,
        )
    )

    return session_duration_minutes


def select_session_time_window(
    player_type: str,
    rng: random.Random,
) -> tuple[int, int]:
    """플레이 성향에 설정된 가중치로 세션 시작 시간대를 선택한다.

    Args:
        player_type: 시간대 분포를 조회할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.

    Returns:
        ``(시작 시, 종료 시)`` 순서의 tuple. 종료 시가 시작 시보다 작으면
        자정을 넘어 다음 날 끝나는 시간대를 뜻한다.

    Raises:
        ValueError: 플레이 성향에 대응하는 시간대 분포가 없는 경우.
    """

    if player_type not in SESSION_TIME_WINDOWS:
        raise ValueError("player_type not in SESSION_TIME_WINDOWS")

    time_windows = SESSION_TIME_WINDOWS[player_type]

    time_list = []
    weight_list = []

    for time_window in time_windows:
        time_tup = (time_window[0], time_window[1])
        time_list.append(time_tup)

        weight_list.append(time_window[2])

    selected_window = rng.choices(population=time_list, weights=weight_list, k=1)

    return selected_window[0]


def generate_session_start_time(
    session_date: date,
    start_hour: int,
    end_hour: int,
    rng: random.Random,
    calendar_day_only: bool = False,
) -> datetime:
    """선택한 시간대 안에서 KST 기준 세션 시작 시각을 생성한다.

    Args:
        session_date: 시간대의 시작 날짜.
        start_hour: 시간대의 시작 시. 해당 시각을 범위에 포함한다.
        end_hour: 시간대의 종료 시. 해당 시각은 범위에서 제외하며 24는
            다음 날 00:00을, 시작 시보다 작은 값은 다음 날 시각을 뜻한다.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.
        calendar_day_only: 기본값 False. True이면 자정 통과 시간대의 새벽
            시작도 session_date의 같은 달력 날짜에 배치한다. 종료 시각은
            다음 날짜로 넘어갈 수 있다.

    Returns:
        선택된 범위 안의 ``Asia/Seoul`` timezone-aware 시작 시각.

    Raises:
        ValueError: 시작 시와 종료 시가 같거나 유효한 시간 범위를 만들 수
            없는 경우.
    """

    window_start = datetime(
        session_date.year,
        session_date.month,
        session_date.day,
        start_hour,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    if end_hour == 24:
        total_minutes = (24 - start_hour) * 60

    elif start_hour < end_hour:
        total_minutes = (end_hour - start_hour) * 60

    elif start_hour > end_hour:
        total_minutes = (24 - start_hour) * 60 + end_hour * 60

    else:
        raise ValueError("start_hour and end_hour must be different")

    minute_offset = rng.randrange(total_minutes)

    session_start = window_start + timedelta(minutes=minute_offset)

    # 분석용 일일 추첨은 새벽 구간도 같은 달력 날짜에 귀속한다.
    if calendar_day_only and session_start.date() != session_date:
        session_start -= timedelta(days=1)

    return session_start


def calculate_session_end_time(
    session_start: datetime,
    duration_minutes: int,
) -> datetime:
    """세션 시작 시각에 지속시간을 더해 종료 시각을 계산한다.

    Args:
        session_start: 세션 시작 시각.
        duration_minutes: 1 이상인 세션 지속시간(분).

    Returns:
        시작 시각에 지속시간을 더한 종료 시각.

    Raises:
        ValueError: 지속시간이 0 이하인 경우.
    """

    if duration_minutes <= 0:
        raise ValueError("duration_minutes must be greater than 0")

    return session_start + timedelta(minutes=duration_minutes)


def generate_session_timing(
    session_date: date,
    player_type: str,
    rng: random.Random,
    calendar_day_only: bool = False,
) -> tuple[datetime, datetime, int]:
    """플레이 성향과 날짜를 기준으로 세션 한 건의 시간을 생성한다.

    RNG는 시간대 선택·시작 분·성향별 지속시간 순서로 소비한다. DB는 사용하지 않는다.

    Args:
        session_date: 세션 시간대를 선택할 기준 날짜.
        player_type: 시간대와 지속시간 설정에 사용할 플레이 성향.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.
        calendar_day_only: 기본값 False. True이면 자정 통과 시간대의 새벽
            시작도 session_date의 같은 달력 날짜에 배치한다. 종료 시각은
            다음 날짜로 넘어갈 수 있다.

    Returns:
        ``(세션 시작 시각, 세션 종료 시각, 지속시간(분))`` 순서의 tuple.

    Raises:
        ValueError: 플레이 성향 설정이나 생성된 시간 입력이 유효하지 않은
            경우.
    """

    start_hour, end_hour = select_session_time_window(
        player_type,
        rng,
    )

    session_start = generate_session_start_time(
        session_date,
        start_hour,
        end_hour,
        rng,
        **({"calendar_day_only": True} if calendar_day_only else {}),
    )

    duration_minutes = determine_session_duration(
        player_type,
        rng,
    )

    session_end = calculate_session_end_time(
        session_start,
        duration_minutes,
    )

    return (
        session_start,
        session_end,
        duration_minutes,
    )


def generate_daily_session_timings(
    session_date: date,
    player_type: str,
    login_probability: float,
    rng: random.Random,
    existing_sessions: list[tuple[datetime, datetime, int]],
    calendar_day_only: bool = False,
    login_decision: Optional[bool] = None,
) -> list[tuple[datetime, datetime, int]]:
    """로그인 여부를 판정하고 겹치지 않는 하루치 세션 시간을 생성한다.

    RNG는 로그인·Session 수·각 시간 후보 순서로 소비하며 중복 후보는 재추첨한다.
    DB에 저장하지 않고 입력 점유 범위를 보존한다.

    Args:
        session_date: 세션 시간대를 선택할 기준 날짜.
        player_type: 로그인한 날의 세션 수·시간 설정에 사용할 플레이 성향.
        login_probability: 0 이상 1 이하의 해당 날짜 로그인 확률.
        rng: 같은 상태와 호출 순서에서 결과를 재현할 수 있는 난수 생성기.
        existing_sessions: 다른 날짜 등에 이미 생성된 세션 시간 tuple 목록.
            함수는 이 목록을 변경하지 않는다.
        calendar_day_only: 기본값 False. True이면 자정 통과 시간대의 새벽
            시작도 session_date의 같은 달력 날짜에 배치한다. 종료 시각은
            다음 날짜로 넘어갈 수 있다.
        login_decision: D1 owner가 이미 판정한 bool. 지정하면 로그인 RNG를
            재소비하지 않고 기존 접속 후 Session 생성 경로만 사용한다.

    Returns:
        시작 시각으로 정렬된 ``(시작 시각, 종료 시각, 지속시간(분))``
        목록. 로그인하지 않은 날에는 빈 목록.

    Raises:
        ValueError: 로그인 확률이나 플레이 성향 설정이 유효하지 않은 경우.
        RuntimeError: 세션 한 건을 겹치지 않게 배치하는 데 연속 100회 실패한
            경우.
    """

    if login_decision is not None and not isinstance(login_decision, bool):
        raise ValueError('login_decision must be a bool')
    if login_decision is not None and not 0 <= login_probability <= 1:
        raise ValueError('login_probability must be between 0 and 1')
    is_login = login_decision if login_decision is not None else should_login(
        login_probability,
        rng,
    )

    if not is_login:
        return []

    session_count = determine_session_count(
        player_type,
        rng,
    )

    session_list = []

    for _ in range(session_count):
        for _ in range(MAX_SESSION_GENERATION_ATTEMPTS):
            candidate_session = generate_session_timing(
                session_date,
                player_type,
                rng,
                **({"calendar_day_only": True} if calendar_day_only else {}),
            )

            overlaps_previous_days = does_session_timing_overlap_any(
                candidate_session,
                existing_sessions,
            )

            overlaps_current_day = does_session_timing_overlap_any(
                candidate_session,
                session_list,
            )

            if not overlaps_previous_days and not overlaps_current_day:
                session_list.append(candidate_session)
                break

        else:
            raise RuntimeError("겹치지 않는 세션 시간을 생성하지 못했습니다.")

    session_list.sort(key=lambda session: session[0])

    return session_list


def select_game_version_id(
    platform: str,
    session_start: datetime,
    game_versions: list[GameVersion],
) -> int:
    """플랫폼과 세션 시작 시각에 적용 중인 게임 버전 ID를 찾는다.

    배포 시각은 적용 구간에 포함하고 사용 종료 시각은 포함하지 않는다.

    Args:
        platform: 세션이 실행된 플랫폼.
        session_start: 적용 버전을 판정할 세션 시작 시각.
        game_versions: 플랫폼과 배포·종료 시각이 담긴 게임 버전 목록.

    Returns:
        조건에 정확히 하나만 일치한 게임 버전 ID.

    Raises:
        ValueError: 일치하는 버전이 없거나 둘 이상인 경우.
        TypeError: 세션과 버전 시각을 서로 비교할 수 없는 경우.
    """

    game_version_list: list[GameVersion] = []

    for version in game_versions:
        is_same_platform = version.platform == platform
        is_released = version.released_at <= session_start
        is_not_retired = (
            version.retired_at is None or session_start < version.retired_at
        )

        if is_same_platform and is_released and is_not_retired:
            game_version_list.append(version)

    if len(game_version_list) != 1:
        raise ValueError(
            f"세션 시각에 적용 가능한 게임 버전이 정확히 하나가 아닙니다: "
            f"platform={platform}, session_start={session_start}, "
            f"matched_count={len(game_version_list)}"
        )

    return game_version_list[0].game_version_id


def determine_session_end_reason(is_crash: bool) -> str:
    """강제 종료 여부를 데이터베이스용 세션 종료 사유로 변환한다.

    Args:
        is_crash: ``True``이면 강제 종료, ``False``이면 정상 종료.

    Returns:
        강제 종료이면 ``"crash"``, 그렇지 않으면 ``"logout"``.
    """

    if is_crash:
        return "crash"
    else:
        return "logout"


def build_session_record(
    user_id: int,
    game_version_id: int,
    platform: str,
    session_timing: tuple[datetime, datetime, int],
    is_crash: bool = False,
) -> dict[str, object]:
    """세션 시간 정보를 ``ops.sessions`` 삽입용 딕셔너리로 변환한다.

    Args:
        user_id: 세션 소유 사용자 ID.
        game_version_id: 세션 시작 시점에 적용된 게임 버전 ID.
        platform: 세션 플랫폼.
        session_timing: ``(시작 시각, 종료 시각, 지속시간(분))`` tuple.
            지속시간은 저장 딕셔너리에 포함하지 않는다.
        is_crash: 강제 종료 여부. ``True``이면 종료 사유가 ``crash``다.

    Returns:
        ``user_id``, ``game_version_id``, ``platform``, ``started_at``,
        ``ended_at``, ``end_reason`` 키를 가진 새 딕셔너리.
    """

    session_start, session_end, _duration_minutes = session_timing

    session_end_reason = determine_session_end_reason(is_crash)

    # session_id는 PostgreSQL이 생성하므로 삽입 레코드에서 제외한다.
    insert_dict = dict(
        user_id=user_id,
        game_version_id=game_version_id,
        platform=platform,
        started_at=session_start,
        ended_at=session_end,
        end_reason=session_end_reason,
    )

    return insert_dict


def generate_session_records_for_user(
    user_profile: SessionUserProfile,
    start_date: date,
    end_date: date,
    game_versions: list[GameVersion],
    rng: Optional[random.Random] = None,
    login_probability_override: Optional[float] = None,
    existing_session_timings: Optional[list[tuple[datetime, datetime, int]]] = None,
    calendar_day_only: bool = False,
    login_decision_override: Optional[bool] = None,
) -> list[dict[str, object]]:
    """사용자 한 명의 세션 레코드를 시작일과 종료일을 포함해 생성한다.

    외부 RNG가 있으면 같은 객체를 날짜별 생성에 계속 사용해 그 상태를
    소비한다. RNG를 생략하거나 ``None``을 전달할 때만 사용자 프로필의
    seed로 새 RNG를 만든다. 재현성은 입력·설정뿐 아니라 RNG의 초기 상태와
    호출 순서에도 의존한다. 입력 프로필과 버전 목록은 변경하지 않는다.

    Args:
        user_profile: 사용자 ID, 플랫폼, 플레이 성향, 로그인 확률과 재현용
            난수 seed가 담긴 프로필.
        start_date: 생성에 포함할 첫 날짜.
        end_date: 생성에 포함할 마지막 날짜.
        game_versions: 세션 시점별 버전 선택에 사용할 게임 버전 목록.
        rng: 날짜별 로그인·세션 수·시간 생성에 공유할 외부 난수 생성기.
            ``None``이면 ``user_profile.random_seed``로 생성한다.
        login_probability_override: 기본값 None이면 프로필 확률을 사용한다.
            0도 유효한 보정값이며 전달된 기간의 모든 날짜에 적용한다.
        existing_session_timings: 기본값 None이면 기존 점유 범위가 없다.
            전달하면 복사해 생성 후보의 중복을 방지한다. 입력 목록은 변경하지 않는다.
        calendar_day_only: 기본값 False. True이면 자정 통과 시간대의 새벽
            시작도 현재 생성 날짜의 같은 달력 날짜에 배치한다. 종료 시각은
            다음 날짜로 넘어갈 수 있다.
        login_decision_override: 한 날짜의 확정된 D1 판정. None이면 기존
            로그인 추첨을 유지한다. 여러 날짜에 같은 판정을 복제할 수 없다.

    Returns:
        ``ops.sessions``에 삽입할 사용자별 세션 딕셔너리 목록. 모든 날짜에
        로그인하지 않으면 빈 목록.

    Raises:
        ValueError: 시작일이 종료일보다 늦거나 세션·버전 입력이 유효하지
            않은 경우.
        RuntimeError: 제한 횟수 안에 겹치지 않는 세션을 만들지 못한 경우.
        TypeError: 세션과 버전 시각을 서로 비교할 수 없는 경우.
    """

    if end_date < start_date:
        raise ValueError(
            f"start_date는 end_date보다 늦을 수 없습니다: "
            f"start_date={start_date}, end_date={end_date}"
        )

    if login_decision_override is not None and (not isinstance(login_decision_override,bool) or start_date!=end_date):
        raise ValueError('a known login decision requires exactly one calendar day')

    if rng is None:
        rng = random.Random(user_profile.random_seed)

    session_records = []

    generated_session_timings: list[tuple[datetime, datetime, int]] = (
        existing_session_timings.copy() if existing_session_timings is not None else []
    )

    current_date = start_date

    login_probability = (
        login_probability_override
        if login_probability_override is not None
        else user_profile.login_probability
    )

    while current_date <= end_date:

        session_timings = generate_daily_session_timings(
            session_date=current_date,
            player_type=user_profile.player_type,
            login_probability=login_probability,
            rng=rng,
            existing_sessions=generated_session_timings,
            **({"calendar_day_only": True} if calendar_day_only else {}),
            **({'login_decision':login_decision_override} if login_decision_override is not None else {}),
        )

        generated_session_timings.extend(session_timings)

        for session_timing in session_timings:
            game_version_id = select_game_version_id(
                platform=user_profile.platform,
                session_start=session_timing[0],
                game_versions=game_versions,
            )
            session_record = build_session_record(
                user_id=user_profile.user_id,
                game_version_id=game_version_id,
                platform=user_profile.platform,
                session_timing=session_timing,
            )
            session_records.append(session_record)

        current_date += timedelta(days=1)

    return session_records


def generate_session_records_for_users(
    user_profiles: list[SessionUserProfile],
    start_date: date,
    end_date: date,
    game_versions: list[GameVersion],
) -> list[dict[str, object]]:
    """여러 사용자의 세션 레코드를 입력 순서대로 생성해 합친다.

    사용자별 생성기에 외부 RNG를 전달하지 않으므로 각 사용자 프로필의
    seed로 새 RNG를 만든다.

    Args:
        user_profiles: 세션을 생성할 사용자 프로필 목록.
        start_date: 생성에 포함할 첫 날짜.
        end_date: 생성에 포함할 마지막 날짜.
        game_versions: 세션 시점별 버전 선택에 사용할 게임 버전 목록.

    Returns:
        사용자별 결과를 하나로 펼친 새 세션 딕셔너리 목록. 사용자 목록이
        비어 있으면 날짜 범위를 검사하지 않고 빈 목록.

    Raises:
        ValueError: 사용자별 생성 과정에서 날짜나 설정이 유효하지 않은 경우.
        RuntimeError: 사용자별 생성 과정에서 세션 배치에 실패한 경우.
        TypeError: 세션과 버전 시각을 서로 비교할 수 없는 경우.
    """

    result = []

    for user_profile in user_profiles:
        result.extend(
            generate_session_records_for_user(
                user_profile, start_date, end_date, game_versions
            )
        )

    return result


def do_session_timings_overlap(
    first_session: tuple[datetime, datetime, int],
    second_session: tuple[datetime, datetime, int],
) -> bool:
    """두 세션 시간 구간이 실제 시간을 공유하는지 판정한다.

    Args:
        first_session: ``(시작 시각, 종료 시각, 지속시간(분))`` tuple.
        second_session: 비교할 동일 구조의 세션 tuple.

    Returns:
        두 구간이 일부라도 겹치면 ``True``. 한 세션의 종료 시각과 다른
        세션의 시작 시각이 같은 경계 접촉만 있으면 ``False``.
    """

    first_start_time, first_end_time, _ = first_session
    second_start_time, second_end_time, _ = second_session

    return first_start_time < second_end_time and second_start_time < first_end_time


def does_session_timing_overlap_any(
    candidate_session: tuple[datetime, datetime, int],
    existing_sessions: list[tuple[datetime, datetime, int]],
) -> bool:
    """후보 세션이 기존 세션 중 하나와 겹치는지 판정한다.

    Args:
        candidate_session: 검사할 ``(시작 시각, 종료 시각, 지속시간(분))``
            tuple.
        existing_sessions: 비교 대상 세션 tuple 목록. 함수는 이 목록을
            변경하지 않는다.

    Returns:
        하나라도 겹치면 ``True``, 목록이 비었거나 모두 분리되어 있으면
        ``False``.
    """

    for existing_session in existing_sessions:
        if do_session_timings_overlap(candidate_session, existing_session):
            return True

    return False


def build_initial_stage_session_time(
    attempted_at: datetime,
    ended_at: datetime,
) -> dict[str, object]:
    """과거 스테이지 도전 시각을 세션 시간 정보로 변환한다.

    Args:
        attempted_at: 과거 스테이지 도전 시작 시각.
        ended_at: 과거 스테이지 도전 종료 시각.

    Returns:
        ``started_at``, ``ended_at``, ``session_seconds``를 담은 새
        세션 시간 딕셔너리.

    Raises:
        ValueError: 종료 시각이 시작 시각보다 늦지 않은 경우.
    """

    if ended_at <= attempted_at:
        raise ValueError("ended_at must be later than attempted_at")

    session_seconds = int((ended_at - attempted_at).total_seconds())

    return {
        "started_at": attempted_at,
        "ended_at": ended_at,
        "session_seconds": session_seconds,
    }


def build_initial_stage_session_record(
    user_id: int,
    platform: str,
    game_version_id: int,
    attempted_at: datetime,
    ended_at: datetime,
) -> dict[str, object]:
    """과거 스테이지 도전을 DB 연결용 세션 레코드로 만든다.

    Args:
        user_id: 세션 소유 사용자의 양의 ID.
        platform: 세션이 실행된 플랫폼.
        game_version_id: 도전 시작 시점에 적용된 양의 게임 버전 ID.
        attempted_at: 과거 스테이지 도전 시작 시각.
        ended_at: 과거 스테이지 도전 종료 시각.

    Returns:
        사용자·플랫폼·게임 버전과 세션 시간 정보 및
        ``end_reason="completed"``를 담은 새 레코드 딕셔너리.

    Raises:
        ValueError: 사용자 ID나 게임 버전 ID가 양수가 아니거나,
            종료 시각이 시작 시각보다 늦지 않은 경우.
    """

    if user_id <= 0:
        raise ValueError("user_id must be positive")

    if game_version_id <= 0:
        raise ValueError("game_version_id must be positive")

    session_time = build_initial_stage_session_time(
        attempted_at=attempted_at,
        ended_at=ended_at,
    )

    return {
        "user_id": user_id,
        "platform": platform,
        "game_version_id": game_version_id,
        "started_at": session_time["started_at"],
        "ended_at": session_time["ended_at"],
        "session_seconds": session_time["session_seconds"],
        "end_reason": "completed",
    }


def generate_initial_stage_session_records(
    user_id: int,
    platform: str,
    stage_attempt_histories: list[dict[str, object]],
    game_versions: list[GameVersion],
) -> list[dict[str, object]]:
    """과거 스테이지 도전별로 분석 시작 전 세션을 생성한다.

    각 도전의 ``attempted_at``을 기준으로 적용 중인 게임 버전을 선택하고,
    도전 하나마다 ``end_reason="completed"``인 세션 하나를 만든다. 입력
    이력 순서는 그대로 유지한다.

    Args:
        user_id: 세션 소유 사용자 ID.
        platform: 세션이 실행된 플랫폼.
        stage_attempt_histories: ``attempted_at``과 ``ended_at``을 포함한
            과거 스테이지 도전 레코드 목록.
        game_versions: 도전 시작 시점별 버전 선택에 사용할 게임 버전
            목록.

    Returns:
        입력 이력의 각 도전에 1:1로 대응하며 같은 순서를 유지하는 세션
        레코드 목록. 이력이 없으면 빈 목록.

    Raises:
        ValueError: ID·시각 입력이 유효하지 않거나 도전 시점의 적용
            버전이 정확히 하나가 아닌 경우.
        TypeError: 도전과 버전 시각을 서로 비교할 수 없는 경우.
    """

    session_records: list[dict[str, object]] = []

    for history in stage_attempt_histories:
        game_version_id = select_game_version_id(
            platform=platform,
            session_start=history["attempted_at"],
            game_versions=game_versions,
        )

        session_records.append(
            build_initial_stage_session_record(
                user_id=user_id,
                platform=platform,
                game_version_id=game_version_id,
                attempted_at=history["attempted_at"],
                ended_at=history["ended_at"],
            )
        )

    return session_records
