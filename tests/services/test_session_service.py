import random
from datetime import date, datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

from src.services import session_service
from src.services.session_service import (
    generate_and_save_initial_stage_history,
    generate_and_save_sessions,
    generate_and_save_user_sessions,
    generate_initial_stage_attempt_histories_for_user,
    save_initial_stage_history,
)
from src.models.stage_models import StageConfig

GAME_TIMEZONE = ZoneInfo("Asia/Seoul")


def test_generate_and_save_sessions_connects_generation_and_storage(
    monkeypatch,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)

    user_profiles = ["user1", "user2"]
    game_versions = ["1.0.0"]
    session_records = [
        {"session": 1},
        {"session": 2},
        {"session": 3},
    ]
    session_ids = [101, 102, 103]
    connection = MagicMock()
    transaction_context = MagicMock()
    mock_engine = MagicMock()

    mock_fetch_users = MagicMock(return_value=user_profiles)
    mock_fetch_versions = MagicMock(return_value=game_versions)
    mock_generate = MagicMock(return_value=session_records)
    mock_insert = MagicMock(return_value=session_ids)
    mock_engine.begin.return_value = transaction_context
    transaction_context.__enter__.return_value = connection

    monkeypatch.setattr(
        session_service,
        "fetch_users_with_profiles",
        mock_fetch_users,
    )
    monkeypatch.setattr(
        session_service,
        "fetch_game_versions",
        mock_fetch_versions,
    )
    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_users",
        mock_generate,
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(
        session_service,
        "engine",
        mock_engine,
        raising=False,
    )

    result = generate_and_save_sessions(start_date, end_date)

    assert result is session_ids
    mock_generate.assert_called_once_with(
        user_profiles,
        start_date,
        end_date,
        game_versions,
    )
    mock_engine.begin.assert_called_once_with()
    mock_insert.assert_called_once_with(
        connection=connection,
        session_records=session_records,
    )


def test_generate_and_save_sessions_returns_empty_list_without_transaction(
    monkeypatch,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)

    mock_generate = MagicMock(return_value=[])
    mock_insert = MagicMock()
    mock_engine = MagicMock()

    monkeypatch.setattr(
        session_service,
        "fetch_users_with_profiles",
        MagicMock(return_value=[]),
    )
    monkeypatch.setattr(
        session_service,
        "fetch_game_versions",
        MagicMock(return_value=[]),
    )
    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_users",
        mock_generate,
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(
        session_service,
        "engine",
        mock_engine,
        raising=False,
    )

    result = generate_and_save_sessions(start_date, end_date)

    assert result == []
    mock_engine.begin.assert_not_called()
    mock_insert.assert_not_called()


def test_generate_and_save_sessions_propagates_storage_error_to_transaction_owner(
    monkeypatch,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)
    session_records = [{"session": 1}]
    connection = MagicMock()
    transaction_context = MagicMock()
    mock_engine = MagicMock()
    storage_error = RuntimeError("session storage failed")

    transaction_context.__enter__.return_value = connection
    mock_engine.begin.return_value = transaction_context
    mock_insert = MagicMock(side_effect=storage_error)

    monkeypatch.setattr(
        session_service,
        "fetch_users_with_profiles",
        MagicMock(return_value=["user1"]),
    )
    monkeypatch.setattr(
        session_service,
        "fetch_game_versions",
        MagicMock(return_value=["1.0.0"]),
    )
    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_users",
        MagicMock(return_value=session_records),
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(
        session_service,
        "engine",
        mock_engine,
        raising=False,
    )

    with pytest.raises(RuntimeError) as exc_info:
        generate_and_save_sessions(start_date, end_date)

    assert exc_info.value is storage_error
    mock_engine.begin.assert_called_once_with()
    mock_insert.assert_called_once_with(
        connection=connection,
        session_records=session_records,
    )

    exit_args = transaction_context.__exit__.call_args.args

    assert exit_args[0] is RuntimeError
    assert exit_args[1] is storage_error


def test_generate_and_save_user_sessions_returns_session_ids_with_records(
    monkeypatch,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)
    user_profile = "user1"
    game_versions = ["1.0.0"]
    session_records = [
        {"session": 1},
        {"session": 2},
    ]
    session_ids = [102, 101]
    rng = random.Random(42)
    connection = MagicMock()
    mock_generate = MagicMock(return_value=session_records)
    mock_insert = MagicMock(return_value=session_ids)
    mock_engine = MagicMock()

    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_user",
        mock_generate,
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(session_service, "engine", mock_engine)

    result = generate_and_save_user_sessions(
        connection=connection,
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_versions,
        rng=rng,
    )

    assert result == [
        (102, session_records[0]),
        (101, session_records[1]),
    ]
    assert result[0][1] is session_records[0]
    assert result[1][1] is session_records[1]
    mock_generate.assert_called_once_with(
        user_profile=user_profile,
        start_date=start_date,
        end_date=end_date,
        game_versions=game_versions,
        rng=rng,
        login_probability_override=None, existing_session_timings=None,
    )
    assert mock_generate.call_args.kwargs["rng"] is rng
    mock_insert.assert_called_once_with(
        connection=connection,
        session_records=session_records,
    )
    assert mock_insert.call_args.kwargs["connection"] is connection
    assert mock_insert.call_args.kwargs["session_records"] is session_records
    mock_engine.begin.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_generate_and_save_user_sessions_returns_empty_without_insert(
    monkeypatch,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)
    rng = random.Random(42)
    connection = MagicMock()
    mock_generate = MagicMock(return_value=[])
    mock_insert = MagicMock()
    mock_engine = MagicMock()

    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_user",
        mock_generate,
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(session_service, "engine", mock_engine)

    result = generate_and_save_user_sessions(
        connection=connection,
        user_profile="user1",
        start_date=start_date,
        end_date=end_date,
        game_versions=["1.0.0"],
        rng=rng,
    )

    assert result == []
    mock_generate.assert_called_once_with(
        user_profile="user1",
        start_date=start_date,
        end_date=end_date,
        game_versions=["1.0.0"],
        rng=rng,
        login_probability_override=None, existing_session_timings=None,
    )
    assert mock_generate.call_args.kwargs["rng"] is rng
    mock_insert.assert_not_called()
    mock_engine.begin.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("session_ids", [[], [101], [101, 102, 103]])
def test_generate_and_save_user_sessions_raises_when_inserted_id_count_mismatches(
    monkeypatch,
    session_ids,
):
    start_date = date(2026, 9, 25)
    end_date = date(2026, 9, 26)
    rng = random.Random(42)
    session_records = [
        {"session": 1},
        {"session": 2},
    ]
    connection = MagicMock()
    mock_generate = MagicMock(return_value=session_records)
    mock_insert = MagicMock(return_value=session_ids)
    mock_engine = MagicMock()

    monkeypatch.setattr(
        session_service,
        "generate_session_records_for_user",
        mock_generate,
    )
    monkeypatch.setattr(
        session_service,
        "insert_session_records",
        mock_insert,
    )
    monkeypatch.setattr(session_service, "engine", mock_engine)

    with pytest.raises(ValueError):
        generate_and_save_user_sessions(
            connection=connection,
            user_profile="user1",
            start_date=start_date,
            end_date=end_date,
            game_versions=["1.0.0"],
            rng=rng,
        )

    mock_generate.assert_called_once_with(
        user_profile="user1",
        start_date=start_date,
        end_date=end_date,
        game_versions=["1.0.0"],
        rng=rng,
        login_probability_override=None, existing_session_timings=None,
    )
    assert mock_generate.call_args.kwargs["rng"] is rng
    mock_insert.assert_called_once_with(
        connection=connection,
        session_records=session_records,
    )
    assert mock_insert.call_args.kwargs["connection"] is connection
    assert mock_insert.call_args.kwargs["session_records"] is session_records
    mock_engine.begin.assert_not_called()
    connection.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def make_initial_stage_history_inputs():
    session_records = [
        {"session": "first"},
        {"session": "second"},
    ]

    stage_attempt_histories = [
        {
            "attempted_at": datetime(2026, 3, 10, 12, 0),
            "user_power_snapshot": 999,
        },
        {
            "attempted_at": datetime(2026, 3, 20, 12, 0),
            "user_power_snapshot": 1001,
        },
    ]

    user_character_records = [
        {"character_id": 1},
        {"character_id": 2},
        {"character_id": 3},
    ]

    owned_character_ids = [1, 2, 3]

    acquired_at_by_id = {
        1: datetime(2026, 1, 1),
        2: datetime(2026, 1, 10),
        3: datetime(2026, 2, 1),
    }

    rng = random.Random(42)

    return (
        session_records,
        stage_attempt_histories,
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
        rng,
    )


@patch("src.services.session_service.insert_stage_party_member_records")
@patch("src.services.session_service.generate_initial_stage_party_member_records")
@patch("src.services.session_service.insert_stage_attempt_records")
@patch("src.services.session_service.build_initial_user_character_id_by_character_id")
@patch("src.services.session_service.insert_initial_user_character_records")
@patch("src.services.session_service.insert_initial_stage_session_records")
def test_save_initial_stage_history_connects_full_history_flow_in_one_transaction(
    mock_insert_sessions,
    mock_insert_user_characters,
    mock_build_user_character_mapping,
    mock_insert_stage_attempts,
    mock_generate_party_members,
    mock_insert_party_members,
):
    (
        session_records,
        stage_attempt_histories,
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
        rng,
    ) = make_initial_stage_history_inputs()

    connection = MagicMock()

    mock_insert_sessions.return_value = [101, 102]
    mock_insert_user_characters.return_value = [201, 202, 203]
    mock_build_user_character_mapping.return_value = {
        1: 201,
        2: 202,
        3: 203,
    }
    mock_insert_stage_attempts.return_value = [301, 302]
    mock_generate_party_members.return_value = [
        {"stage_attempt_id": 301},
        {"stage_attempt_id": 301},
        {"stage_attempt_id": 301},
        {"stage_attempt_id": 302},
        {"stage_attempt_id": 302},
        {"stage_attempt_id": 302},
    ]

    save_initial_stage_history(
        connection=connection,
        session_records=session_records,
        stage_attempt_histories=stage_attempt_histories,
        user_character_records=user_character_records,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    mock_insert_sessions.assert_called_once_with(
        connection=connection,
        session_records=session_records,
    )

    mock_insert_user_characters.assert_called_once_with(
        connection=connection,
        user_character_records=user_character_records,
    )

    mock_build_user_character_mapping.assert_called_once_with(
        owned_character_ids=owned_character_ids,
        user_character_ids=[201, 202, 203],
    )

    mock_insert_stage_attempts.assert_called_once_with(
        connection=connection,
        stage_attempt_records=stage_attempt_histories,
        session_ids=[101, 102],
    )

    mock_generate_party_members.assert_called_once_with(
        stage_attempt_ids=[301, 302],
        stage_attempt_histories=stage_attempt_histories,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        user_character_id_by_character_id={
            1: 201,
            2: 202,
            3: 203,
        },
        rng=rng,
    )

    mock_insert_party_members.assert_called_once_with(
        connection=connection,
        party_member_records=mock_generate_party_members.return_value,
    )


@patch("src.services.session_service.insert_stage_party_member_records")
@patch("src.services.session_service.generate_initial_stage_party_member_records")
@patch("src.services.session_service.insert_stage_attempt_records")
@patch("src.services.session_service.build_initial_user_character_id_by_character_id")
@patch("src.services.session_service.insert_initial_user_character_records")
@patch("src.services.session_service.insert_initial_stage_session_records")
def test_save_initial_stage_history_uses_same_connection_for_all_database_writes(
    mock_insert_sessions,
    mock_insert_user_characters,
    mock_build_user_character_mapping,
    mock_insert_stage_attempts,
    mock_generate_party_members,
    mock_insert_party_members,
):
    (
        session_records,
        stage_attempt_histories,
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
        rng,
    ) = make_initial_stage_history_inputs()

    connection = MagicMock()

    mock_insert_sessions.return_value = [101, 102]
    mock_insert_user_characters.return_value = [201, 202, 203]
    mock_build_user_character_mapping.return_value = {
        1: 201,
        2: 202,
        3: 203,
    }
    mock_insert_stage_attempts.return_value = [301, 302]
    mock_generate_party_members.return_value = []

    save_initial_stage_history(
        connection=connection,
        session_records=session_records,
        stage_attempt_histories=stage_attempt_histories,
        user_character_records=user_character_records,
        owned_character_ids=owned_character_ids,
        acquired_at_by_id=acquired_at_by_id,
        rng=rng,
    )

    assert mock_insert_sessions.call_args.kwargs["connection"] is connection
    assert mock_insert_user_characters.call_args.kwargs["connection"] is connection
    assert mock_insert_stage_attempts.call_args.kwargs["connection"] is connection
    assert mock_insert_party_members.call_args.kwargs["connection"] is connection


@pytest.mark.parametrize(
    ("session_records", "stage_attempt_histories"),
    [
        (
            [{"session": 1}, {"session": 2}],
            [{"history": 1}],
        ),
        (
            [{"session": 1}],
            [{"history": 1}, {"history": 2}],
        ),
    ],
)
@patch("src.services.session_service.insert_stage_party_member_records")
@patch("src.services.session_service.insert_stage_attempt_records")
@patch("src.services.session_service.insert_initial_user_character_records")
@patch("src.services.session_service.insert_initial_stage_session_records")
def test_save_initial_stage_history_raises_when_session_and_attempt_lengths_differ(
    mock_insert_sessions,
    mock_insert_user_characters,
    mock_insert_stage_attempts,
    mock_insert_party_members,
    session_records,
    stage_attempt_histories,
):
    connection = MagicMock()

    with pytest.raises(
        ValueError,
        match="session_records and stage_attempt_histories must have the same length",
    ):
        save_initial_stage_history(
            connection=connection,
            session_records=session_records,
            stage_attempt_histories=stage_attempt_histories,
            user_character_records=[],
            owned_character_ids=[],
            acquired_at_by_id={},
            rng=random.Random(42),
        )

    mock_insert_sessions.assert_not_called()
    mock_insert_user_characters.assert_not_called()
    mock_insert_stage_attempts.assert_not_called()
    mock_insert_party_members.assert_not_called()


@patch("src.services.session_service.insert_stage_party_member_records")
@patch("src.services.session_service.generate_initial_stage_party_member_records")
@patch("src.services.session_service.insert_stage_attempt_records")
@patch("src.services.session_service.build_initial_user_character_id_by_character_id")
@patch("src.services.session_service.insert_initial_user_character_records")
@patch("src.services.session_service.insert_initial_stage_session_records")
def test_save_initial_stage_history_propagates_database_failure_and_stops_later_steps(
    mock_insert_sessions,
    mock_insert_user_characters,
    mock_build_user_character_mapping,
    mock_insert_stage_attempts,
    mock_generate_party_members,
    mock_insert_party_members,
):
    (
        session_records,
        stage_attempt_histories,
        user_character_records,
        owned_character_ids,
        acquired_at_by_id,
        rng,
    ) = make_initial_stage_history_inputs()

    connection = MagicMock()

    mock_insert_sessions.return_value = [101, 102]
    mock_insert_user_characters.side_effect = RuntimeError("database failure")

    with pytest.raises(RuntimeError, match="database failure"):
        save_initial_stage_history(
            connection=connection,
            session_records=session_records,
            stage_attempt_histories=stage_attempt_histories,
            user_character_records=user_character_records,
            owned_character_ids=owned_character_ids,
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )

    mock_insert_sessions.assert_called_once()
    mock_insert_user_characters.assert_called_once()

    mock_build_user_character_mapping.assert_not_called()
    mock_insert_stage_attempts.assert_not_called()
    mock_generate_party_members.assert_not_called()
    mock_insert_party_members.assert_not_called()

def _stage_config(
    stage_id: int,
    stage_order: int,
    base_recommended_power: int,
    retry_stamina_cost: int,
) -> StageConfig:
    return StageConfig(
        stage_id=stage_id,
        stage_order=stage_order,
        base_recommended_power=base_recommended_power,
        retry_stamina_cost=retry_stamina_cost,
        first_clear_gold=0,
        repeat_clear_gold=0,
        first_clear_material=0,
        repeat_clear_material=0,
        account_exp=0,
    )


@pytest.mark.parametrize(
    ("signup_at", "expected_is_current_stage_cleared"),
    [
        (
            datetime(
                2026,
                3,
                29,
                0,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            False,
        ),
        (
            datetime(
                2026,
                3,
                28,
                0,
                0,
                tzinfo=GAME_TIMEZONE,
            ),
            True,
        ),
    ],
)
@patch(
    "src.services.session_service.generate_initial_stage_attempt_histories"
)
def test_generate_initial_stage_attempt_histories_for_user_passes_expected_current_stage_cleared_state(
    mock_generate_initial_stage_attempt_histories,
    signup_at,
    expected_is_current_stage_cleared,
):
    analysis_start = datetime(
        2026,
        9,
        25,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    stage_configs_by_id = {
        100: _stage_config(100, 1, 800, 20),
        200: _stage_config(200, 2, 1000, 20),
        300: _stage_config(300, 3, 1200, 20),
        400: _stage_config(400, 4, 1400, 20),
        500: _stage_config(500, 5, 1600, 20),
    }

    rng = random.Random(42)

    mock_generate_initial_stage_attempt_histories.return_value = []

    generate_initial_stage_attempt_histories_for_user(
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_stage_id=400,
        player_type="normal",
        user_power=1800,
        rng=rng,
        stage_configs_by_id=stage_configs_by_id,
    )

    assert (
        mock_generate_initial_stage_attempt_histories.call_args.kwargs[
            "is_current_stage_cleared"
        ]
        == expected_is_current_stage_cleared
    )


@patch(
    "src.services.session_service.generate_initial_stage_attempt_histories"
)
def test_generate_initial_stage_attempt_histories_for_user_passes_same_rng_instance(
    mock_generate_initial_stage_attempt_histories,
):
    signup_at = datetime(
        2026,
        3,
        29,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    analysis_start = datetime(
        2026,
        9,
        25,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    stage_configs_by_id = {
        100: _stage_config(100, 1, 800, 20),
        200: _stage_config(200, 2, 1000, 20),
        300: _stage_config(300, 3, 1200, 20),
        400: _stage_config(400, 4, 1400, 20),
        500: _stage_config(500, 5, 1600, 20),
    }

    rng = random.Random(42)

    mock_generate_initial_stage_attempt_histories.return_value = []

    generate_initial_stage_attempt_histories_for_user(
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_stage_id=400,
        player_type="normal",
        user_power=1800,
        rng=rng,
        stage_configs_by_id=stage_configs_by_id,
    )

    passed_rng = (
        mock_generate_initial_stage_attempt_histories.call_args.kwargs["rng"]
    )

    assert passed_rng is rng


@patch(
    "src.services.session_service.generate_initial_stage_attempt_histories"
)
def test_generate_initial_stage_attempt_histories_for_user_returns_generated_histories(
    mock_generate_initial_stage_attempt_histories,
):
    signup_at = datetime(
        2026,
        3,
        29,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    analysis_start = datetime(
        2026,
        9,
        25,
        0,
        0,
        tzinfo=GAME_TIMEZONE,
    )

    stage_configs_by_id = {
        100: _stage_config(100, 1, 800, 20),
        200: _stage_config(200, 2, 1000, 20),
        300: _stage_config(300, 3, 1200, 20),
        400: _stage_config(400, 4, 1400, 20),
        500: _stage_config(500, 5, 1600, 20),
    }

    rng = random.Random(42)

    expected_histories = [
        {"stage_id": 100},
        {"stage_id": 200},
        {"stage_id": 300},
    ]

    mock_generate_initial_stage_attempt_histories.return_value = (
        expected_histories
    )

    result = generate_initial_stage_attempt_histories_for_user(
        signup_at=signup_at,
        analysis_start=analysis_start,
        current_stage_id=400,
        player_type="normal",
        user_power=1800,
        rng=rng,
        stage_configs_by_id=stage_configs_by_id,
    )

    assert result is expected_histories


def test_generate_and_save_initial_stage_history_passes_generated_histories_to_next_steps():
    signup_at = datetime(2026, 3, 28, 0, 0)
    analysis_start = datetime(2026, 9, 25, 0, 0)
    connection = MagicMock()

    stage_configs_by_id = {}
    characters_by_id = {}
    game_versions = []

    rng = random.Random(42)

    stage_attempt_histories = [
        {"stage_id": 100},
        {"stage_id": 200},
    ]

    session_records = [
        {"session": 1},
        {"session": 2},
    ]

    user_character_records = [
        {"character_id": 1},
        {"character_id": 2},
        {"character_id": 3},
    ]

    owned_character_ids = [1, 2, 3]

    acquired_at_by_id = {
        1: signup_at,
        2: signup_at,
        3: signup_at,
    }

    with (
        patch(
            "src.services.session_service.generate_initial_stage_attempt_histories_for_user"
        ) as mock_generate_stage_histories,
        patch(
            "src.services.session_service.generate_initial_stage_session_records"
        ) as mock_generate_session_records,
        patch(
            "src.services.session_service.generate_initial_user_character_data"
        ) as mock_generate_character_data,
        patch(
            "src.services.session_service.save_initial_stage_history"
        ) as mock_save_initial_stage_history,
    ):
        mock_generate_stage_histories.return_value = stage_attempt_histories
        mock_generate_session_records.return_value = session_records
        mock_generate_character_data.return_value = (
            user_character_records,
            owned_character_ids,
            acquired_at_by_id,
        )

        generate_and_save_initial_stage_history(
            connection=connection,
            user_id=10,
            platform="ios",
            signup_at=signup_at,
            analysis_start=analysis_start,
            current_stage_id=400,
            player_type="normal",
            current_user_power=1800,
            stage_configs_by_id=stage_configs_by_id,
            characters_by_id=characters_by_id,
            game_versions=game_versions,
            rng=rng,
        )

        mock_generate_stage_histories.assert_called_once_with(
            signup_at=signup_at,
            analysis_start=analysis_start,
            current_stage_id=400,
            player_type="normal",
            user_power=1800,
            rng=rng,
            stage_configs_by_id=stage_configs_by_id,
        )

        mock_generate_session_records.assert_called_once_with(
            user_id=10,
            platform="ios",
            stage_attempt_histories=stage_attempt_histories,
            game_versions=game_versions,
        )

        mock_generate_character_data.assert_called_once_with(
            user_id=10,
            signup_at=signup_at,
            analysis_start=analysis_start,
            current_user_power=1800,
            stage_attempt_histories=stage_attempt_histories,
            characters_by_id=characters_by_id,
            rng=rng,
        )

        mock_save_initial_stage_history.assert_called_once_with(
            connection=connection,
            session_records=session_records,
            stage_attempt_histories=stage_attempt_histories,
            user_character_records=user_character_records,
            owned_character_ids=owned_character_ids,
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )


def test_generate_and_save_initial_stage_history_passes_generated_character_data_to_save():
    signup_at = datetime(2026, 3, 28, 0, 0)
    analysis_start = datetime(2026, 9, 25, 0, 0)
    connection = MagicMock()

    rng = random.Random(42)

    stage_attempt_histories = [
        {"stage_id": 100},
    ]

    session_records = [
        {"session": 1},
    ]

    user_character_records = [
        {"character_id": 1},
        {"character_id": 3},
        {"character_id": 5},
    ]

    owned_character_ids = [1, 3, 5]

    acquired_at_by_id = {
        1: signup_at,
        3: datetime(2026, 3, 29, 0, 0),
        5: datetime(2026, 3, 30, 0, 0),
    }

    with (
        patch(
            "src.services.session_service.generate_initial_stage_attempt_histories_for_user"
        ) as mock_generate_stage_histories,
        patch(
            "src.services.session_service.generate_initial_stage_session_records"
        ) as mock_generate_session_records,
        patch(
            "src.services.session_service.generate_initial_user_character_data"
        ) as mock_generate_character_data,
        patch(
            "src.services.session_service.save_initial_stage_history"
        ) as mock_save_initial_stage_history,
    ):
        mock_generate_stage_histories.return_value = stage_attempt_histories
        mock_generate_session_records.return_value = session_records
        mock_generate_character_data.return_value = (
            user_character_records,
            owned_character_ids,
            acquired_at_by_id,
        )

        generate_and_save_initial_stage_history(
            connection=connection,
            user_id=10,
            platform="ios",
            signup_at=signup_at,
            analysis_start=analysis_start,
            current_stage_id=400,
            player_type="normal",
            current_user_power=1800,
            stage_configs_by_id={},
            characters_by_id={},
            game_versions=[],
            rng=rng,
        )

        mock_save_initial_stage_history.assert_called_once_with(
            connection=connection,
            session_records=session_records,
            stage_attempt_histories=stage_attempt_histories,
            user_character_records=user_character_records,
            owned_character_ids=owned_character_ids,
            acquired_at_by_id=acquired_at_by_id,
            rng=rng,
        )


def test_generate_and_save_initial_stage_history_passes_same_rng_through_full_flow():
    signup_at = datetime(2026, 3, 28, 0, 0)
    analysis_start = datetime(2026, 9, 25, 0, 0)
    connection = MagicMock()

    rng = random.Random(42)

    with (
        patch(
            "src.services.session_service.generate_initial_stage_attempt_histories_for_user"
        ) as mock_generate_stage_histories,
        patch(
            "src.services.session_service.generate_initial_stage_session_records"
        ) as mock_generate_session_records,
        patch(
            "src.services.session_service.generate_initial_user_character_data"
        ) as mock_generate_character_data,
        patch(
            "src.services.session_service.save_initial_stage_history"
        ) as mock_save_initial_stage_history,
    ):
        mock_generate_stage_histories.return_value = []
        mock_generate_session_records.return_value = []
        mock_generate_character_data.return_value = (
            [],
            [],
            {},
        )

        generate_and_save_initial_stage_history(
            connection=connection,
            user_id=10,
            platform="ios",
            signup_at=signup_at,
            analysis_start=analysis_start,
            current_stage_id=400,
            player_type="normal",
            current_user_power=1800,
            stage_configs_by_id={},
            characters_by_id={},
            game_versions=[],
            rng=rng,
        )

        stage_rng = mock_generate_stage_histories.call_args.kwargs["rng"]
        character_rng = mock_generate_character_data.call_args.kwargs["rng"]
        save_rng = mock_save_initial_stage_history.call_args.kwargs["rng"]
        save_connection = mock_save_initial_stage_history.call_args.kwargs[
            "connection"
        ]

        assert stage_rng is rng
        assert character_rng is rng
        assert save_rng is rng
        assert save_connection is connection


def test_generate_and_save_user_sessions_forwards_probability_and_occupied_timings(monkeypatch):
    connection = MagicMock()
    rng = random.Random(42)
    occupied = [(datetime(2026, 9, 25, 10), datetime(2026, 9, 25, 11), 60)]
    generate = MagicMock(return_value=[])
    insert = MagicMock()
    mock_engine = MagicMock()
    monkeypatch.setattr(session_service, "generate_session_records_for_user", generate)
    monkeypatch.setattr(session_service, "insert_session_records", insert)
    monkeypatch.setattr(session_service, "engine", mock_engine)
    profile, versions = "profile", ["version"]
    result = generate_and_save_user_sessions(
        connection=connection, user_profile=profile, start_date=date(2026, 9, 25),
        end_date=date(2026, 9, 25), game_versions=versions, rng=rng,
        login_probability_override=.37, existing_session_timings=occupied,
    )
    assert result == []
    generate.assert_called_once_with(user_profile=profile, start_date=date(2026, 9, 25),
        end_date=date(2026, 9, 25), game_versions=versions, rng=rng,
        login_probability_override=.37, existing_session_timings=occupied)
    assert generate.call_args.kwargs["existing_session_timings"] is occupied
    assert generate.call_args.kwargs["rng"] is rng
    insert.assert_not_called()
    mock_engine.begin.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
