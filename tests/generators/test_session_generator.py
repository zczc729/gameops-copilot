import random
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src.generators import session_generator
from src.generation_config import (
    DAILY_SESSION_COUNT_DISTRIBUTIONS,
    SESSION_DURATION_MODES,
    SESSION_DURATION_RANGES,
)
from src.generators.session_generator import (
    build_initial_stage_session_record,
    build_initial_stage_session_time,
    build_session_record,
    calculate_session_end_time,
    determine_session_count,
    determine_session_duration,
    determine_session_end_reason,
    do_session_timings_overlap,
    does_session_timing_overlap_any,
    generate_daily_session_timings,
    generate_initial_stage_session_records,
    generate_session_records_for_user,
    generate_session_records_for_users,
    generate_session_start_time,
    generate_session_timing,
    select_game_version_id,
    select_session_time_window,
    should_login,
)
from src.models.session_models import GameVersion, SessionUserProfile

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")

def test_should_login_returns_false_when_probability_is_zero():

    rng = random.Random(42)
    result = should_login(0.0, rng)
    assert result is False


def test_should_login_returns_true_when_probability_is_one():

    rng = random.Random(42)
    result = should_login(1.0, rng)
    assert result is True

def test_should_login_raises_error_when_probability_is_negative():

    rng = random.Random(42)

    with pytest.raises(ValueError):
        should_login(-2, rng)


def test_should_login_raises_error_when_probability_exceeds_one():

    rng = random.Random(42)

    with pytest.raises(ValueError):
        should_login(2, rng)

def test_should_login_is_reproducible_with_same_seed():

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    rng_list1 = []
    rng_list2 = []

    for _ in range(10):
        rng_list1.append(should_login(0.5, rng1))
        rng_list2.append(should_login(0.5, rng2))

    assert rng_list1 == rng_list2


def test_determine_session_count_returns_allowed_value_for_light():

    rng = random.Random(42)
    player_type = "light"

    allowed_session_counts = tuple(
        session_count
        for session_count, _ in DAILY_SESSION_COUNT_DISTRIBUTIONS[player_type]
    )

    result = determine_session_count(player_type, rng)

    assert result in allowed_session_counts


def test_determine_session_count_returns_allowed_value_for_hardcore():

    rng = random.Random(42)
    player_type = "hardcore"

    allowed_session_counts = tuple(
        session_count
        for session_count, _ in DAILY_SESSION_COUNT_DISTRIBUTIONS[player_type]
    )

    result = determine_session_count(player_type, rng)

    assert result in allowed_session_counts


def test_determine_session_count_raises_error_for_unknown_player_type():

    rng = random.Random(42)

    with pytest.raises(ValueError):
        determine_session_count("blue", rng)


def test_determine_session_count_is_reproducible_with_same_seed():

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    rng_list1 = []
    rng_list2 = []

    for _ in range (10):
        rng_list1.append(determine_session_count("light", rng1))
        rng_list2.append(determine_session_count("light", rng2))

    assert rng_list1 == rng_list2

def test_determine_session_duration_returns_value_within_normal_range():

    rng = random.Random(42)

    assert 15 <= determine_session_duration("normal", rng) <= 35



def test_determine_session_duration_returns_value_within_hardcore_range():

    rng = random.Random(42)

    assert 40 <= determine_session_duration("hardcore", rng) <= 90


def test_determine_session_duration_returns_value_within_churn_risk_range():

    rng = random.Random(42)

    assert 4 <= determine_session_duration("churn_risk", rng) <= 15


def test_determine_session_duration_is_reproducible_with_same_seed():

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    rng_list1 = []
    rng_list2 = []

    for _ in range(10):
        rng_list1.append(determine_session_duration("normal", rng1))
        rng_list2.append(determine_session_duration("normal", rng2))

    assert rng_list1 == rng_list2

def test_select_session_time_window_returns_window_for_light():

    rng = random.Random(42)

    expected_windows = (
        (12, 14),
        (18, 22),
        (22, 24),
    )

    assert select_session_time_window("light", rng) in expected_windows



def test_select_session_time_window_returns_full_day_for_churn_risk():

    rng = random.Random(42)

    result = select_session_time_window("churn_risk", rng)

    assert result == (0, 24)



def test_select_session_time_window_raises_error_for_unknown_player_type():

    rng = random.Random(42)

    with pytest.raises(ValueError):
        select_session_time_window("unknown", rng)


def test_select_session_time_window_is_reproducible_with_same_seed():

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    rng_list1 = []
    rng_list2 = []

    for _ in range(3):
        rng_list1.append(select_session_time_window("normal", rng1))
        rng_list2.append(select_session_time_window("normal", rng2))

    assert rng_list1 == rng_list2

def test_generate_session_start_time_returns_time_within_normal_window():

    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    result = generate_session_start_time(
        session_date,
        12,
        14,
        rng,
    )

    window_start = datetime(
        2026,
        9,
        25,
        12,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    window_end = datetime(
        2026,
        9,
        25,
        14,
        0,
        tzinfo=GAME_TIMEZONE,
    )



    assert window_start <= result < window_end


def test_generate_session_start_time_handles_window_crossing_midnight():

    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    result = generate_session_start_time(
        session_date,
        22,
        1,
        rng
    )

    window_start = datetime(
        2026,
        9,
        25,
        22,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    window_end = datetime(
        2026,
        9,
        26,
        1,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    assert window_start <= result < window_end



def test_generate_session_start_time_returns_time_within_full_day():

    session_date = datetime(2026,9,25)
    rng = random.Random(42)

    result = generate_session_start_time(
        session_date,
        0,
        24,
        rng,
    )

    window_start = datetime(
        2026,
        9,
        25,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    window_end = datetime(
        2026,
        9,
        26,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    assert window_start <= result < window_end

def test_generate_session_start_time_returns_timezone_aware_datetime():

    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    result = generate_session_start_time(
        session_date,
        12,
        18,
        rng
    )

    assert result.tzinfo == GAME_TIMEZONE
    assert result.utcoffset() is not None


def test_generate_session_start_time_raises_error_when_hours_are_equal():

    rng = random.Random(42)
    session_date = date(2026,9,25)

    with pytest.raises(ValueError):
        generate_session_start_time(session_date, 0, 0, rng)



def test_generate_session_start_time_is_reproducible_with_same_seed():

    session_date = datetime(2026,9,25)
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    rng_list1 = []
    rng_list2 = []

    for _ in range(10):
        rng_list1.append(generate_session_start_time(session_date, 12, 16, rng1))
        rng_list2.append(generate_session_start_time(session_date, 12, 16, rng2))

    assert rng_list1 == rng_list2

def test_calculate_session_end_time_adds_duration_minutes():

    session_start_time = datetime(2026, 9, 25, 12, 0,)
    duration_min = 30

    result = calculate_session_end_time(session_start_time, duration_min)
    expected_end_time = datetime(2026, 9, 25, 12, 30)


    assert result == expected_end_time


def test_calculate_session_end_time_handles_crossing_midnight():

    session_start_time = datetime(2026, 9, 25, 23, 0)
    duration_min = 150

    result = calculate_session_end_time(session_start_time, duration_min)

    expected_end_time = datetime(2026, 9, 26, 1, 30)

    assert result == expected_end_time




def test_calculate_session_end_time_raises_error_for_zero_duration():

    session_start_time = datetime(2026, 9, 25, 12, 0,)

    with pytest.raises(ValueError):
        calculate_session_end_time(session_start_time, 0)


def test_calculate_session_end_time_raises_error_for_negative_duration():

    session_start_time = datetime(2026, 9, 25, 12, 0,)

    with pytest.raises(ValueError):
        calculate_session_end_time(session_start_time, -30)

def test_generate_session_timing_returns_consistent_values():

    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    session_start, session_end, duration_minutes = generate_session_timing(
                    session_date,
                    player_type="normal",
                    rng=rng,
                )

    assert isinstance(session_start, datetime)
    assert isinstance(session_end, datetime)
    assert isinstance(duration_minutes, int)
    assert session_end == session_start + timedelta(minutes=duration_minutes)


def test_generate_session_timing_duration_matches_player_type_range():

    player_type = "hardcore"
    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    _, _, duration_minutes = generate_session_timing(session_date, player_type, rng)

    min_duration, max_duration = SESSION_DURATION_RANGES[player_type]

    assert min_duration <= duration_minutes <= max_duration


def test_generate_session_timing_is_reproducible_with_same_seed():

    player_type = "normal"
    session_date = date(2026, 9, 25)
    rng1 = random.Random(42)
    rng2 = random.Random(42)

    result1 = generate_session_timing(session_date, player_type, rng1)
    result2 = generate_session_timing(session_date, player_type, rng2)

    assert result1 == result2


def test_generate_session_timing_raises_error_for_unknown_player_type():

    player_type = "unknown"
    rng = random.Random(42)

    with pytest.raises(ValueError):
        generate_session_timing(
            session_date=date(2026, 9, 25),
            player_type=player_type,
            rng=rng
        )

def test_generate_daily_session_timings_returns_empty_list_when_not_logged_in():

    login_probability = 0.0
    session_date = date(2026, 9, 25)
    player_type = "normal"
    rng = random.Random(42)
    existing_sessions = []



    assert generate_daily_session_timings(session_date, player_type, login_probability, rng, existing_sessions) == []


def test_generate_daily_session_timings_returns_allowed_session_count_for_player_type():

    player_type = "normal"
    login_probability = 1.0

    session_date = date(2026, 9, 25)
    rng = random.Random(42)

    allowed_session_counts = tuple(
        session_count
        for session_count, _ in DAILY_SESSION_COUNT_DISTRIBUTIONS[player_type]
    )

    existing_sessions = []

    session_timings = generate_daily_session_timings(session_date, player_type, login_probability, rng, existing_sessions)

    assert len(session_timings) in allowed_session_counts


def test_generate_daily_session_timings_returns_sessions_sorted_by_start_time():

    session_date = date(2026, 9, 25)
    player_type = "hardcore"
    login_probability = 1.0
    rng = random.Random(42)
    existing_sessions = []

    result = generate_daily_session_timings(session_date, player_type, login_probability, rng, existing_sessions)

    assert all(a[0] <= b[0] for a, b in zip(result, result[1:]))


def test_generate_daily_session_timings_is_reproducible_with_same_seed():

    session_date = date(2026, 9, 25)
    player_type = "light"
    login_probability = 1.0

    rng1 = random.Random(42)
    rng2 = random.Random(42)

    existing_sessions = []

    result1 = generate_daily_session_timings(session_date, player_type, login_probability, rng1, existing_sessions)
    result2 = generate_daily_session_timings(session_date, player_type, login_probability, rng2, existing_sessions)

    assert result1 == result2

def test_generate_daily_session_timings_raises_error_for_unknown_player_type():
    # player_type 검증에 도달하도록 로그인 판정을 반드시 통과시킨다.
    login_probability = 1.0
    player_type = "unknown"

    session_date = date(2026, 9, 25)
    rng = random.Random(42)
    existing_sessions = []

    with pytest.raises(ValueError):
        generate_daily_session_timings(session_date, player_type, login_probability, rng, existing_sessions)

def test_determine_session_duration_raises_error_when_mode_is_missing(
    monkeypatch,
):

    player_type = "normal"
    rng = random.Random(42)

    monkeypatch.delitem(SESSION_DURATION_MODES, player_type)

    with pytest.raises(
        ValueError,
        match="player_type not in SESSION_DURATION_MODES",
    ):
        determine_session_duration(player_type, rng)

def test_select_game_version_id_returns_matching_version():

    game_versions: list[GameVersion] = [
        GameVersion(
            game_version_id=1,
            platform='ios',
            version_name='1.0.0',
            released_at=datetime(
                2026, 1, 1, 10, 0,
                tzinfo=GAME_TIMEZONE,
            ),
            retired_at=datetime(
                2026, 2, 1, 10, 0,
                tzinfo=GAME_TIMEZONE,
            ),
        ),
        GameVersion(
            game_version_id=2,
            platform='ios',
            version_name='1.1.0',
            released_at=datetime(
                2026, 2, 1, 10, 0,
                tzinfo=GAME_TIMEZONE,
            ),
            retired_at=None,
        ),
    ]

    session_start = datetime(
        2026, 1, 15, 18, 0,
        tzinfo=GAME_TIMEZONE
    )

    result = select_game_version_id(
        platform='ios',
        session_start=session_start,
        game_versions=game_versions
    )

    assert result == 1


def test_select_game_version_id_uses_new_version_at_retired_at():

    game_versions: list[GameVersion] = [
        GameVersion(
            game_version_id=1,
            platform='ios',
            version_name='1.0.0',
            released_at=datetime(
                2026, 1, 10, 18, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=datetime(
                2026, 1, 20, 18, 0,
                tzinfo=GAME_TIMEZONE
            ),
        ),
        GameVersion(
            game_version_id=2,
            platform='ios',
            version_name='1.1.0',
            released_at=datetime(
                2026, 1, 20, 18, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=None
        ),
    ]

    session_start = datetime(
        2026, 1, 20, 18, 0,
        tzinfo=GAME_TIMEZONE
    )

    result = select_game_version_id(
        platform='ios',
        session_start=session_start,
        game_versions=game_versions
    )

    assert result == 2


def test_select_game_version_id_raises_error_when_no_version_matches():

    game_versions: list[GameVersion] = [
        GameVersion(
            game_version_id=1,
            platform='android',
            version_name='1.0.0',
            released_at=datetime(
                2026, 1, 1, 10, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=None
        )
    ]

    session_start = datetime(
        2000, 1, 1, 10, 0,
        tzinfo=GAME_TIMEZONE
    )

    with pytest.raises(ValueError, match="matched_count=0"):
        select_game_version_id(
            platform='android',
            session_start=session_start,
            game_versions=game_versions
        )


def test_select_game_version_id_raises_error_when_versions_overlap():

    game_versions: list[GameVersion] = [
        GameVersion(
            game_version_id=1,
            platform='android',
            version_name='1.0.0',
            released_at=datetime(
                2026, 1, 10, 10, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=datetime(
                2026, 1, 20, 18, 0,
                tzinfo=GAME_TIMEZONE
            ),
        ),
        GameVersion(
            game_version_id=2,
            platform='android',
            version_name='1.0.1',
            released_at=datetime(
                2026, 1, 13, 10, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=datetime(
                2026, 1, 20, 20, 0,
                tzinfo=GAME_TIMEZONE
            ),
        ),
    ]

    session_start = datetime(
        2026, 1, 15, 10, 0,
        tzinfo=GAME_TIMEZONE
    )

    with pytest.raises(ValueError, match="matched_count=2"):
        select_game_version_id(
            platform='android',
            session_start=session_start,
            game_versions=game_versions
        )

def test_determine_session_end_reason_returns_crash():

    assert determine_session_end_reason(is_crash=True) == 'crash'


def test_determine_session_end_reason_returns_logout():

    assert determine_session_end_reason(is_crash=False) == 'logout'

def test_build_session_record_returns_normal_session_record():

    session_start = datetime(
        2026, 9, 26, 18, 30,
        tzinfo=GAME_TIMEZONE,
    )

    session_end = datetime(
        2026, 9, 26, 19, 10,
        tzinfo=GAME_TIMEZONE,
    )

    session_timing = (
        session_start,
        session_end,
        40,
    )

    result = build_session_record(
        user_id=1,
        game_version_id=1,
        platform="ios",
        session_timing=session_timing,
    )

    expected = {
        "user_id": 1,
        "game_version_id": 1,
        "platform": "ios",
        "started_at": session_start,
        "ended_at": session_end,
        "end_reason": "logout",
    }

    assert result == expected


def test_build_session_record_returns_crash_session_record():

    session_start = datetime(
        2026, 9, 27, 12, 0,
        tzinfo=GAME_TIMEZONE,
    )

    session_end = datetime(
        2026, 9, 27, 12, 30,
        tzinfo=GAME_TIMEZONE,
    )

    session_timing = (
        session_start,
        session_end,
        30,
    )

    result = build_session_record(
        user_id=1,
        game_version_id=1,
        platform="ios",
        session_timing=session_timing,
        is_crash=True,
    )

    assert result["end_reason"] == "crash"

def test_generate_session_records_for_user_raises_error_when_date_range_is_invalid():

    user_profile = SessionUserProfile(
        user_id=1,
        platform='ios',
        player_type='normal',
        login_probability=1.0,
        random_seed=42
    )

    start_date = date(
        2026, 9, 28
    )

    end_date = date(
        2026, 9, 25
    )

    with pytest.raises(ValueError):
        generate_session_records_for_user(
            user_profile=user_profile,
            start_date=start_date,
            end_date=end_date,
            game_versions=[]
        )


def test_generate_session_records_for_user_returns_empty_when_user_never_logs_in(
    monkeypatch,
):

    user_profile = SessionUserProfile(
        user_id=2,
        platform='android',
        player_type='hardcore',
        login_probability=1.0,
        random_seed=42
    )

    start_date = date(
        2026, 9, 21
    )

    end_date = date(
        2026, 9, 30
    )

    called_dates = []

    def fake_should_login(login_probability, rng):
        raise AssertionError(
            "generate_session_records_for_user()는 should_login()을 직접 호출하면 안 됩니다."
        )

    monkeypatch.setattr(
        session_generator,
        "should_login",
        fake_should_login,
    )

    def fake_generate_daily_session_timings(
        session_date,
        player_type,
        login_probability,
        rng,
        existing_sessions,
    ):
        called_dates.append(session_date)
        return []

    monkeypatch.setattr(
        session_generator,
        "generate_daily_session_timings",
        fake_generate_daily_session_timings,
    )

    result = generate_session_records_for_user(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=[]
    )

    assert result == []
    # 비로그인 날짜가 있어도 생성 기간 전체를 순회해야 한다.
    assert called_dates == [
        date(2026, 9, day)
        for day in range(21, 31)
    ]

def test_generate_session_records_for_user_builds_records_for_login_day(
    monkeypatch,
):

    user_profile = SessionUserProfile(
        user_id=3,
        platform="ios",
        player_type="light",
        login_probability=1.0,
        random_seed=42,
    )

    start_date = date(2026, 9, 26)
    end_date = start_date
    external_rng = random.Random(100)

    game_versions = [
        GameVersion(
            game_version_id=1,
            platform="ios",
            version_name="1.0.0",
            released_at=datetime(
                2026, 9, 1, 0, 0,
                tzinfo=GAME_TIMEZONE,
            ),
            retired_at=None,
        ),
    ]

    session_timings = [
        (
            datetime(
                2026, 9, 26, 12, 0,
                tzinfo=GAME_TIMEZONE,
            ),
            datetime(
                2026, 9, 26, 12, 10,
                tzinfo=GAME_TIMEZONE,
            ),
            10,
        ),
        (
            datetime(
                2026, 9, 26, 18, 0,
                tzinfo=GAME_TIMEZONE,
            ),
            datetime(
                2026, 9, 26, 18, 20,
                tzinfo=GAME_TIMEZONE,
            ),
            20,
        ),
    ]

    def fake_generate_daily_session_timings(
        session_date,
        player_type,
        login_probability,
        rng,
        existing_sessions
    ):
        assert rng is external_rng
        return session_timings

    monkeypatch.setattr(
        session_generator,
        "generate_daily_session_timings",
        fake_generate_daily_session_timings,
    )

    result = generate_session_records_for_user(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_versions,
        rng=external_rng,
    )

    expected = [
        {
            "user_id": 3,
            "game_version_id": 1,
            "platform": "ios",
            "started_at": session_timings[0][0],
            "ended_at": session_timings[0][1],
            "end_reason": "logout",
        },
        {
            "user_id": 3,
            "game_version_id": 1,
            "platform": "ios",
            "started_at": session_timings[1][0],
            "ended_at": session_timings[1][1],
            "end_reason": "logout",
        },
    ]

    assert result == expected



def test_generate_session_records_for_user_is_reproducible():

    user_profile = SessionUserProfile(
        user_id=1,
        platform='ios',
        player_type='normal',
        login_probability=1.0,
        random_seed=42
    )

    start_date = date(
        2026, 9, 23
    )

    end_date = date(
        2026, 9, 28
    )

    game_version = [
        GameVersion(
            game_version_id=1,
            platform='ios',
            version_name='1.0.0',
            released_at=datetime(
                2026, 9, 21, 0, 0,
                tzinfo=GAME_TIMEZONE
            ),
            retired_at=datetime(
                2026, 9, 30, 0, 0,
                tzinfo=GAME_TIMEZONE
            )
        )
    ]

    result1 = generate_session_records_for_user(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_version
    )

    result2 = generate_session_records_for_user(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_version
    )

    assert result1
    assert result1 == result2

def test_generate_session_records_for_users_returns_empty_list_when_users_are_empty():

    assert generate_session_records_for_users(
        user_profiles=[],
        start_date=...,
        end_date=...,
        game_versions=[],
    ) == []

def test_generate_session_records_for_users_calls_each_user_and_flattens_results(
    monkeypatch,
):

    test_user1 = SessionUserProfile(
        user_id=1,
        platform='ios',
        player_type='light',
        login_probability=1.0,
        random_seed=42
    )

    test_user2 = SessionUserProfile(
        user_id=2,
        platform='android',
        player_type='normal',
        login_probability=1.0,
        random_seed=42
    )

    user_id_list = []

    user_profiles = [
        test_user1,
        test_user2
    ]



    def fake_session_records(
        user_profile,
        start_date,
        end_date,
        game_versions
    ):

        user_id_list.append(user_profile.user_id)

        if user_profile.user_id == 1:
            return [
                {"session": 1},
            ]

        return [
            {"session": 2},
            {"session": 3},
        ]


    monkeypatch.setattr(
        session_generator,
        "generate_session_records_for_user",
        fake_session_records
    )

    result = generate_session_records_for_users(
            user_profiles=user_profiles,
            start_date=date(2026, 9, 25),
            end_date=date(2026, 9, 26),
            game_versions=[]
        )

    assert result == [
        {"session": 1},
        {"session": 2},
        {"session": 3},
    ]

    assert user_id_list == [1, 2]

def test_do_session_timings_overlap_returns_true_for_partial_overlap():
    first_session = (
        datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        60,
    )
    second_session = (
        datetime(2026, 9, 25, 12, 30, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 30, tzinfo=GAME_TIMEZONE),
        60,
    )

    assert do_session_timings_overlap(
        first_session,
        second_session,
    ) is True

def test_do_session_timings_overlap_returns_true_when_one_contains_another():
    first_session = (
        datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 14, 0, tzinfo=GAME_TIMEZONE),
        120,
    )
    second_session = (
        datetime(2026, 9, 25, 12, 30, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        30,
    )

    assert do_session_timings_overlap(
        first_session,
        second_session,
    ) is True

def test_do_session_timings_overlap_returns_false_when_boundaries_touch():
    first_session = (
        datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        60,
    )
    second_session = (
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 14, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    assert do_session_timings_overlap(
        first_session,
        second_session,
    ) is False

def test_do_session_timings_overlap_returns_false_when_sessions_are_separate():
    first_session = (
        datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        60,
    )
    second_session = (
        datetime(2026, 9, 25, 14, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 15, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    assert do_session_timings_overlap(
        first_session,
        second_session,
    ) is False

def test_does_session_timing_overlap_any_returns_false_when_existing_sessions_are_empty():
    candidate_session = (
        datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    assert does_session_timing_overlap_any(
        candidate_session,
        [],
    ) is False


def test_does_session_timing_overlap_any_returns_true_when_one_session_overlaps():
    candidate_session = (
        datetime(2026, 9, 25, 14, 30, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 15, 30, tzinfo=GAME_TIMEZONE),
        60,
    )

    existing_sessions = [
        (
            datetime(2026, 9, 25, 12, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 25, 13, 0, tzinfo=GAME_TIMEZONE),
            60,
        ),
        (
            datetime(2026, 9, 25, 14, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 25, 15, 0, tzinfo=GAME_TIMEZONE),
            60,
        ),
    ]

    assert does_session_timing_overlap_any(
        candidate_session,
        existing_sessions,
    ) is True


def test_does_session_timing_overlap_any_returns_false_when_all_sessions_are_separate():
    candidate_session = (
        datetime(2026, 9, 25, 14, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 25, 15, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    existing_sessions = [
        (
            datetime(2026, 9, 25, 10, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 25, 11, 0, tzinfo=GAME_TIMEZONE),
            60,
        ),
        (
            datetime(2026, 9, 25, 15, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 25, 16, 0, tzinfo=GAME_TIMEZONE),
            60,
        ),
    ]

    assert does_session_timing_overlap_any(
        candidate_session,
        existing_sessions,
    ) is False

def test_generate_daily_session_timings_retries_when_candidate_overlaps_existing_session(
    monkeypatch,
):
    existing_session = (
        datetime(2026, 9, 26, 0, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 26, 1, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    overlapping_candidate = (
        datetime(2026, 9, 26, 0, 30, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 26, 1, 30, tzinfo=GAME_TIMEZONE),
        60,
    )

    valid_candidate = (
        datetime(2026, 9, 26, 2, 0, tzinfo=GAME_TIMEZONE),
        datetime(2026, 9, 26, 3, 0, tzinfo=GAME_TIMEZONE),
        60,
    )

    existing_sessions = [existing_session]
    original_existing_sessions = existing_sessions.copy()

    mock_generate_session_timing = MagicMock(
        side_effect=[
            overlapping_candidate,
            valid_candidate,
        ]
    )

    monkeypatch.setattr(
        session_generator,
        "should_login",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        session_generator,
        "determine_session_count",
        MagicMock(return_value=1),
    )
    monkeypatch.setattr(
        session_generator,
        "generate_session_timing",
        mock_generate_session_timing,
    )

    result = session_generator.generate_daily_session_timings(
        session_date=date(2026, 9, 25),
        player_type="normal",
        login_probability=1.0,
        rng=random.Random(42),
        existing_sessions=existing_sessions,
    )

    assert result == [valid_candidate]
    assert existing_sessions == original_existing_sessions

    assert mock_generate_session_timing.call_count == 2


def test_build_initial_stage_session_time_returns_session_time():
    attempted_at = datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 27, 18, 1, 30, tzinfo=GAME_TIMEZONE)

    result = build_initial_stage_session_time(
        attempted_at=attempted_at,
        ended_at=ended_at,
    )

    assert result["started_at"] == attempted_at
    assert result["ended_at"] == ended_at
    assert result["session_seconds"] == 90


@pytest.mark.parametrize(
    ("attempted_at", "ended_at"),
    [
        (
            datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE),
        ),
        (
            datetime(2026, 9, 27, 19, 0, 0, tzinfo=GAME_TIMEZONE),
            datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE),
        ),
    ],
)
def test_build_initial_stage_session_time_raises_for_invalid_time(
    attempted_at,
    ended_at,
):
    with pytest.raises(
        ValueError,
        match="ended_at must be later than attempted_at",
    ):
        build_initial_stage_session_time(
            attempted_at=attempted_at,
            ended_at=ended_at,
        )


def test_build_initial_stage_session_record_returns_record():
    user_id = 1
    platform = "ios"
    game_version_id = 1
    attempted_at = datetime(2026, 9, 27, 18, 10, 0, tzinfo=GAME_TIMEZONE)
    ended_at = datetime(2026, 9, 27, 18, 11, 30, tzinfo=GAME_TIMEZONE)

    result = build_initial_stage_session_record(
        user_id=user_id,
        platform=platform,
        game_version_id=game_version_id,
        attempted_at=attempted_at,
        ended_at=ended_at,
    )

    assert result["user_id"] == user_id
    assert result["platform"] == platform
    assert result["game_version_id"] == game_version_id
    assert result["started_at"] == attempted_at
    assert result["ended_at"] == ended_at
    assert result["session_seconds"] == 90
    assert result["end_reason"] == "completed"


@pytest.mark.parametrize(
    "user_id",
    [0, -1],
)
def test_build_initial_stage_session_record_raises_for_invalid_user_id(
    user_id,
):
    with pytest.raises(
        ValueError,
        match="user_id must be positive",
    ):
        build_initial_stage_session_record(
            user_id=user_id,
            platform="ios",
            game_version_id=1,
            attempted_at=datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE),
            ended_at=datetime(2026, 9, 27, 18, 1, 30, tzinfo=GAME_TIMEZONE),
        )


@pytest.mark.parametrize(
    "game_version_id",
    [0, -1],
)
def test_build_initial_stage_session_record_raises_for_invalid_game_version_id(
    game_version_id,
):
    with pytest.raises(
        ValueError,
        match="game_version_id must be positive",
    ):
        build_initial_stage_session_record(
            user_id=1,
            platform="ios",
            game_version_id=game_version_id,
            attempted_at=datetime(2026, 9, 27, 18, 0, 0, tzinfo=GAME_TIMEZONE),
            ended_at=datetime(2026, 9, 27, 18, 1, 30, tzinfo=GAME_TIMEZONE),
        )


def test_generate_initial_stage_session_records_returns_records():
    user_id = 1
    platform = "ios"
    stage_attempt_histories = [
        {
            "attempted_at": datetime(2026, 9, 1, 18, 0, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 1, 18, 1, 30, tzinfo=GAME_TIMEZONE),
        },
        {
            "attempted_at": datetime(2026, 9, 27, 19, 0, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 27, 19, 1, 30, tzinfo=GAME_TIMEZONE),
        },
    ]
    game_versions = [
        GameVersion(
            game_version_id=1,
            platform="ios",
            version_name="1.0.0",
            released_at=datetime(2026, 9, 1, tzinfo=GAME_TIMEZONE),
            retired_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
        ),
        GameVersion(
            game_version_id=2,
            platform="ios",
            version_name="1.0.1",
            released_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
            retired_at=None,
        ),
    ]

    expected_game_version_ids = [1, 2]

    result = generate_initial_stage_session_records(
        user_id=user_id,
        platform=platform,
        stage_attempt_histories=stage_attempt_histories,
        game_versions=game_versions,
    )

    assert len(result) == len(stage_attempt_histories)
    assert result[0]["end_reason"] == "completed"

    for index, session_record in enumerate(result):
        assert session_record["user_id"] == user_id
        assert session_record["platform"] == platform
        assert (
            session_record["started_at"]
            == stage_attempt_histories[index]["attempted_at"]
        )
        assert (
            session_record["ended_at"]
            == stage_attempt_histories[index]["ended_at"]
        )
        assert session_record["session_seconds"] == 90
        assert session_record["game_version_id"] == expected_game_version_ids[index]


def test_generate_initial_stage_session_records_returns_empty_for_no_history():
    user_id = 1
    platform = "ios"
    stage_attempt_histories = []
    game_versions = [
        GameVersion(
            game_version_id=1,
            platform="ios",
            version_name="1.0.0",
            released_at=datetime(2026, 9, 1, tzinfo=GAME_TIMEZONE),
            retired_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
        ),
        GameVersion(
            game_version_id=2,
            platform="ios",
            version_name="1.0.1",
            released_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
            retired_at=None,
        ),
    ]

    result = generate_initial_stage_session_records(
        user_id=user_id,
        platform=platform,
        stage_attempt_histories=stage_attempt_histories,
        game_versions=game_versions,
    )

    assert result == []


def test_generate_initial_stage_session_records_selects_new_version_at_release_boundary():
    user_id = 1
    platform = "ios"
    stage_attempt_histories = [
        {
            "attempted_at": datetime(2026, 9, 10, 0, 0, 0, tzinfo=GAME_TIMEZONE),
            "ended_at": datetime(2026, 9, 10, 0, 1, 30, tzinfo=GAME_TIMEZONE),
        },
    ]
    game_versions = [
        GameVersion(
            game_version_id=1,
            platform="ios",
            version_name="1.0.0",
            released_at=datetime(2026, 9, 1, tzinfo=GAME_TIMEZONE),
            retired_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
        ),
        GameVersion(
            game_version_id=2,
            platform="ios",
            version_name="1.0.1",
            released_at=datetime(2026, 9, 10, tzinfo=GAME_TIMEZONE),
            retired_at=None,
        ),
    ]

    result = generate_initial_stage_session_records(
        user_id=user_id,
        platform=platform,
        stage_attempt_histories=stage_attempt_histories,
        game_versions=game_versions,
    )

    assert len(result) == 1
    assert result[0]["game_version_id"] == 2
    assert result[0]["end_reason"] == "completed"


@pytest.mark.parametrize("offset, expected_hour, expected_minute", [
    (0, 22, 0), (119, 23, 59), (120, 0, 0), (179, 0, 59),
])
def test_calendar_day_mode_keeps_late_window_on_requested_date(offset, expected_hour, expected_minute):
    rng = MagicMock(spec=random.Random)
    rng.randrange.return_value = offset
    requested = date(2026, 9, 30)
    started = generate_session_start_time(requested, 22, 1, rng, calendar_day_only=True)
    assert started == datetime(2026, 9, 30, expected_hour, expected_minute, tzinfo=GAME_TIMEZONE)
    rng.randrange.assert_called_once_with(180)
    if offset >= 120:
        legacy = generate_session_start_time(requested, 22, 1, rng)
        assert legacy.date() == requested + timedelta(days=1)


def test_calendar_day_sessions_avoid_carried_session_and_are_reproducible():
    day = date(2026, 9, 30)
    start = datetime(2026, 9, 30, tzinfo=GAME_TIMEZONE)
    occupied = [(start - timedelta(minutes=20), start + timedelta(hours=1), 80)]
    snapshot = occupied.copy()
    profile = SessionUserProfile(1, "ios", "hardcore", 1., 42)
    versions = [GameVersion(2, "ios", "1.2", start - timedelta(days=10), None)]
    first = generate_session_records_for_user(profile, day, day, versions,
        rng=random.Random(42), existing_session_timings=occupied, calendar_day_only=True)
    second = generate_session_records_for_user(profile, day, day, versions,
        rng=random.Random(42), existing_session_timings=occupied, calendar_day_only=True)
    assert first == second
    assert first
    assert occupied == snapshot
    timings = occupied.copy()
    for row in first:
        timing = (row["started_at"], row["ended_at"], 0)
        assert row["started_at"].date() == day
        assert not does_session_timing_overlap_any(timing, timings)
        timings.append(timing)
