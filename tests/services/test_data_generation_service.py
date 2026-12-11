from dataclasses import replace
import random
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch, call
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from src.database import engine
from src.services import data_generation_service
from src.generators import gacha_generator
from src.generators.payment_generator import determine_seven_day_payment_count
from src.services import gacha_service
from src.services import analysis_session_timeline_service
from src.services import session_service
from src.services.data_generation_service import generate_and_save_user_analysis_period
from src.generation_config import (
    ANALYSIS_START,
    DEFAULT_GACHA_BANNER_CODE,
)
from src.generators.session_generator import select_game_version_id


def _fetch_user_bootstrap_counts(connection, user_id):
    return dict(
        connection.execute(
            text(
                """
                SELECT
                    (
                        SELECT COUNT(*)
                        FROM ops.sessions
                        WHERE user_id = :user_id
                    ) AS sessions,
                    (
                        SELECT COUNT(*)
                        FROM ops.user_characters
                        WHERE user_id = :user_id
                    ) AS user_characters,
                    (
                        SELECT COUNT(*)
                        FROM ops.stage_attempts AS attempt
                        JOIN ops.sessions AS session
                          ON session.session_id = attempt.session_id
                        WHERE session.user_id = :user_id
                    ) AS stage_attempts,
                    (
                        SELECT COUNT(*)
                        FROM ops.stage_party_members AS party_member
                        JOIN ops.stage_attempts AS attempt
                          ON attempt.stage_attempt_id = party_member.stage_attempt_id
                        JOIN ops.sessions AS session
                          ON session.session_id = attempt.session_id
                        WHERE session.user_id = :user_id
                    ) AS stage_party_members,
                    (
                        SELECT COUNT(*)
                        FROM ops.resource_transactions
                        WHERE user_id = :user_id
                    ) AS resource_transactions,
                    (
                        SELECT COUNT(*)
                        FROM ops.user_resources
                        WHERE user_id = :user_id
                    ) AS user_resources,
                    (SELECT COUNT(*) FROM ops.daily_mission_events
                     WHERE user_id = :user_id) AS daily_mission_events,
                    (SELECT COUNT(*) FROM ops.gacha_pulls
                     WHERE user_id = :user_id) AS gacha_pulls,
                    (SELECT COUNT(*) FROM ops.growth_events
                     WHERE user_id = :user_id) AS growth_events
                """
            ),
            {"user_id": user_id},
        ).mappings().one()
    )


@pytest.fixture
def saved_postgres_bootstrap_user():
    if not (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_")):
        pytest.fail("saved_postgres_bootstrap_user requires an isolated test database")
    required_exp_by_level = (
        data_generation_service.fetch_required_exp_by_level()
    )
    generated_users = data_generation_service.build_users(
        seed=42,
        required_exp_by_level=required_exp_by_level,
    )
    base_user = max(
        generated_users,
        key=lambda user: (user.current_stage_id, -user.user_id),
    )

    with engine.connect() as connection:
        sequence_name = connection.execute(
            text(
                """
                SELECT PG_GET_SERIAL_SEQUENCE(
                    'ops.users',
                    'user_id'
                )
                """
            )
        ).scalar_one()
        sequence_state = connection.execute(
            text(
                f"SELECT last_value, is_called FROM {sequence_name}"
            )
        ).mappings().one()

        while True:
            user_id = 8_000_000_000_000_000_000 + (
                uuid4().int % 1_000_000_000_000_000_000
            )
            user_exists = connection.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM ops.users
                        WHERE user_id = :user_id
                    )
                    """
                ),
                {"user_id": user_id},
            ).scalar_one()

            if not user_exists:
                break

    user = replace(base_user, user_id=user_id)
    user_saved = False

    try:
        data_generation_service.save_users([user])
        user_saved = True
        yield user
    finally:
        try:
            if user_saved:
                with engine.begin() as connection:
                    for table in ("cs_tickets", "crash_events", "growth_events", "gacha_pulls"):
                        connection.execute(
                            text(f"DELETE FROM ops.{table} WHERE user_id = :user_id"),
                            {"user_id": user_id},
                        )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.stage_party_members AS party_member
                            USING ops.stage_attempts AS attempt,
                                  ops.sessions AS session
                            WHERE party_member.stage_attempt_id = attempt.stage_attempt_id
                              AND attempt.session_id = session.session_id
                              AND session.user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.stage_attempts AS attempt
                            USING ops.sessions AS session
                            WHERE attempt.session_id = session.session_id
                              AND session.user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.resource_transactions
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.daily_mission_events
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.user_resources
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.sessions
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.user_characters
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM simulation.user_profiles
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
                    connection.execute(
                        text(
                            """
                            DELETE FROM ops.users
                            WHERE user_id = :user_id
                            """
                        ),
                        {"user_id": user_id},
                    )
        finally:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        SELECT SETVAL(
                            CAST(:sequence_name AS regclass),
                            :last_value,
                            :is_called
                        )
                        """
                    ),
                    {
                        "sequence_name": sequence_name,
                        "last_value": sequence_state["last_value"],
                        "is_called": sequence_state["is_called"],
                    },
                )


def test_generate_initial_data_orchestrates_users_and_historical_bootstrap(
    monkeypatch,
):
    required_exp_by_level = {1: 0, 2: 100}
    stage_configs_by_id = {1: Mock(), 2: Mock()}
    characters_by_id = {1: Mock(), 2: Mock(), 3: Mock()}
    game_versions = [Mock()]

    users = [
        SimpleNamespace(
            user_id=1,
            platform="ios",
            signup_at=Mock(),
            current_stage_id=3,
            player_type="normal",
            current_power=1200,
            random_seed=420001,
        ),
        SimpleNamespace(
            user_id=2,
            platform="android",
            signup_at=Mock(),
            current_stage_id=5,
            player_type="hardcore",
            current_power=2200,
            random_seed=420002,
        ),
    ]

    fetch_required_exp_by_level = Mock(
        return_value=required_exp_by_level
    )
    fetch_stage_configs_by_id = Mock(
        return_value=stage_configs_by_id
    )
    fetch_character_configs_by_id = Mock(
        return_value=characters_by_id
    )
    fetch_game_versions = Mock(
        return_value=game_versions
    )
    build_users = Mock(return_value=users)
    save_users = Mock()
    generate_and_save_user_bootstrap = Mock()

    monkeypatch.setattr(
        data_generation_service,
        "fetch_required_exp_by_level",
        fetch_required_exp_by_level,
    )
    monkeypatch.setattr(
        data_generation_service,
        "fetch_stage_configs_by_id",
        fetch_stage_configs_by_id,
    )
    monkeypatch.setattr(
        data_generation_service,
        "fetch_character_configs_by_id",
        fetch_character_configs_by_id,
    )
    monkeypatch.setattr(
        data_generation_service,
        "fetch_game_versions",
        fetch_game_versions,
    )
    monkeypatch.setattr(
        data_generation_service,
        "build_users",
        build_users,
    )
    monkeypatch.setattr(
        data_generation_service,
        "save_users",
        save_users,
    )
    monkeypatch.setattr(
        data_generation_service,
        "generate_and_save_user_bootstrap",
        generate_and_save_user_bootstrap,
    )

    result = data_generation_service.generate_initial_data(seed=42)

    fetch_required_exp_by_level.assert_called_once_with()
    fetch_stage_configs_by_id.assert_called_once_with()
    fetch_character_configs_by_id.assert_called_once_with()
    fetch_game_versions.assert_called_once_with()

    build_users.assert_called_once_with(
        seed=42,
        required_exp_by_level=required_exp_by_level,
    )

    save_users.assert_called_once_with(users)

    assert generate_and_save_user_bootstrap.call_count == 2

    generate_and_save_user_bootstrap.assert_any_call(
        user=users[0],
        analysis_start=ANALYSIS_START,
        stage_configs_by_id=stage_configs_by_id,
        characters_by_id=characters_by_id,
        game_versions=game_versions,
    )

    generate_and_save_user_bootstrap.assert_any_call(
        user=users[1],
        analysis_start=ANALYSIS_START,
        stage_configs_by_id=stage_configs_by_id,
        characters_by_id=characters_by_id,
        game_versions=game_versions,
    )

    assert result is users


def test_generate_and_save_user_bootstrap_uses_one_transaction_and_same_rng(
    monkeypatch,
):
    user = MagicMock()
    user.user_id = 10
    user.random_seed = 1234
    user.platform = "ios"
    user.signup_at = datetime(2026, 3, 1, 0, 0)
    user.current_stage_id = 4
    user.player_type = "normal"
    user.current_power = 1800

    analysis_start = datetime(2026, 9, 25, 0, 0)

    stage_configs_by_id = {}
    characters_by_id = {}
    game_versions = []

    connection = MagicMock()
    rng = MagicMock()

    mock_engine = MagicMock()
    mock_engine.begin.return_value.__enter__.return_value = connection

    mock_random = MagicMock(return_value=rng)
    mock_generate_history = MagicMock()
    mock_generate_resources = MagicMock()
    mock_historical_payments = MagicMock(return_value=[])

    monkeypatch.setattr(
        data_generation_service,
        "engine",
        mock_engine,
    )
    monkeypatch.setattr(
        data_generation_service.random,
        "Random",
        mock_random,
    )
    monkeypatch.setattr(
        data_generation_service,
        "generate_and_save_initial_stage_history",
        mock_generate_history,
    )
    monkeypatch.setattr(
        data_generation_service,
        "generate_and_save_initial_resources",
        mock_generate_resources,
    )
    # This orchestration test supplies mock users/times; the new participant's
    # eligibility and real persistence are verified in its dedicated tests.
    monkeypatch.setattr(data_generation_service, "generate_and_save_historical_payments_with_connection",
                        mock_historical_payments)

    data_generation_service.generate_and_save_user_bootstrap(
        user=user,
        analysis_start=analysis_start,
        stage_configs_by_id=stage_configs_by_id,
        characters_by_id=characters_by_id,
        game_versions=game_versions,
    )

    mock_random.assert_called_once_with(user.random_seed)
    mock_engine.begin.assert_called_once_with()
    mock_historical_payments.assert_called_once_with(connection, user, analysis_start)

    mock_generate_history.assert_called_once_with(
        connection=connection,
        user_id=user.user_id,
        platform=user.platform,
        signup_at=user.signup_at,
        analysis_start=analysis_start,
        current_stage_id=user.current_stage_id,
        player_type=user.player_type,
        current_user_power=user.current_power,
        stage_configs_by_id=stage_configs_by_id,
        characters_by_id=characters_by_id,
        game_versions=game_versions,
        rng=rng,
    )

    mock_generate_resources.assert_called_once_with(
        connection=connection,
        user_id=user.user_id,
        current_stage_id=user.current_stage_id,
        player_type=user.player_type,
        stage_configs_by_id=stage_configs_by_id,
        occurred_at=analysis_start,
        rng=rng,
    )

    history_connection = mock_generate_history.call_args.kwargs["connection"]
    resource_connection = mock_generate_resources.call_args.kwargs["connection"]

    history_rng = mock_generate_history.call_args.kwargs["rng"]
    resource_rng = mock_generate_resources.call_args.kwargs["rng"]

    assert history_connection is connection
    assert resource_connection is connection
    assert history_rng is rng
    assert resource_rng is rng


def test_generate_and_save_user_bootstrap_persists_initial_gacha_ticket(
    saved_postgres_bootstrap_user,
):
    user = saved_postgres_bootstrap_user
    stage_configs_by_id = (
        data_generation_service.fetch_stage_configs_by_id()
    )
    characters_by_id = (
        data_generation_service.fetch_character_configs_by_id()
    )
    game_versions = data_generation_service.fetch_game_versions()

    data_generation_service.generate_and_save_user_bootstrap(
        user=user,
        analysis_start=ANALYSIS_START,
        stage_configs_by_id=stage_configs_by_id,
        characters_by_id=characters_by_id,
        game_versions=game_versions,
    )

    with engine.connect() as connection:
        saved_transaction = connection.execute(
            text(
                """
                SELECT
                    resource_type,
                    transaction_type,
                    amount_delta,
                    balance_after
                FROM ops.resource_transactions
                WHERE user_id = :user_id
                  AND resource_type = 'gacha_ticket'
                  AND transaction_type = 'initial_balance'
                """
            ),
            {
                "user_id": user.user_id,
            },
        ).mappings().one()

        saved_resource = connection.execute(
            text(
                """
                SELECT resource_type, balance
                FROM ops.user_resources
                WHERE user_id = :user_id
                  AND resource_type = 'gacha_ticket'
                """
            ),
            {
                "user_id": user.user_id,
            },
        ).mappings().one()

    assert saved_transaction["resource_type"] == "gacha_ticket"
    assert saved_transaction["transaction_type"] == "initial_balance"
    assert saved_transaction["amount_delta"] == 1
    assert saved_transaction["balance_after"] == 1

    assert saved_resource["resource_type"] == "gacha_ticket"
    assert saved_resource["balance"] == 1


def test_generate_and_save_user_bootstrap_rolls_back_historical_data_when_resource_generation_fails(
    monkeypatch,
    saved_postgres_bootstrap_user,
):
    user = saved_postgres_bootstrap_user
    stage_configs_by_id = (
        data_generation_service.fetch_stage_configs_by_id()
    )
    characters_by_id = (
        data_generation_service.fetch_character_configs_by_id()
    )
    game_versions = data_generation_service.fetch_game_versions()
    counts_before_rollback = None

    def fail_after_checking_historical_storage(**kwargs):
        nonlocal counts_before_rollback
        counts_before_rollback = _fetch_user_bootstrap_counts(
            connection=kwargs["connection"],
            user_id=kwargs["user_id"],
        )

        assert counts_before_rollback["sessions"] > 0
        assert counts_before_rollback["user_characters"] > 0
        assert (
            counts_before_rollback["stage_attempts"]
            == counts_before_rollback["sessions"]
        )
        assert (
            counts_before_rollback["stage_party_members"]
            == counts_before_rollback["stage_attempts"] * 3
        )
        assert counts_before_rollback["resource_transactions"] == 0
        assert counts_before_rollback["user_resources"] == 0

        raise RuntimeError("resource failure")

    monkeypatch.setattr(
        data_generation_service,
        "generate_and_save_initial_resources",
        fail_after_checking_historical_storage,
    )

    with pytest.raises(RuntimeError, match="^resource failure$"):
        data_generation_service.generate_and_save_user_bootstrap(
            user=user,
            analysis_start=ANALYSIS_START,
            stage_configs_by_id=stage_configs_by_id,
            characters_by_id=characters_by_id,
            game_versions=game_versions,
        )

    assert counts_before_rollback is not None

    with engine.connect() as connection:
        counts_after_rollback = _fetch_user_bootstrap_counts(
            connection=connection,
            user_id=user.user_id,
        )
        saved_rows = connection.execute(
            text(
                """
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM ops.users
                        WHERE user_id = :user_id
                    ) AS user_exists,
                    EXISTS (
                        SELECT 1
                        FROM simulation.user_profiles
                        WHERE user_id = :user_id
                    ) AS profile_exists
                """
            ),
            {"user_id": user.user_id},
        ).mappings().one()

    assert counts_after_rollback == {
        "sessions": 0,
        "user_characters": 0,
        "stage_attempts": 0,
        "stage_party_members": 0,
        "resource_transactions": 0,
        "user_resources": 0,
        "daily_mission_events": 0,
        "gacha_pulls": 0,
        "growth_events": 0,
    }
    assert saved_rows["user_exists"] is True
    assert saved_rows["profile_exists"] is True

@pytest.fixture
def daily_mission_mocks(monkeypatch):
    reward = Mock(return_value=1)
    completed_at = Mock(wraps=data_generation_service.generate_daily_mission_completed_at)
    save = Mock(return_value=(201, 301))
    monkeypatch.setattr(data_generation_service, "determine_daily_mission_gacha_ticket_reward", reward)
    monkeypatch.setattr(data_generation_service, "generate_daily_mission_completed_at", completed_at)
    return SimpleNamespace(reward=reward, completed_at=completed_at, save=save)


@pytest.fixture
def analysis_period_mocks(monkeypatch, daily_mission_mocks):
    from analysis_owner_timeline_support import prepare_empty_general_login
    monkeypatch.setattr(data_generation_service, 'prepare_general_login_decision_with_connection', prepare_empty_general_login)
    from analysis_owner_timeline_support import stub_owner_timeline
    connection = MagicMock()
    rng = Mock(spec=random.Random)
    rng.choice.side_effect = lambda records: records[0]
    rng.randint.return_value = 0
    random_factory = Mock(return_value=rng)
    transaction_context = MagicMock()
    transaction_context.__enter__.return_value = connection
    transaction_context.__exit__.return_value = False
    mock_engine = MagicMock()
    mock_engine.begin.return_value = transaction_context
    sessions = Mock(return_value=[])

    def generate_daily(**kwargs):
        for _, record in sessions.return_value:
            record.update(user_id=1, platform="ios", game_version_id=2, end_reason="logout")
        return [record for _, record in sessions.return_value
                if record["started_at"].date() == kwargs["start_date"]]

    sessions.side_effect = generate_daily
    insert = Mock(side_effect=lambda connection, records: [
        session_id for session_id, record in sessions.return_value if record is records[0]
    ])
    recovery = Mock(return_value=None)
    stage = Mock(return_value=(SimpleNamespace(
        updated_player_state=SimpleNamespace(current_stage_id=2, cleared_stage_ids=[1]),
        stage_attempt_records=[], stage_reward_records=[], growth_retry_records=[],
        crash_attempt_index=None,
    ), None))

    def stage_participant(**kwargs):
        result, crash_event_id = stage(**kwargs)
        for attempt in result.stage_attempt_records:
            attempt.setdefault("attempted_at", kwargs["session_started_at"])
            attempt.setdefault("ended_at", kwargs["session_started_at"] + timedelta(seconds=1))
        return SimpleNamespace(result=result, crash_event_id=crash_event_id)

    def save_timeline(**kwargs):
        for event in kwargs["mission_events"]:
            daily_mission_mocks.save(connection=kwargs["connection"], user_id=event.user_id,
                mission_date=event.mission_date, completed_at=event.completed_at, reward_ticket=event.reward_ticket)
        return SimpleNamespace(payments=(), missions=[SimpleNamespace(planned=event) for event in kwargs["mission_events"]])

    gacha = Mock(return_value=([], [], 1200))
    growth = Mock(return_value=None)
    incident_rule = {"parameter_config": {
        "cs_ticket_probability": .25,
        "post_crash_behavior": {"reconnect_within_10_minutes": .55,
                                "stop_playing_same_day": .30, "skip_next_day": .15},
        "next_day_login_penalty_pp": {"reconnected": 5, "stopped_same_day": 12},
    }}
    difficulty_rule = dict(
        starts_at=ANALYSIS_START + timedelta(days=2), ends_at=None, target_stage_id=4,
        target_platform=None, target_version_id=None,
        parameter_config={"recommended_power_multiplier": 1.2},
    )
    incident = Mock(side_effect=lambda connection, code:
                    incident_rule if code == "ios_stage_1_3_crash" else difficulty_rule)
    payer = Mock(return_value="non_payer")
    monkeypatch.setattr(data_generation_service, "engine", mock_engine)
    monkeypatch.setattr(data_generation_service.random, "Random", random_factory)
    monkeypatch.setattr(data_generation_service, "fetch_crash_incident_rule", incident)
    monkeypatch.setattr(data_generation_service, "fetch_user_payer_profile_with_connection", payer)
    monkeypatch.setattr(data_generation_service, "fetch_user_signup_at", Mock(return_value=ANALYSIS_START-timedelta(days=30)))
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", sessions)
    monkeypatch.setattr(data_generation_service, "insert_session_records", insert)
    monkeypatch.setattr(data_generation_service, "generate_and_save_daily_stamina_recovery_with_connection", recovery)
    monkeypatch.setattr(data_generation_service, "prepare_stage_session_with_connection", stage_participant)
    monkeypatch.setattr(data_generation_service, "save_stage_session_records_with_connection",
                        Mock(side_effect=lambda **kwargs: kwargs["prepared"]))
    monkeypatch.setattr(data_generation_service, "save_analysis_session_timeline_with_connection", save_timeline)
    stub_owner_timeline(monkeypatch, data_generation_service, save_timeline)
    monkeypatch.setattr(data_generation_service, "generate_and_save_gacha_pull_results_with_connection", gacha)
    monkeypatch.setattr(data_generation_service, "generate_and_save_daily_growth_action_with_connection", growth)
    return SimpleNamespace(
        connection=connection, rng=rng, random_factory=random_factory,
        engine=mock_engine, transaction=transaction_context,
        sessions=sessions, insert=insert, recovery=recovery, stage=stage, gacha=gacha,
        growth=growth, incident=incident, incident_rule=incident_rule, difficulty_rule=difficulty_rule, payer=payer,
        reward=daily_mission_mocks.reward,
        completed_at=daily_mission_mocks.completed_at, save=daily_mission_mocks.save,
        arguments=dict(
            mission_policy_enabled=False,  # Original structural reference; full-policy tests opt in explicitly.
            user_profile=SimpleNamespace(user_id=1, platform="ios", player_type="normal",
                                         login_probability=.8, random_seed=12345),
            start_date=date(2026, 9, 25), end_date=date(2026, 9, 27),
            stage_configs_by_id={1: Mock()}, required_exp_by_level={1: 0},
            characters_by_id={1: Mock()}, game_versions=[Mock()],
        ),
    )


@pytest.mark.parametrize(
    "stage_attempt_records, cleared_stage_ids, has_current_stage_loss",
    [
        pytest.param([{"stage_id": 2, "result": "loss"}], [1], True,
                     id="uncleared-current-stage-loss"),
        pytest.param([{"stage_id": 1, "result": "loss"},
                      {"stage_id": 2, "result": "win"},
                      {"stage_id": 2, "result": "interrupted"}], [1], False,
                     id="no-current-stage-loss"),
        pytest.param([{"stage_id": 2, "result": "loss"}], [1, 2], False,
                     id="current-stage-already-cleared"),
        pytest.param([], [1], False, id="no-stage-attempts"),
    ],
)
def test_generate_and_save_user_analysis_period_uses_shared_connection_and_rng(
    analysis_period_mocks, stage_attempt_records, cleared_stage_ids, has_current_stage_loss,
):
    mocks = analysis_period_mocks
    mocks.sessions.return_value = [
        (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (102, {"started_at": datetime(2026, 9, 26, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 11, tzinfo=ANALYSIS_START.tzinfo)}),
    ]
    mocks.stage.side_effect = [
        mocks.stage.return_value,
        (SimpleNamespace(
            updated_player_state=SimpleNamespace(current_stage_id=2, cleared_stage_ids=cleared_stage_ids),
            stage_attempt_records=stage_attempt_records, stage_reward_records=[],
            growth_retry_records=[], crash_attempt_index=None,
        ), None),
    ]

    result = generate_and_save_user_analysis_period(**mocks.arguments)

    assert result is None
    mocks.random_factory.assert_called_once_with(12345)
    mocks.engine.begin.assert_called_once_with()
    assert mocks.sessions.call_count == 3
    assert [entry.kwargs["start_date"] for entry in mocks.sessions.call_args_list] == [
        date(2026, 9, 25), date(2026, 9, 26), date(2026, 9, 27),
    ]
    for entry in mocks.sessions.call_args_list:
        assert entry.kwargs["start_date"] == entry.kwargs["end_date"]
        assert entry.kwargs["user_profile"] is mocks.arguments["user_profile"]
        assert entry.kwargs["game_versions"] is mocks.arguments["game_versions"]
        assert entry.kwargs["login_probability_override"] == .8
        assert entry.kwargs["calendar_day_only"] is True
    assert mocks.incident.call_args_list == [
        call(mocks.connection, "ios_stage_1_3_crash"),
        call(mocks.connection, "stage_1_4_difficulty_spike"),
        call(mocks.connection, "adena_balance_issue"),
    ]
    mocks.payer.assert_called_once_with(connection=mocks.connection, user_id=1)
    assert mocks.insert.call_args_list == [
        call(mocks.connection, [record]) for _, record in mocks.sessions.return_value
    ]
    assert mocks.stage.call_args_list == [
        call(
            connection=mocks.connection, user_id=1, session_id=session_id,
            player_type="normal", session_started_at=record["started_at"],
            session_ended_at=record["ended_at"],
            stage_configs_by_id=mocks.arguments["stage_configs_by_id"],
            required_exp_by_level=mocks.arguments["required_exp_by_level"],
            characters_by_id=mocks.arguments["characters_by_id"],
            interrupted_attempt_number=None, rng=mocks.rng,
            platform="ios", game_version_id=2, incident_rule=mocks.incident_rule,
            allow_stage_deferral=True,
            difficulty_incident_rule=mocks.difficulty_rule,
        )
        for session_id, record in mocks.sessions.return_value
    ]
    assert mocks.gacha.call_args_list == [
        call(
            connection=mocks.connection, user_id=1, session_id=session_id,
            pulled_at=record["ended_at"], banner_code=DEFAULT_GACHA_BANNER_CODE,
            player_type="normal", characters_by_id=mocks.arguments["characters_by_id"],
            rng=mocks.rng,
        )
        for session_id, record in mocks.sessions.return_value
    ]
    assert DEFAULT_GACHA_BANNER_CODE == "standard"
    assert mocks.save.call_args_list == [
        call(
            connection=mocks.connection, user_id=1,
            mission_date=record["started_at"].date(),
            completed_at=record["started_at"], reward_ticket=1,
        )
        for _, record in mocks.sessions.return_value
    ]
    assert mocks.rng.choice.call_count == 6
    assert [entry.args[0][0].record for entry in mocks.rng.choice.call_args_list
        if hasattr(entry.args[0][0], "record")] == [
        record for _, record in mocks.sessions.return_value for _ in range(2)
    ]
    assert mocks.growth.call_args_list == [
        call(
            connection=mocks.connection, user_id=1, session_id=session_id,
            player_type="normal", has_current_stage_loss=expected_loss,
            occurred_at=record["ended_at"], rng=mocks.rng,
        )
        for (session_id, record), expected_loss in zip(
            mocks.sessions.return_value, [False, has_current_stage_loss],
        )
    ]
    for participant in (mocks.recovery, mocks.stage, mocks.growth, mocks.save, mocks.gacha):
        for invocation in participant.call_args_list:
            assert invocation.kwargs["connection"] is mocks.connection
    for generator in (mocks.sessions, mocks.stage, mocks.reward, mocks.completed_at,
                      mocks.gacha, mocks.growth):
        for invocation in generator.call_args_list:
            assert invocation.kwargs["rng"] is mocks.rng
    mocks.transaction.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize("recovery_result", [201, None], ids=["recovered", "no-recovery-needed"])
def test_generate_and_save_user_analysis_period_recovers_stamina_once_per_login_date(
    analysis_period_mocks, recovery_result,
):
    mocks = analysis_period_mocks
    mocks.recovery.return_value = recovery_result
    mocks.sessions.return_value = [
        (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (102, {"started_at": datetime(2026, 9, 25, 20, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 21, tzinfo=ANALYSIS_START.tzinfo)}),
        (103, {"started_at": datetime(2026, 9, 26, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (104, {"started_at": datetime(2026, 9, 26, 20, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 21, tzinfo=ANALYSIS_START.tzinfo)}),
    ]

    generate_and_save_user_analysis_period(**mocks.arguments)

    assert mocks.recovery.call_args_list == [
        call(
            connection=mocks.connection, user_id=mocks.arguments["user_profile"].user_id,
            session_id=session_id, occurred_at=record["started_at"],
        )
        for session_id, record in (mocks.sessions.return_value[0], mocks.sessions.return_value[2])
    ]
    for invocation in mocks.recovery.call_args_list:
        assert invocation.kwargs["connection"] is mocks.connection


def test_generate_and_save_user_analysis_period_recovers_stamina_before_stage(
    analysis_period_mocks,
):
    mocks = analysis_period_mocks
    mocks.sessions.return_value = [
        (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (102, {"started_at": datetime(2026, 9, 25, 20, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 21, tzinfo=ANALYSIS_START.tzinfo)}),
        (103, {"started_at": datetime(2026, 9, 26, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (104, {"started_at": datetime(2026, 9, 26, 20, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 21, tzinfo=ANALYSIS_START.tzinfo)}),
    ]
    timeline = Mock()
    for name in ("recovery", "stage", "growth", "save", "gacha"):
        timeline.attach_mock(getattr(mocks, name), name)

    generate_and_save_user_analysis_period(**mocks.arguments)

    assert [invocation[0] for invocation in timeline.mock_calls] == [
        "recovery", "stage", "save", "growth", "gacha", "stage",
        "recovery", "stage", "save", "growth", "gacha", "stage",
    ]
    assert [
        (invocation[0], invocation.kwargs["session_id"])
        for invocation in timeline.mock_calls
        if invocation[0] in ("recovery", "stage")
    ] == [
        ("recovery", 101), ("stage", 101), ("stage", 102),
        ("recovery", 103), ("stage", 103), ("stage", 104),
    ]


def test_generate_and_save_user_analysis_period_does_not_recover_again_for_cross_midnight_session(
    analysis_period_mocks,
):
    mocks = analysis_period_mocks
    started_at = datetime(2026, 9, 25, 23, 50, tzinfo=ANALYSIS_START.tzinfo)
    ended_at = datetime(2026, 9, 26, 0, 20, tzinfo=ANALYSIS_START.tzinfo)
    mocks.sessions.return_value = [(101, {"started_at": started_at, "ended_at": ended_at})]

    generate_and_save_user_analysis_period(**mocks.arguments)

    mocks.recovery.assert_called_once_with(
        connection=mocks.connection, user_id=mocks.arguments["user_profile"].user_id,
        session_id=101, occurred_at=started_at,
    )
    # Both dates remain mission candidates, but only the start date is a login date.
    assert [invocation.kwargs["mission_date"] for invocation in mocks.save.call_args_list] == [
        started_at.date(), ended_at.date(),
    ]


@pytest.mark.parametrize("has_next_day_login", [False, True])
def test_generate_and_save_user_analysis_period_excludes_midnight_end_from_next_day_missions(
    analysis_period_mocks, has_next_day_login,
):
    mocks = analysis_period_mocks
    started_at = datetime(2026, 9, 25, 23, 50, tzinfo=ANALYSIS_START.tzinfo)
    ended_at = datetime(2026, 9, 26, tzinfo=ANALYSIS_START.tzinfo)
    mocks.sessions.return_value = [
        (101, {"started_at": started_at, "ended_at": ended_at}),
    ]
    if has_next_day_login:
        mocks.sessions.return_value.append(
            (102, {
                "started_at": ended_at + timedelta(hours=10),
                "ended_at": ended_at + timedelta(hours=11),
            })
        )

    generate_and_save_user_analysis_period(**mocks.arguments)

    assert mocks.reward.call_count == len(mocks.sessions.return_value)
    assert [invocation.kwargs["session_time_ranges"]
            for invocation in mocks.completed_at.call_args_list] == [
        [(record["started_at"], record["ended_at"])]
        for _, record in mocks.sessions.return_value
    ]
    assert mocks.save.call_args_list == [
        call(
            connection=mocks.connection, user_id=1,
            mission_date=record["started_at"].date(),
            completed_at=record["started_at"], reward_ticket=1,
        )
        for _, record in mocks.sessions.return_value
    ]


def test_generate_and_save_user_analysis_period_skips_activity_when_no_sessions(
    analysis_period_mocks,
):
    mocks = analysis_period_mocks
    assert generate_and_save_user_analysis_period(**mocks.arguments) is None
    assert mocks.sessions.call_count == 3
    mocks.insert.assert_not_called()
    mocks.engine.begin.assert_called_once_with()
    for dependency in (mocks.recovery, mocks.stage, mocks.reward, mocks.completed_at, mocks.save,
                       mocks.gacha, mocks.growth):
        dependency.assert_not_called()
    mocks.rng.choice.assert_not_called()
    mocks.rng.randint.assert_not_called()
    mocks.transaction.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize("reward_ticket", [0, 1], ids=["incomplete", "completed"])
def test_generate_and_save_user_analysis_period_plans_then_processes_selected_session(
    analysis_period_mocks, reward_ticket,
):
    mocks = analysis_period_mocks
    first = (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)})
    second = (102, {"started_at": datetime(2026, 9, 25, 20, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 21, tzinfo=ANALYSIS_START.tzinfo)})
    mocks.sessions.return_value = [first, second]
    mocks.reward.return_value = reward_ticket
    mocks.rng.choice.side_effect = lambda records: records[-1] if hasattr(records[0], "record") else records[0]
    timeline = Mock()
    for name in ("sessions", "insert", "reward", "completed_at",
                 "recovery", "stage", "growth", "save", "gacha"):
        timeline.attach_mock(getattr(mocks, name), name)

    generate_and_save_user_analysis_period(**mocks.arguments)

    expected_order = ["sessions", "reward"]
    if reward_ticket:
        expected_order.append("completed_at")
    expected_order.extend(["insert", "recovery", "stage"])
    if reward_ticket:
        expected_order.append("save")
    expected_order.extend(["insert", "stage", "growth", "gacha", "sessions", "sessions"])
    assert [invocation[0] for invocation in timeline.mock_calls] == expected_order
    assert [invocation.kwargs["session_id"] for invocation in mocks.stage.call_args_list] == [101, 102]
    mocks.reward.assert_called_once_with(player_type="normal", rng=mocks.rng)
    assert mocks.completed_at.call_count == reward_ticket
    assert mocks.save.call_count == reward_ticket
    mocks.gacha.assert_called_once()
    assert mocks.gacha.call_args.kwargs["session_id"] == 102
    assert mocks.gacha.call_args.kwargs["pulled_at"] == second[1]["ended_at"]
    assert mocks.rng.choice.call_count == 2 + reward_ticket
    for entry in mocks.rng.choice.call_args_list:
        if not hasattr(entry.args[0][0], "record"):
            continue
        assert [session.record for session in entry.args[0]] == [first[1], second[1]]
    mocks.growth.assert_called_once_with(
        connection=mocks.connection, user_id=1, session_id=102, player_type="normal",
        has_current_stage_loss=False, occurred_at=second[1]["ended_at"], rng=mocks.rng,
    )
    # A zero-pull result still leaves both Stage sessions processed exactly once.
    assert mocks.gacha.return_value[0] == []


@pytest.mark.parametrize(
    ("session_time_ranges", "expected_dates", "expected_mission_sessions", "expected_gacha_sessions"),
    [
        pytest.param(
            [(datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)),
             (datetime(2026, 9, 25, 20, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 25, 21, tzinfo=ANALYSIS_START.tzinfo))],
            [date(2026, 9, 25)], [101], [101], id="multiple-sessions-one-date",
        ),
        pytest.param(
            [(datetime(2026, 9, 25, 23, 45, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 26, 0, 15, tzinfo=ANALYSIS_START.tzinfo)),
             (datetime(2026, 9, 26, 10, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 26, 11, tzinfo=ANALYSIS_START.tzinfo))],
            [date(2026, 9, 25), date(2026, 9, 26)], [101, 101], [101, 102],
            id="cross-midnight-and-new-session",
        ),
        pytest.param(
            [(datetime(2026, 9, 25, 23, 45, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 26, 0, 15, tzinfo=ANALYSIS_START.tzinfo))],
            [date(2026, 9, 25), date(2026, 9, 26)], [101, 101], [101],
            id="next-date-has-only-carried-session",
        ),
        pytest.param(
            [(datetime(2026, 9, 26, 23, 45, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 27, 0, 15, tzinfo=ANALYSIS_START.tzinfo))],
            [date(2026, 9, 26), date(2026, 9, 27)], [101, 101], [101],
            id="includes-analysis-end-date",
        ),
        pytest.param(
            [(datetime(2026, 9, 27, 23, 45, tzinfo=ANALYSIS_START.tzinfo), datetime(2026, 9, 28, 0, 15, tzinfo=ANALYSIS_START.tzinfo))],
            [date(2026, 9, 27)], [101], [], id="excludes-date-after-analysis-end",
        ),
    ],
)
def test_generate_and_save_user_analysis_period_groups_dates_and_maps_missions_once(
    analysis_period_mocks, session_time_ranges, expected_dates,
    expected_mission_sessions, expected_gacha_sessions,
):
    mocks = analysis_period_mocks
    mocks.sessions.return_value = [
        (session_id, {"started_at": started_at, "ended_at": ended_at})
        for session_id, (started_at, ended_at) in enumerate(session_time_ranges, start=101)
    ]
    saved_in_sessions = []
    current_session = None

    def process_stage(**kwargs):
        nonlocal current_session
        current_session = kwargs["session_id"]
        return mocks.stage.return_value

    mocks.stage.side_effect = process_stage
    mocks.save.side_effect = lambda **kwargs: saved_in_sessions.append(current_session)

    generate_and_save_user_analysis_period(**mocks.arguments)

    assert mocks.reward.call_count == len(expected_dates)
    assert [invocation.kwargs["mission_date"] for invocation in mocks.completed_at.call_args_list] == expected_dates
    assert [invocation.kwargs["mission_date"] for invocation in mocks.save.call_args_list] == expected_dates
    assert saved_in_sessions == expected_mission_sessions
    assert [invocation.kwargs["session_id"] for invocation in mocks.gacha.call_args_list] == expected_gacha_sessions
    assert [invocation.kwargs["session_id"] for invocation in mocks.growth.call_args_list] == expected_gacha_sessions
    assert mocks.stage.call_count == len(session_time_ranges)
    for invocation in mocks.completed_at.call_args_list:
        mission_date = invocation.kwargs["mission_date"]
        # Date slices are clipped at midnight; only the confirmed carried session
        # supplies the next date's mission before normal sessions are generated.
        expected_ranges = []
        for started, ended in session_time_ranges:
            day_start = datetime.combine(mission_date, datetime.min.time(), tzinfo=ANALYSIS_START.tzinfo)
            start, end = max(started, day_start), min(ended, day_start + timedelta(days=1))
            if start < end:
                expected_ranges.append((start, end))
                if started.date() != mission_date:
                    break
        assert invocation.kwargs["session_time_ranges"] == expected_ranges
    assert mocks.rng.choice.call_count == 2 * len(expected_gacha_sessions) + len(expected_dates)
    for invocation in mocks.rng.choice.call_args_list:
        candidates = invocation.args[0]
        if not hasattr(candidates[0], "record"):
            continue
        candidate_date = candidates[0].record["started_at"].date()
        assert [candidate.record for candidate in candidates] == [
            record for _, record in mocks.sessions.return_value
            if record["started_at"].date() == candidate_date
        ]

@pytest.mark.parametrize(
    ("completed_at", "expected_session"),
    [(datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), 101),
     (datetime(2026, 9, 25, 10, 59, 59, tzinfo=ANALYSIS_START.tzinfo), 101),
     (datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo), 102),
     (datetime(2026, 9, 25, 11, 59, 59, tzinfo=ANALYSIS_START.tzinfo), 102)],
    ids=["first-start", "before-boundary", "second-start", "before-second-end"],
)
def test_generate_and_save_user_analysis_period_assigns_mission_to_one_session(
    analysis_period_mocks, completed_at, expected_session,
):
    mocks = analysis_period_mocks
    mocks.sessions.return_value = [
        (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (102, {"started_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 12, tzinfo=ANALYSIS_START.tzinfo)}),
    ]
    mocks.completed_at.side_effect = None
    mocks.completed_at.return_value = completed_at
    processed_sessions = []
    def process_stage(**kwargs):
        processed_sessions.append(kwargs["session_id"])
        return mocks.stage.return_value

    mocks.stage.side_effect = process_stage
    mission_sessions = []
    mocks.save.side_effect = lambda **kwargs: mission_sessions.append(processed_sessions[-1])

    generate_and_save_user_analysis_period(**mocks.arguments)

    assert mission_sessions == [expected_session]
    mocks.save.assert_called_once_with(
        connection=mocks.connection, user_id=1, mission_date=date(2026, 9, 25),
        completed_at=completed_at, reward_ticket=1,
    )


@pytest.mark.parametrize("failing_participant", ["sessions", "insert", "recovery", "stage", "growth", "save", "gacha"])
def test_generate_and_save_user_analysis_period_propagates_failure_to_outer_transaction(
    analysis_period_mocks, failing_participant,
):
    mocks = analysis_period_mocks
    mocks.sessions.return_value = [
        (101, {"started_at": datetime(2026, 9, 25, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 25, 11, tzinfo=ANALYSIS_START.tzinfo)}),
        (102, {"started_at": datetime(2026, 9, 26, 10, tzinfo=ANALYSIS_START.tzinfo), "ended_at": datetime(2026, 9, 26, 11, tzinfo=ANALYSIS_START.tzinfo)}),
    ]
    failure = SQLAlchemyError("participant failed")
    getattr(mocks, failing_participant).side_effect = failure

    with pytest.raises(SQLAlchemyError) as raised:
        generate_and_save_user_analysis_period(**mocks.arguments)

    assert raised.value is failure
    mocks.engine.begin.assert_called_once_with()
    mocks.transaction.__exit__.assert_called_once()
    exception_type, exception, traceback = mocks.transaction.__exit__.call_args.args
    assert exception_type is SQLAlchemyError
    assert exception is failure
    assert traceback is not None
    assert mocks.stage.call_count == (0 if failing_participant in ("sessions", "insert", "recovery") else 1)
    assert mocks.growth.call_count == (0 if failing_participant in ("sessions", "insert", "recovery", "stage", "save") else 1)
    assert mocks.save.call_count == (0 if failing_participant in ("sessions", "insert", "recovery", "stage") else 1)
    assert mocks.gacha.call_count == (1 if failing_participant == "gacha" else 0)


@pytest.fixture
def postgres_analysis_period(monkeypatch, saved_postgres_bootstrap_user):
    # Existing orchestration assertions concern the original single ticket pull.
    # The new independent participant is exercised positively in free-owner PG.
    from src.services import free_gacha_service
    monkeypatch.setattr(free_gacha_service, 'should_use_free_gacha', lambda *args: False)
    user = saved_postgres_bootstrap_user
    stage_configs = data_generation_service.fetch_stage_configs_by_id()
    characters = data_generation_service.fetch_character_configs_by_id()
    versions = data_generation_service.fetch_game_versions()
    data_generation_service.generate_and_save_user_bootstrap(
        user=user, analysis_start=ANALYSIS_START,
        stage_configs_by_id=stage_configs, characters_by_id=characters,
        game_versions=versions,
    )
    started_at = ANALYSIS_START + timedelta(hours=12)
    ended_at = started_at + timedelta(minutes=20)
    record = dict(
        user_id=user.user_id, platform=user.platform, started_at=started_at,
        ended_at=ended_at, end_reason="logout",
        game_version_id=select_game_version_id(user.platform, started_at, versions),
    )
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", Mock(return_value=[record.copy()]))
    monkeypatch.setattr("src.generators.stage_attempt_generator.should_generate_crash", Mock(return_value=False))
    monkeypatch.setattr(data_generation_service, "determine_daily_mission_gacha_ticket_reward", Mock(return_value=1))
    monkeypatch.setattr(gacha_service, "determine_gacha_pull_count", Mock(return_value=1))
    return SimpleNamespace(
        user=user, record=record,
        arguments=dict(
            mission_policy_enabled=False,  # Original structural reference; full-policy tests opt in explicitly.
            user_profile=SimpleNamespace(
                user_id=user.user_id, platform=user.platform, player_type=user.player_type,
                login_probability=1.0, random_seed=user.random_seed,
            ),
            start_date=ANALYSIS_START.date(), end_date=ANALYSIS_START.date(),
            stage_configs_by_id=stage_configs,
            required_exp_by_level=data_generation_service.fetch_required_exp_by_level(),
            characters_by_id=characters, game_versions=versions,
        ),
    )


def _fetch_analysis_period_state(connection, user_id):
    state = {"counts": _fetch_user_bootstrap_counts(connection, user_id)}
    for table, order_by in (("users", "user_id"), ("user_characters", "user_character_id"),
                            ("user_resources", "resource_type")):
        state[table] = [dict(row) for row in connection.execute(
            text(f"SELECT * FROM ops.{table} WHERE user_id = :user_id ORDER BY {order_by}"),
            {"user_id": user_id},
        ).mappings()]
    return state


@pytest.mark.parametrize("failing_participant", ["recovery", "stage", "growth", "daily_mission", "gacha"])
def test_generate_and_save_user_analysis_period_rolls_back_saved_activity(
    monkeypatch, postgres_analysis_period, failing_participant,
):
    context = postgres_analysis_period
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    function_name = {
        "recovery": "generate_and_save_daily_stamina_recovery_with_connection",
        "stage": "save_stage_session_records_with_connection",
        "growth": "generate_and_save_daily_growth_action_with_connection",
        "daily_mission": "_finalize_analysis_timeline",
        "gacha": "generate_and_save_gacha_pull_results_with_connection",
    }[failing_participant]
    participant = getattr(data_generation_service, function_name)
    failure = SQLAlchemyError("forced analysis-period failure")
    saved_state = None
    growth_event_id = None
    if failing_participant == "growth":
        monkeypatch.setattr(
            "src.services.growth_action_service.generate_daily_growth_action",
            Mock(side_effect=lambda **kwargs: dict(
                user_character_id=kwargs["user_character_ids"][0],
                growth_type="character_level", power_delta=30,
                gold_cost=min(1, kwargs["current_gold"]),
                growth_material_cost=min(1, kwargs["current_growth_material"]),
                occurred_at=kwargs["occurred_at"],
            )),
        )

    def fail_after_persistence(**kwargs):
        nonlocal saved_state, growth_event_id
        result = participant(**kwargs)
        assert kwargs["connection"].in_transaction()
        if failing_participant == "growth":
            growth_event_id = result
            assert growth_event_id is not None
            assert kwargs["connection"].execute(text("""
                SELECT COUNT(*) FROM ops.growth_events
                WHERE growth_event_id = :growth_event_id
            """), {"growth_event_id": growth_event_id}).scalar_one() == 1
        saved_state = _fetch_analysis_period_state(kwargs["connection"], context.user.user_id)
        assert saved_state["counts"]["sessions"] > before["counts"]["sessions"]
        if failing_participant != "recovery":
            assert saved_state["counts"]["stage_attempts"] > before["counts"]["stage_attempts"]
        if failing_participant in ("daily_mission", "gacha"):
            assert saved_state["counts"]["daily_mission_events"] == 1
        if failing_participant == "gacha":
            assert saved_state["counts"]["gacha_pulls"] == 1
        if failing_participant != "stage" and (failing_participant != "recovery" or result is not None):
            assert saved_state["counts"]["resource_transactions"] > before["counts"]["resource_transactions"]
        raise failure

    monkeypatch.setattr(data_generation_service, function_name, fail_after_persistence)
    with pytest.raises(SQLAlchemyError) as raised:
        generate_and_save_user_analysis_period(**context.arguments)
    assert raised.value is failure
    assert saved_state is not None
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before
        if failing_participant == "growth":
            assert growth_event_id is not None
            assert connection.execute(text("""
                SELECT COUNT(*) FROM ops.growth_events
                WHERE growth_event_id = :growth_event_id
            """), {"growth_event_id": growth_event_id}).scalar_one() == 0


def test_generate_and_save_user_analysis_period_persists_stage_mission_and_gacha(
    monkeypatch, postgres_analysis_period,
):
    context = postgres_analysis_period
    with engine.connect() as connection:
        owned_ids = set(connection.execute(
            text("SELECT character_id FROM ops.user_characters WHERE user_id = :user_id"),
            {"user_id": context.user.user_id},
        ).scalars())
    new_character_id = next(
        character_id for character_id, character in context.arguments["characters_by_id"].items()
        if character_id not in owned_ids and character.is_active
        and character.released_at <= context.record["ended_at"]
    )
    monkeypatch.setattr(gacha_generator, "select_gacha_character_id", Mock(return_value=new_character_id))
    pull_count = gacha_service.determine_gacha_pull_count
    growth_event_ids = []
    growth_participant = data_generation_service.generate_and_save_daily_growth_action_with_connection

    def persist_growth_and_record_id(**kwargs):
        growth_event_id = growth_participant(**kwargs)
        growth_event_ids.append(growth_event_id)
        return growth_event_id

    with (
        patch("src.services.growth_action_service.generate_daily_growth_action",
              side_effect=lambda **kwargs: dict(
                  user_character_id=kwargs["user_character_ids"][0],
                  growth_type="character_level", power_delta=30,
                  gold_cost=min(1, kwargs["current_gold"]),
                  growth_material_cost=min(1, kwargs["current_growth_material"]),
                  occurred_at=kwargs["occurred_at"],
              )) as generate_growth,
        patch.object(data_generation_service, "generate_session_records_for_user",
                     wraps=data_generation_service.generate_session_records_for_user) as sessions,
        patch.object(data_generation_service, "insert_session_records",
                     wraps=data_generation_service.insert_session_records) as insert,
        patch.object(data_generation_service, "prepare_stage_session_with_connection",
                     wraps=data_generation_service.prepare_stage_session_with_connection) as stage,
        patch.object(data_generation_service, "generate_and_save_daily_growth_action_with_connection",
                     wraps=persist_growth_and_record_id) as growth,
        patch.object(analysis_session_timeline_service, "save_completed_daily_mission",
                     wraps=analysis_session_timeline_service.save_completed_daily_mission) as mission,
        patch.object(data_generation_service, "generate_and_save_gacha_pull_results_with_connection",
                     wraps=data_generation_service.generate_and_save_gacha_pull_results_with_connection) as gacha,
    ):
        generate_and_save_user_analysis_period(**context.arguments)

    shared_connection = insert.call_args.args[0]
    shared_rng = sessions.call_args.kwargs["rng"]
    for participant in (stage, growth, mission, gacha):
        participant.assert_called_once()
        assert participant.call_args.kwargs["connection"] is shared_connection
    for participant in (stage, growth, gacha):
        assert participant.call_args.kwargs["rng"] is shared_rng
    # Initial ticket + the mission reward is visible to the actual Gacha service.
    pull_count.assert_called_once_with(gacha_ticket_balance=2,
                                       player_type=context.user.player_type, rng=shared_rng)
    session_id = stage.call_args.kwargs["session_id"]
    insert.assert_called_once()
    assert insert.call_args.args[1] == [context.record]
    assert growth.call_args.kwargs["user_id"] == context.user.user_id
    assert growth.call_args.kwargs["session_id"] == session_id
    assert growth.call_args.kwargs["player_type"] == context.user.player_type
    assert growth.call_args.kwargs["occurred_at"] == context.record["ended_at"]
    generate_growth.assert_called_once()
    assert len(growth_event_ids) == 1
    growth_event_id = growth_event_ids[0]
    assert growth_event_id is not None
    with engine.connect() as connection:
        growth_event = connection.execute(text("""
            SELECT user_id, session_id, occurred_at
            FROM ops.growth_events WHERE growth_event_id = :growth_event_id
        """), {"growth_event_id": growth_event_id}).mappings().one()
        rows = connection.execute(text("""
            SELECT d.completed_at, d.mission_date, d.reward_ticket,
                   g.session_id, g.pulled_at, g.banner_code, g.result_character_id,
                   r.balance AS ticket_balance
            FROM ops.daily_mission_events d
            JOIN ops.gacha_pulls g ON g.user_id = d.user_id
            JOIN ops.user_resources r ON r.user_id = d.user_id AND r.resource_type = 'gacha_ticket'
            WHERE d.user_id = :user_id
        """), {"user_id": context.user.user_id}).mappings().one()
        party_character_ids = set(connection.execute(text("""
            SELECT c.character_id
            FROM ops.stage_party_members p
            JOIN ops.stage_attempts a ON a.stage_attempt_id = p.stage_attempt_id
            JOIN ops.user_characters c ON c.user_character_id = p.user_character_id
            WHERE a.session_id = :session_id
        """), {"session_id": session_id}).scalars())
    assert growth_event["user_id"] == context.user.user_id
    assert growth_event["session_id"] == session_id
    assert growth_event["occurred_at"] == context.record["ended_at"]
    assert context.record["started_at"] <= rows["completed_at"] < context.record["ended_at"]
    assert rows["mission_date"] == context.record["started_at"].date()
    assert rows["reward_ticket"] == 1
    assert rows["ticket_balance"] == 1
    assert rows["session_id"] == session_id
    assert rows["pulled_at"] == context.record["ended_at"]
    assert rows["banner_code"] == "standard"
    assert rows["result_character_id"] == new_character_id
    assert len(party_character_ids) == 3
    assert new_character_id not in party_character_ids


@pytest.mark.parametrize("current_stamina, expected_recovery", [(0, 20), (235, 5), (240, 0)])
def test_daily_stamina_recovery_persists_trigger_balance_and_rolls_back(
    postgres_analysis_period, current_stamina, expected_recovery,
):
    context = postgres_analysis_period
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)

    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            existing_balance = connection.execute(text("""
                SELECT balance FROM ops.user_resources
                WHERE user_id = :user_id AND resource_type = 'stamina'
            """), {"user_id": context.user.user_id}).scalar_one()
            if existing_balance != current_stamina:
                connection.execute(text("""
                    INSERT INTO ops.resource_transactions (
                        user_id, resource_type, amount_delta, transaction_type, occurred_at
                    ) VALUES (:user_id, 'stamina', :delta, 'admin_adjustment', :occurred_at)
                """), {
                    "user_id": context.user.user_id, "delta": current_stamina - existing_balance,
                    "occurred_at": ANALYSIS_START,
                })
            session_id = session_service.insert_session_records(
                connection=connection, session_records=[context.record],
            )[0]

            recovery_id = data_generation_service.generate_and_save_daily_stamina_recovery_with_connection(
                connection=connection, user_id=context.user.user_id, session_id=session_id,
                occurred_at=context.record["started_at"],
            )

            saved_recoveries = connection.execute(text("""
                SELECT resource_transaction_id, resource_type, amount_delta, balance_after,
                       transaction_type, reference_type, reference_id, occurred_at
                FROM ops.resource_transactions
                WHERE user_id = :user_id AND session_id = :session_id
            """), {"user_id": context.user.user_id, "session_id": session_id}).mappings().all()
            if expected_recovery:
                assert [dict(row) for row in saved_recoveries] == [{
                    "resource_transaction_id": recovery_id, "resource_type": "stamina",
                    "amount_delta": expected_recovery,
                    "balance_after": current_stamina + expected_recovery,
                    "transaction_type": "daily_recovery", "reference_type": None,
                    "reference_id": None, "occurred_at": context.record["started_at"],
                }]
                assert isinstance(recovery_id, int)
            else:
                assert recovery_id is None
                assert saved_recoveries == []
            assert connection.execute(text("""
                SELECT balance FROM ops.user_resources
                WHERE user_id = :user_id AND resource_type = 'stamina'
            """), {"user_id": context.user.user_id}).scalar_one() == current_stamina + expected_recovery
            assert connection.in_transaction()
        finally:
            transaction.rollback()

    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before


@pytest.fixture
def postgres_crash_period(monkeypatch, postgres_analysis_period):
    from src.generators import stage_attempt_generator
    context = postgres_analysis_period
    # Existing behavior tests use a negative CS decision; positive paths are tested below.
    fetch_rule = data_generation_service.fetch_crash_incident_rule

    def rule_without_cs(connection, incident_code):
        rule = fetch_rule(connection, incident_code)
        return {**rule, "parameter_config": {
            **rule["parameter_config"], "cs_ticket_probability": 0.0,
        }}

    monkeypatch.setattr(data_generation_service, "fetch_crash_incident_rule", rule_without_cs)
    start = context.record["started_at"]
    with engine.connect() as connection:
        owned_ids = set(connection.execute(text(
            "SELECT character_id FROM ops.user_characters WHERE user_id=:uid"
        ), {"uid": context.user.user_id}).scalars())
    new_character_id = next(character_id for character_id, character in context.arguments["characters_by_id"].items()
                            if character_id not in owned_ids and character.is_active and character.released_at <= start)
    monkeypatch.setattr(gacha_generator, "select_gacha_character_id", Mock(return_value=new_character_id))
    records = [context.record.copy(), {**context.record, "started_at": start + timedelta(hours=5),
                                      "ended_at": start + timedelta(hours=6)}]
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", Mock(return_value=records))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_count", Mock(return_value=1))
    monkeypatch.setattr(stage_attempt_generator, "select_stage_id_for_attempt", Mock(return_value=context.user.current_stage_id))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_attempt_duration", Mock(return_value=60))
    monkeypatch.setattr(stage_attempt_generator, "generate_stage_attempt_timing",
        Mock(side_effect=lambda **kwargs: (kwargs["earliest_attempted_at"],
                                          kwargs["earliest_attempted_at"] + timedelta(seconds=60))))
    monkeypatch.setattr(stage_attempt_generator, "determine_stage_battle_result", Mock(return_value="win"))
    monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", Mock(side_effect=[True, False]))
    monkeypatch.setattr(data_generation_service, "select_post_crash_behavior", Mock(return_value="reconnect_within_10_minutes"))
    monkeypatch.setattr(data_generation_service, "generate_reconnection_started_at",
        Mock(side_effect=lambda **kwargs: kwargs["crashed_at"] + timedelta(seconds=60)))
    monkeypatch.setattr(data_generation_service, "determine_session_duration", Mock(return_value=20))
    monkeypatch.setattr(data_generation_service, "generate_daily_mission_completed_at",
        Mock(side_effect=lambda **kwargs: kwargs["session_time_ranges"][0][0] + timedelta(seconds=1)))
    monkeypatch.setattr("src.services.growth_action_service.generate_daily_growth_action",
        Mock(side_effect=lambda **kwargs: dict(user_character_id=kwargs["user_character_ids"][0],
            growth_type="character_level", power_delta=30, gold_cost=1, growth_material_cost=1,
            occurred_at=kwargs["occurred_at"])))
    return context


def _fetch_crash_activity(connection, user_id):
    return [dict(row) for row in connection.execute(text("""
        SELECT c.crash_event_id, c.stage_attempt_id, c.game_version_id, c.crash_code,
               c.occurred_at, c.reconnected_session_id, c.reconnected_at,
               s.session_id, s.started_at, s.ended_at, s.end_reason,
               s.game_version_id AS session_version, a.result, a.ended_at AS attempt_end,
               a.session_id AS attempt_session, r.started_at AS reconnect_start,
               r.ended_at AS reconnect_end
        FROM ops.crash_events c
        JOIN ops.sessions s ON s.session_id = c.session_id
        JOIN ops.stage_attempts a ON a.stage_attempt_id = c.stage_attempt_id
        LEFT JOIN ops.sessions r ON r.session_id = c.reconnected_session_id
        WHERE c.user_id = :user_id ORDER BY c.occurred_at
    """), {"user_id": user_id}).mappings()]


def test_crash_orchestration_commits_valid_sessions_attempts_events_and_balances(postgres_crash_period):
    context = postgres_crash_period
    with engine.connect() as connection:
        before_counts = _fetch_user_bootstrap_counts(connection, context.user.user_id)
    generate_and_save_user_analysis_period(**context.arguments)
    # A new connection observes the committed results, including deferred triggers.
    with engine.connect() as connection:
        crashes = _fetch_crash_activity(connection, context.user.user_id)
        assert len(crashes) == 1
        crash = crashes[0]
        assert crash["end_reason"] == "crash"
        assert crash["result"] == "interrupted"
        assert crash["session_id"] == crash["attempt_session"]
        assert crash["game_version_id"] == crash["session_version"] == context.record["game_version_id"]
        assert crash["occurred_at"] == crash["ended_at"] == crash["attempt_end"]
        assert crash["occurred_at"] == context.record["started_at"] + timedelta(seconds=60)
        assert crash["reconnected_at"] == crash["reconnect_start"] == crash["occurred_at"] + timedelta(seconds=60)
        rule = data_generation_service.fetch_crash_incident_rule(connection, "ios_stage_1_3_crash")
        # This unchanged fixture crashes on Sep 25, before the incident branch.
        assert crash["occurred_at"] < rule["starts_at"]
        assert crash["crash_code"] == "BASELINE_CRASH"
        counts = _fetch_user_bootstrap_counts(connection, context.user.user_id)
        assert counts["sessions"] == before_counts["sessions"] + 2
        assert counts["daily_mission_events"] == 1
        assert counts["gacha_pulls"] == 1
        assert counts["growth_events"] == before_counts["growth_events"] + 1
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.sessions WHERE user_id = :uid AND started_at = :cancelled
        """), {"uid": context.user.user_id, "cancelled": context.record["started_at"] + timedelta(hours=5)}).scalar_one() == 0
        for table, timestamp in [("gacha_pulls", "pulled_at"), ("growth_events", "occurred_at")]:
            rows = connection.execute(text(f"""
                SELECT session_id, {timestamp} AS occurred_at FROM ops.{table}
                WHERE user_id = :uid AND {timestamp} >= :start
            """), {"uid": context.user.user_id, "start": context.record["started_at"]}).mappings().all()
            assert len(rows) == 1
            assert rows[0]["session_id"] == crash["reconnected_session_id"]
            assert rows[0]["occurred_at"] == crash["reconnect_end"]
        completed_at = connection.execute(text("""
            SELECT completed_at FROM ops.daily_mission_events WHERE user_id = :uid
        """), {"uid": context.user.user_id}).scalar_one()
        assert crash["started_at"] <= completed_at < crash["occurred_at"]
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.resource_transactions
            WHERE user_id = :uid AND transaction_type = 'stamina_recovery'
        """), {"uid": context.user.user_id}).scalar_one() <= 1
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.sessions a JOIN ops.sessions b
              ON a.user_id = b.user_id AND a.session_id < b.session_id
             AND a.started_at < b.ended_at AND b.started_at < a.ended_at
            WHERE a.user_id = :uid
        """), {"uid": context.user.user_id}).scalar_one() == 0
        connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


@pytest.mark.parametrize("invalid_kind, message", [
    ("crash-session", "must have end_reason=crash"),
    ("crash-version", "version does not match"),
    ("crash-attempt", "must have result=interrupted"),
    ("party-size", "exactly 3 party members"),
    ("reconnect-time", "cannot start before the crash"),
    ("reconnect-owner", "belongs to another user"),
])
def test_invalid_deferred_constraint_fails_at_commit_and_rolls_back_whole_period(
    monkeypatch, postgres_crash_period, invalid_kind, message, postgres_sample,
):
    from sqlalchemy.exc import DBAPIError
    context = postgres_crash_period
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    real_gacha = data_generation_service.generate_and_save_gacha_pull_results_with_connection
    observed = []
    def corrupt_after_all_participants(**kwargs):
        result = real_gacha(**kwargs)
        connection = kwargs["connection"]
        crash = _fetch_crash_activity(connection, context.user.user_id)[0]
        if invalid_kind == "crash-session":
            query = "UPDATE ops.sessions SET end_reason='logout' WHERE session_id=:id"
            target = crash["session_id"]
        elif invalid_kind == "crash-version":
            query = "UPDATE ops.crash_events SET game_version_id=CASE WHEN game_version_id=1 THEN 2 ELSE 1 END WHERE crash_event_id=:id"
            target = crash["crash_event_id"]
        elif invalid_kind == "crash-attempt":
            query = "UPDATE ops.stage_attempts SET result='loss' WHERE stage_attempt_id=:id"
            target = crash["stage_attempt_id"]
        elif invalid_kind == "reconnect-time":
            query = "UPDATE ops.sessions SET started_at=:bad_start WHERE session_id=:id"
            target = crash["reconnected_session_id"]
        elif invalid_kind == "reconnect-owner":
            other_session_id = connection.execute(text(
                "SELECT session_id FROM ops.sessions WHERE user_id=:uid ORDER BY session_id LIMIT 1"
            ), {"uid": postgres_sample[0]}).scalar_one()
            query = "UPDATE ops.crash_events SET reconnected_session_id=:other_id WHERE crash_event_id=:id"
            target = crash["crash_event_id"]
        else:
            query = "DELETE FROM ops.stage_party_members WHERE stage_attempt_id=:id AND slot_number=3"
            target = crash["stage_attempt_id"]
        connection.execute(text(query), {"id": target,
            "bad_start": crash["occurred_at"] - timedelta(seconds=1),
            "other_id": other_session_id if invalid_kind == "reconnect-owner" else None})
        observed.append(connection.in_transaction())
        return result
    monkeypatch.setattr(data_generation_service, "generate_and_save_gacha_pull_results_with_connection", corrupt_after_all_participants)
    with pytest.raises(DBAPIError, match=message):
        generate_and_save_user_analysis_period(**context.arguments)
    assert observed == [True]  # Mutation succeeded; only engine.begin() commit rejected it.
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before
        assert _fetch_crash_activity(connection, context.user.user_id) == []


def test_error_after_crash_insert_rolls_back_crash_session_and_resources(monkeypatch, postgres_crash_period):
    context = postgres_crash_period
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    observed = []
    def fail_reconnection_link(**kwargs):
        observed.extend(_fetch_crash_activity(kwargs["connection"], context.user.user_id))
        raise SQLAlchemyError("link failed after crash insert")
    monkeypatch.setattr(data_generation_service, "update_crash_event_reconnection", fail_reconnection_link)
    with pytest.raises(SQLAlchemyError, match="link failed"):
        generate_and_save_user_analysis_period(**context.arguments)
    assert len(observed) == 1
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before
        assert _fetch_crash_activity(connection, context.user.user_id) == []


def test_analysis_period_is_reproducible_with_real_sql_and_rolled_back_replays(monkeypatch, postgres_analysis_period):
    from contextlib import contextmanager
    context = postgres_analysis_period
    snapshots = []
    @contextmanager
    def replay_transaction():
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                yield connection
                connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                snapshot = {}
                queries = {
                    "attempts": """SELECT a.stage_id, a.attempted_at, a.ended_at, a.result,
                        a.user_power_snapshot, a.attempt_number, a.stamina_spent
                        FROM ops.stage_attempts a JOIN ops.sessions s ON s.session_id=a.session_id
                        WHERE s.user_id=:uid AND s.started_at>=:start ORDER BY a.attempted_at""",
                    "party": """SELECT a.attempted_at, p.slot_number, c.character_id, p.character_power_snapshot
                        FROM ops.stage_party_members p JOIN ops.stage_attempts a ON a.stage_attempt_id=p.stage_attempt_id
                        JOIN ops.sessions s ON s.session_id=a.session_id
                        JOIN ops.user_characters c ON c.user_character_id=p.user_character_id
                        WHERE s.user_id=:uid AND s.started_at>=:start ORDER BY a.attempted_at, p.slot_number""",
                    "mission": "SELECT mission_date, completed_at, reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid ORDER BY mission_date",
                    "gacha": "SELECT pulled_at, banner_code, result_character_id, is_duplicate FROM ops.gacha_pulls WHERE user_id=:uid ORDER BY pulled_at",
                    "growth": "SELECT growth_type, power_before, power_after, occurred_at FROM ops.growth_events WHERE user_id=:uid AND occurred_at>=:start ORDER BY occurred_at",
                    "balances": "SELECT resource_type, balance FROM ops.user_resources WHERE user_id=:uid ORDER BY resource_type",
                    "progress": "SELECT current_stage_id, account_level, account_exp_total, current_power FROM ops.users WHERE user_id=:uid",
                }
                for key, query in queries.items():
                    snapshot[key] = [tuple(row) for row in connection.execute(text(query),
                        {"uid": context.user.user_id, "start": context.record["started_at"]})]
                snapshots.append(snapshot)
            finally:
                transaction.rollback()
    replay_engine = SimpleNamespace(begin=replay_transaction)
    monkeypatch.setattr(data_generation_service, "engine", replay_engine)
    generate_and_save_user_analysis_period(**context.arguments)
    generate_and_save_user_analysis_period(**context.arguments)
    assert len(snapshots) == 2
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["attempts"]
    assert snapshots[0]["mission"]
    assert snapshots[0]["gacha"]


@pytest.fixture
def stored_crash_cs_probability(monkeypatch, postgres_crash_period):
    import json
    from src.repositories.incident_repository import fetch_crash_incident_rule
    with engine.connect() as connection:
        original = fetch_crash_incident_rule(connection, "ios_stage_1_3_crash")["parameter_config"]

    def configure(probability):
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE simulation.incident_rules
                SET parameter_config=jsonb_set(parameter_config, '{cs_ticket_probability}', CAST(:value AS jsonb))
                WHERE incident_code='ios_stage_1_3_crash'
            """), {"value": json.dumps(probability)})
        # Use the real SELECT, replacing the old behavior fixture's negative decision.
        monkeypatch.setattr(data_generation_service, "fetch_crash_incident_rule", fetch_crash_incident_rule)

    try:
        yield configure
    finally:
        with engine.begin() as connection:
            connection.execute(text("""
                UPDATE simulation.incident_rules SET parameter_config=CAST(:config AS jsonb)
                WHERE incident_code='ios_stage_1_3_crash'
            """), {"config": json.dumps(original)})


@pytest.mark.parametrize("probability, ticket_count", [(0.0, 0), (1.0, 1)])
def test_postgres_analysis_crash_cs_commits_once_for_actual_first_crash(
    monkeypatch, postgres_crash_period, stored_crash_cs_probability, probability, ticket_count,
):
    from src.services import cs_service
    from src.generators import stage_attempt_generator
    context = postgres_crash_period
    stored_crash_cs_probability(probability)
    monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", Mock(side_effect=[True, True, False]))
    decision = Mock(wraps=cs_service.should_generate_crash_cs_ticket)
    monkeypatch.setattr(cs_service, "should_generate_crash_cs_ticket", decision)
    with engine.connect() as connection:
        before = _fetch_user_bootstrap_counts(connection, context.user.user_id)
    generate_and_save_user_analysis_period(**context.arguments)
    decision.assert_called_once()
    assert decision.call_args.kwargs["cs_ticket_probability"] == probability
    with engine.connect() as connection:
        crashes = _fetch_crash_activity(connection, context.user.user_id)
        assert len(crashes) == 2
        assert all(crash["reconnected_session_id"] is not None for crash in crashes)
        tickets = connection.execute(text("""
            SELECT t.*, c.occurred_at, a.stage_id AS crashed_stage_id
            FROM ops.cs_tickets t
            JOIN ops.crash_events c ON c.crash_event_id=t.related_crash_event_id
            JOIN ops.stage_attempts a ON a.stage_attempt_id=c.stage_attempt_id
            WHERE t.user_id=:uid
        """), {"uid": context.user.user_id}).mappings().all()
        assert len(tickets) == ticket_count
        assert connection.execute(text("SELECT COUNT(*) FROM ops.cs_tickets WHERE user_id=:uid"),
                                  {"uid": context.user.user_id}).scalar_one() == ticket_count
        if ticket_count:
            ticket = tickets[0]
            assert ticket["related_crash_event_id"] == crashes[0]["crash_event_id"]
            assert ticket["related_stage_id"] == ticket["crashed_stage_id"]
            assert ticket["category"] == "crash" and ticket["status"] == "open"
            assert ticket["subject"].strip() and ticket["content"].strip()
            assert ticket["related_payment_id"] is None
            assert 60 <= (ticket["created_at"] - ticket["occurred_at"]).total_seconds() <= 86400
        after = _fetch_user_bootstrap_counts(connection, context.user.user_id)
        assert after["sessions"] == before["sessions"] + 3
        assert after["gacha_pulls"] == 1
        assert after["growth_events"] == before["growth_events"] + 1
        assert after["daily_mission_events"] == 1


def test_postgres_cs_insert_constraint_error_rolls_back_entire_user_period(
    monkeypatch, postgres_crash_period,
):
    from sqlalchemy.exc import IntegrityError
    from src.generators import stage_attempt_generator
    from src.repositories.cs_repository import insert_crash_cs_ticket
    context = postgres_crash_period
    first = context.record.copy()
    second = {**first, "started_at": first["started_at"] + timedelta(days=1),
              "ended_at": first["ended_at"] + timedelta(days=1)}
    context.arguments["end_date"] = second["started_at"].date()
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", Mock(
        side_effect=lambda **kwargs: [row.copy() for row in (first, second)
                                     if row["started_at"].date() == kwargs["start_date"]],
    ))
    monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", Mock(side_effect=[False, True]))
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    observed = []

    def failing_cs_insert(**kwargs):
        # CS participant 경계에 실제 CHECK 위반을 주입한다. DB에 저장된 Crash
        # 시각과 Stage를 사용해 생성 로직과 독립적으로 전체 rollback을 검증한다.
        connection = kwargs["connection"]
        crash = connection.execute(text("""
            SELECT c.occurred_at, a.stage_id FROM ops.crash_events c
            JOIN ops.stage_attempts a ON a.stage_attempt_id=c.stage_attempt_id
            WHERE c.crash_event_id=:id
        """), {"id": kwargs["crash_event_id"]}).mappings().one()
        observed.append(_fetch_analysis_period_state(connection, context.user.user_id))
        assert len(_fetch_crash_activity(connection, context.user.user_id)) == 1
        record = dict(user_id=context.user.user_id, created_at=crash["occurred_at"] + timedelta(seconds=60),
                      category="crash", status="open", subject="   ", content="forced invalid subject",
                      related_stage_id=crash["stage_id"], related_payment_id=None,
                      related_crash_event_id=kwargs["crash_event_id"])
        return insert_crash_cs_ticket(connection, record)

    monkeypatch.setattr(data_generation_service, "generate_and_save_crash_cs_ticket_with_connection", failing_cs_insert)
    with pytest.raises(IntegrityError) as error:
        generate_and_save_user_analysis_period(**context.arguments)
    assert error.value.orig.diag.constraint_name == "ck_cs_tickets_subject"
    assert len(observed) == 1
    assert observed[0]["counts"]["sessions"] > before["counts"]["sessions"]
    assert observed[0]["counts"]["stage_attempts"] > before["counts"]["stage_attempts"]
    assert observed[0]["counts"]["stage_party_members"] > before["counts"]["stage_party_members"]
    for table in ("growth_events", "gacha_pulls", "daily_mission_events", "resource_transactions"):
        assert observed[0]["counts"][table] > before["counts"][table]
    assert observed[0]["users"] != before["users"]
    assert observed[0]["user_characters"] != before["user_characters"]
    assert observed[0]["user_resources"] != before["user_resources"]
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before
        assert _fetch_crash_activity(connection, context.user.user_id) == []
        assert connection.execute(text("SELECT COUNT(*) FROM ops.cs_tickets WHERE user_id=:uid"),
                                  {"uid": context.user.user_id}).scalar_one() == 0


@pytest.mark.parametrize("payer", ["non_payer", "low", "middle", "high"])
def test_postgres_analysis_initializes_payment_target_from_real_profile_once(
    monkeypatch, postgres_analysis_period, payer,
):
    context = postgres_analysis_period
    # 이 테스트는 목표 초기화만 검증하며 실제 결제 통합은 별도 7일 테스트가 담당한다.
    monkeypatch.setattr(data_generation_service, "generate_payment_times_for_session", Mock(return_value=[]))
    with engine.begin() as connection:
        connection.execute(text("UPDATE simulation.user_profiles SET payer_profile=:payer WHERE user_id=:uid"),
                           dict(payer=payer, uid=context.user.user_id))
    arguments = {**context.arguments, "end_date": context.arguments["start_date"] + timedelta(days=6)}
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", Mock(
        side_effect=lambda **kwargs: [context.record.copy()]
        if kwargs["start_date"] == context.arguments["start_date"] else [],
    ))
    with patch.object(data_generation_service, "fetch_user_payer_profile_with_connection",
                      wraps=data_generation_service.fetch_user_payer_profile_with_connection) as profile, \
         patch.object(data_generation_service, "determine_period_payment_budget",
                      wraps=data_generation_service.determine_period_payment_budget) as count, \
         patch.object(data_generation_service, "_run_daily_analysis_sessions",
                      wraps=data_generation_service._run_daily_analysis_sessions) as daily:
        generate_and_save_user_analysis_period(**arguments)
    profile.assert_called_once()
    assert profile.call_args.kwargs["user_id"] == context.user.user_id
    context_arg, state = daily.call_args.args[:2]
    assert profile.call_args.kwargs["connection"] is context_arg.connection
    count.assert_called_once_with(payer_profile=payer, day_count=7, rng=context_arg.rng)
    expected_rng = random.Random(context.user.random_seed)
    expected = determine_seven_day_payment_count(payer, expected_rng)
    assert state.payer_profile == payer
    assert state.target_payment_count == state.remaining_payment_count == expected
    assert state.actual_payment_count == 0
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  {"uid": context.user.user_id}).scalar_one() == 0
        assert connection.execute(text("""
            SELECT COUNT(*) FROM ops.resource_transactions
            WHERE user_id=:uid AND transaction_type='payment_grant'
        """), {"uid": context.user.user_id}).scalar_one() == 0


def test_postgres_payment_target_initialization_preserves_full_user_rollback(
    monkeypatch, postgres_analysis_period,
):
    context = postgres_analysis_period
    with engine.begin() as connection:
        connection.execute(text("UPDATE simulation.user_profiles SET payer_profile='high' WHERE user_id=:uid"),
                           {"uid": context.user.user_id})
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    arguments = {**context.arguments, "end_date": context.arguments["start_date"] + timedelta(days=6)}
    stage = data_generation_service.save_stage_session_records_with_connection
    observed = []

    def fail_after_real_stage(**kwargs):
        stage(**kwargs)
        observed.append(_fetch_analysis_period_state(kwargs["connection"], context.user.user_id))
        raise RuntimeError("failure after payment target initialization and stage writes")

    monkeypatch.setattr(data_generation_service, "save_stage_session_records_with_connection", fail_after_real_stage)
    with patch.object(data_generation_service, "determine_period_payment_budget",
                      wraps=data_generation_service.determine_period_payment_budget) as count:
        with pytest.raises(RuntimeError, match="after payment target initialization"):
            generate_and_save_user_analysis_period(**arguments)
    count.assert_called_once()
    assert observed[0]["counts"]["sessions"] > before["counts"]["sessions"]
    assert observed[0]["counts"]["stage_attempts"] > before["counts"]["stage_attempts"]
    assert observed[0]["counts"]["resource_transactions"] > before["counts"]["resource_transactions"]
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before


def test_postgres_missing_payer_profile_fails_before_activity(
    monkeypatch, postgres_analysis_period,
):
    from sqlalchemy.exc import NoResultFound

    context = postgres_analysis_period
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM simulation.user_profiles WHERE user_id=:uid"),
                           {"uid": context.user.user_id})
    with engine.connect() as connection:
        before = _fetch_analysis_period_state(connection, context.user.user_id)
    daily = Mock(wraps=data_generation_service.generate_session_records_for_user)
    monkeypatch.setattr(data_generation_service, "generate_session_records_for_user", daily)
    with pytest.raises(NoResultFound):
        generate_and_save_user_analysis_period(**context.arguments)
    daily.assert_not_called()
    with engine.connect() as connection:
        assert _fetch_analysis_period_state(connection, context.user.user_id) == before
