import copy
import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call

import pytest

from analysis_owner_timeline_support import stub_owner_timeline

from src.services import data_generation_service as service
from src.generators.payment_generator import determine_seven_day_payment_count
from src.generation_config import GAME_TIMEZONE, SESSION_DURATION_RANGES, SESSION_TIME_WINDOWS
from src.models.session_models import GameVersion, SessionUserProfile
from src.models.payment_models import PreparedPaymentRecord
from src.models.analysis_session_timeline_models import SavedTimelinePayment
from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.generation_config import PAYMENT_SESSION_PROBABILITIES, PAYMENT_SESSION_COUNT_WEIGHTS

DAY = date(2026, 9, 30)
RANDOM_CLASS = random.Random


def at(day=DAY, hour=10, minute=0, second=0):
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=GAME_TIMEZONE)


def record(start, minutes=60):
    return dict(user_id=1, platform="ios", game_version_id=2, started_at=start,
                ended_at=start + timedelta(minutes=minutes), end_reason="logout")


def stage_result(start, crash_after=None):
    attempts = [] if crash_after is None else [dict(
        stage_id=3, result="interrupted", attempted_at=start,
        ended_at=start + timedelta(seconds=crash_after), stamina_spent=0,
    )]
    return SimpleNamespace(
        stage_attempt_records=attempts, crash_attempt_index=None if crash_after is None else 0,
        stage_reward_records=[], growth_retry_records=[],
        updated_player_state=SimpleNamespace(current_stage_id=3, cleared_stage_ids=[]),
    )


@pytest.fixture
def orchestration(monkeypatch):
    from analysis_owner_timeline_support import prepare_empty_general_login
    monkeypatch.setattr(service, 'prepare_general_login_decision_with_connection', prepare_empty_general_login)
    setup = SimpleNamespace(records=[], crashes={}, behaviors=[], inserted=[],
                            crash_links=[], stage_results=[], gap=60)
    setup.connection = MagicMock()
    setup.engine = MagicMock()
    transaction = setup.engine.begin.return_value
    transaction.__enter__.return_value = setup.connection
    transaction.__exit__.return_value = False
    setup.transaction = transaction
    setup.rng_factory = Mock(side_effect=RANDOM_CLASS)
    setup.rule = dict(parameter_config=dict(
        cs_ticket_probability=.25,
        post_crash_behavior={"reconnect_within_10_minutes": .55,
                             "stop_playing_same_day": .30, "skip_next_day": .15},
        next_day_login_penalty_pp={"reconnected": 5, "stopped_same_day": 12},
    ))
    setup.difficulty_rule = dict(
        starts_at=at(date(2026, 9, 27), 0), ends_at=None, target_stage_id=4,
        target_platform=None, target_version_id=None,
        parameter_config={"recommended_power_multiplier": 1.2},
    )
    setup.incident = Mock(side_effect=lambda connection, code:
                          setup.rule if code == "ios_stage_1_3_crash" else setup.difficulty_rule)
    setup.payer = Mock(return_value="non_payer")

    def daily(**kwargs):
        return [copy.deepcopy(row) for row in setup.records
                if row["started_at"].date() == kwargs["start_date"]]

    def insert(connection, rows):
        assert connection is setup.connection
        assert len(rows) == 1
        setup.inserted.append(copy.deepcopy(rows[0]))
        return [100 + len(setup.inserted)]

    def stage(**kwargs):
        index = len(setup.stage_results)
        result = stage_result(kwargs["session_started_at"], setup.crashes.get(index))
        setup.stage_results.append(result)
        return result, 900 + index if result.crash_attempt_index is not None else None

    setup.sessions = Mock(side_effect=daily)
    setup.insert = Mock(side_effect=insert)
    setup.stage = Mock(side_effect=stage)
    setup.recovery = Mock(return_value=None)
    setup.growth = Mock(return_value=None)
    setup.gacha = Mock(return_value=([], [], 0))
    setup.reward = Mock(return_value=1)
    setup.completion = Mock(side_effect=lambda **kwargs: kwargs["session_time_ranges"][0][0] + timedelta(seconds=1))
    setup.mission = Mock(return_value=(1, 2))
    setup.behavior = Mock(side_effect=lambda **kwargs: setup.behaviors.pop(0))
    setup.reconnect = Mock(side_effect=lambda **kwargs: kwargs["crashed_at"] + timedelta(seconds=setup.gap))
    setup.link = Mock()
    setup.duration = Mock(return_value=20)
    setup.cs = Mock(return_value=None)
    setup.payment_times = Mock(return_value=[])
    setup.prepare_payments = Mock(return_value=[])
    def plan_refund(context, state, payment):
        plan = PlannedAnalysisRefund(PreparedRefundRequest(
            user_id=payment.prepared.user_id, payment_id=payment.payment_id,
            refund_source=context.required_refund_source, reason=context.required_refund_source,
            amount_krw=payment.prepared.amount_krw, requested_at=payment.prepared.paid_at,
            review_status="requested", completion_candidate_at=None,
        ), plan_sequence=state.next_refund_plan_sequence, is_required=True)
        state.refund_plans.append(plan)
        state.next_refund_plan_sequence += 1
        return plan
    setup.plan_refund = Mock(side_effect=plan_refund)
    setup.refund_save = Mock(side_effect=lambda **kwargs: 3000 + kwargs["prepared_request"].payment_id)
    def prepare_stage(**kwargs):
        result, crash_id = setup.stage(**kwargs)
        return SimpleNamespace(result=result, crash_event_id=crash_id)
    setup.records_save = Mock(side_effect=lambda **kwargs: kwargs["prepared"])
    def save_timeline(**kwargs):
        for event in kwargs["mission_events"]:
            setup.mission(connection=kwargs["connection"], user_id=event.user_id,
                mission_date=event.mission_date, completed_at=event.completed_at, reward_ticket=event.reward_ticket)
        return SimpleNamespace(payments=(), missions=[SimpleNamespace(planned=event) for event in kwargs["mission_events"]])
    setup.timeline = Mock(side_effect=save_timeline)
    for name, value in {
        "engine": setup.engine, "fetch_crash_incident_rule": setup.incident,
        "fetch_user_payer_profile_with_connection": setup.payer,
        "fetch_user_signup_at": Mock(return_value=at(DAY-timedelta(days=30))),
        "generate_session_records_for_user": setup.sessions, "insert_session_records": setup.insert,
        "prepare_stage_session_with_connection": prepare_stage,
        "save_stage_session_records_with_connection": setup.records_save,
        "save_analysis_session_timeline_with_connection": setup.timeline,
        "generate_payment_times_for_session": setup.payment_times,
        "prepare_payment_records_with_connection": setup.prepare_payments,
        "_plan_required_analysis_refund": setup.plan_refund,
        "save_prepared_refund_request_with_connection": setup.refund_save,
        "generate_and_save_required_refund_cs_ticket_with_connection": Mock(return_value=4001),
        "generate_and_save_daily_stamina_recovery_with_connection": setup.recovery,
        "generate_and_save_daily_growth_action_with_connection": setup.growth,
        "generate_and_save_gacha_pull_results_with_connection": setup.gacha,
        "determine_daily_mission_gacha_ticket_reward": setup.reward,
        "generate_daily_mission_completed_at": setup.completion,
        "select_post_crash_behavior": setup.behavior,
        "generate_reconnection_started_at": setup.reconnect,
        "update_crash_event_reconnection": setup.link,
        "determine_session_duration": setup.duration,
        "generate_and_save_crash_cs_ticket_with_connection": setup.cs,
    }.items():
        monkeypatch.setattr(service, name, value)
    stub_owner_timeline(monkeypatch, service, setup.timeline)
    monkeypatch.setattr(service.random, "Random", setup.rng_factory)
    setup.arguments = dict(
        mission_policy_enabled=False,  # Original Crash/RNG reference.
        user_profile=SessionUserProfile(1, "ios", "normal", .8, 1729),
        start_date=DAY, end_date=DAY + timedelta(days=2),
        stage_configs_by_id={}, required_exp_by_level={}, characters_by_id={},
        game_versions=[GameVersion(2, "ios", "1.2", at(DAY - timedelta(days=10)), None)],
    )
    setup.run = lambda: service.generate_and_save_user_analysis_period(**setup.arguments)
    return setup


@pytest.mark.parametrize("behavior, next_probability, execution_count", [
    ("reconnect_within_10_minutes", .75, 2),
    ("stop_playing_same_day", .68, 1),
    ("skip_next_day", 0, 1),
])
def test_crash_cancels_remaining_normal_sessions_and_applies_only_next_day(
    orchestration, behavior, next_probability, execution_count,
):
    setup = orchestration
    setup.records = [record(at()), record(at(hour=20))]
    setup.crashes = {0: 120}
    setup.behaviors = [behavior]
    setup.run()
    assert len(setup.inserted) == execution_count
    assert all(row["started_at"] != at(hour=20) for row in setup.inserted)
    expected_days = [DAY, DAY + timedelta(days=1), DAY + timedelta(days=2)]
    expected_probabilities = [.8, next_probability, .8]
    if next_probability == 0:
        expected_days.pop(1)
        expected_probabilities.pop(1)
    assert [entry.kwargs["start_date"] for entry in setup.sessions.call_args_list] == expected_days
    assert [entry.kwargs["login_probability_override"] for entry in setup.sessions.call_args_list] == pytest.approx(expected_probabilities)
    setup.behavior.assert_called_once_with(
        behavior_probabilities=setup.rule["parameter_config"]["post_crash_behavior"],
        rng=setup.stage.call_args.kwargs["rng"],
    )
    if behavior == "reconnect_within_10_minutes":
        assert setup.inserted[1]["started_at"] == at(minute=3)
        setup.link.assert_called_once_with(connection=setup.connection, crash_event_id=900,
                                          reconnected_session_id=102, reconnected_at=at(minute=3))
        assert setup.growth.call_args.kwargs["session_id"] == 102
        assert setup.gacha.call_args.kwargs["session_id"] == 102
    else:
        setup.link.assert_not_called()
        setup.reconnect.assert_not_called()
        setup.growth.assert_not_called()
        setup.gacha.assert_not_called()
    setup.recovery.assert_called_once()
    setup.mission.assert_called_once()
    assert setup.mission.call_args.kwargs["completed_at"] < at(minute=2)


@pytest.mark.parametrize("last_behavior, probability", [
    ("reconnect_within_10_minutes", .75), ("stop_playing_same_day", .68), ("skip_next_day", 0),
])
def test_consecutive_crashes_use_minimum_probability_without_accumulating(
    orchestration, last_behavior, probability,
):
    setup = orchestration
    setup.records = [record(at()), record(at(hour=20))]
    setup.crashes = {0: 60, 1: 60}
    setup.behaviors = ["reconnect_within_10_minutes", last_behavior]
    setup.run()
    assert setup.behavior.call_count == 2
    assert setup.stage.call_count == (3 if last_behavior == "reconnect_within_10_minutes" else 2)
    assert setup.link.call_count == setup.stage.call_count - 1
    day_calls = {entry.kwargs["start_date"]: entry.kwargs for entry in setup.sessions.call_args_list}
    if probability == 0:
        assert DAY + timedelta(days=1) not in day_calls
    else:
        assert day_calls[DAY + timedelta(days=1)]["login_probability_override"] == pytest.approx(probability)
    assert day_calls[DAY + timedelta(days=2)]["login_probability_override"] == .8
    assert setup.reward.call_count == 1
    assert setup.mission.call_count == 1
    setup.recovery.assert_called_once()


def test_configured_penalties_are_used_instead_of_defaults(orchestration):
    setup = orchestration
    setup.rule["parameter_config"]["next_day_login_penalty_pp"] = {"reconnected": 17, "stopped_same_day": 29}
    setup.records = [record(at())]
    setup.crashes = {0: 60}
    setup.behaviors = ["stop_playing_same_day"]
    setup.run()
    assert setup.sessions.call_args_list[1].kwargs["login_probability_override"] == pytest.approx(.51)


def test_behavior_probabilities_come_from_incident_rule(orchestration, monkeypatch):
    from src.generators.crash_generator import select_post_crash_behavior
    setup = orchestration
    probabilities = {"skip_next_day": 1., "stop_playing_same_day": 0., "reconnect_within_10_minutes": 0.}
    setup.rule["parameter_config"]["post_crash_behavior"] = probabilities
    monkeypatch.setattr(service, "select_post_crash_behavior", select_post_crash_behavior)
    setup.records = [record(at())]
    setup.crashes = {0: 60}
    setup.run()
    assert [entry.kwargs["start_date"] for entry in setup.sessions.call_args_list] == [DAY, DAY + timedelta(days=2)]
    setup.reconnect.assert_not_called()


@pytest.mark.parametrize("gap", [1, 600])
def test_reconnection_uses_duration_rule_version_at_start_and_no_login_draw(orchestration, gap):
    setup = orchestration
    setup.gap = gap
    setup.records = [record(at()), record(at(hour=20))]
    setup.crashes = {0: 60}
    setup.behaviors = ["reconnect_within_10_minutes"]
    release = at(minute=1, second=1)
    setup.arguments["game_versions"] = [
        GameVersion(2, "ios", "1.2", at(DAY - timedelta(days=10)), release),
        GameVersion(4, "ios", "1.3", release, None),
    ]
    setup.run()
    reconnection = setup.inserted[1]
    assert reconnection["game_version_id"] == 4
    assert reconnection["started_at"] - at(minute=1) == timedelta(seconds=gap)
    assert reconnection["ended_at"] - reconnection["started_at"] == timedelta(minutes=20)
    setup.duration.assert_called_once_with(player_type="normal", rng=setup.stage.call_args.kwargs["rng"])
    assert setup.sessions.call_count == 3  # One ordinary login draw per analysis date.
    assert setup.stage.call_args.kwargs["game_version_id"] == 4


@pytest.mark.parametrize("crash_start, crash_after, gap, crash_day", [
    (at(hour=23, minute=50), 300, 600, DAY),
    (at(hour=23, minute=50), 900, 60, DAY + timedelta(days=1)),
])
def test_midnight_crash_and_reconnection_use_actual_dates(
    orchestration, crash_start, crash_after, gap, crash_day,
):
    setup = orchestration
    setup.gap = gap
    setup.records = [record(crash_start, 30), record(at(DAY + timedelta(days=1), 10))]
    setup.crashes = {0: crash_after}
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.run()
    assert setup.inserted[1]["started_at"] == crash_start + timedelta(seconds=crash_after + gap)
    # A crash after midnight cancels the normal candidates for that actual date.
    assert len(setup.inserted) == (3 if crash_day == DAY else 2)
    assert [entry.kwargs["occurred_at"].date() for entry in setup.recovery.call_args_list] == [DAY, DAY + timedelta(days=1)]
    assert [entry.kwargs["mission_date"] for entry in setup.mission.call_args_list] == [DAY, DAY + timedelta(days=1)]
    calls = {entry.kwargs["start_date"]: entry.kwargs for entry in setup.sessions.call_args_list}
    assert calls[crash_day + timedelta(days=1)]["login_probability_override"] == .75
    if crash_day == DAY:
        occupied = calls[DAY + timedelta(days=1)]["existing_session_timings"]
        assert any(start <= setup.inserted[1]["started_at"] and end >= setup.inserted[1]["ended_at"]
                   for start, end, _ in occupied)


def test_final_day_reconnection_is_allowed_without_extending_daily_events(orchestration):
    setup = orchestration
    setup.arguments["end_date"] = DAY
    setup.records = [record(at(hour=23, minute=50), 30)]
    setup.crashes = {0: 590}
    setup.gap = 60
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.run()
    assert len(setup.inserted) == 2
    assert setup.inserted[1]["started_at"].date() == DAY + timedelta(days=1)
    setup.sessions.assert_called_once()
    setup.link.assert_called_once()
    assert setup.stage.call_count == 2
    assert setup.recovery.call_count == 2
    setup.growth.assert_not_called()
    setup.gacha.assert_not_called()
    setup.mission.assert_called_once()
    assert setup.mission.call_args.kwargs["mission_date"] == DAY


def test_events_planned_after_crash_are_moved_only_to_reconnection(orchestration):
    setup = orchestration
    setup.records = [record(at()), record(at(hour=20))]
    setup.crashes = {0: 60}
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.completion.side_effect = lambda **kwargs: kwargs["session_time_ranges"][0][0] + timedelta(minutes=5)
    setup.run()
    assert setup.completion.call_count == 2
    setup.reward.assert_called_once()
    assert setup.mission.call_args.kwargs["completed_at"] == at(minute=7)
    assert setup.growth.call_args.kwargs["session_id"] == 102
    assert setup.gacha.call_args.kwargs["session_id"] == 102
    assert all(entry.kwargs["session_id"] != 101 for mock in [setup.growth, setup.gacha] for entry in mock.call_args_list)


def test_pending_mission_after_stop_is_not_saved(orchestration):
    setup = orchestration
    setup.records = [record(at()), record(at(hour=20))]
    setup.crashes = {0: 60}
    setup.behaviors = ["stop_playing_same_day"]
    setup.completion.side_effect = lambda **kwargs: kwargs["session_time_ranges"][-1][0] + timedelta(minutes=5)
    setup.run()
    setup.mission.assert_not_called()
    setup.growth.assert_not_called()
    setup.gacha.assert_not_called()
    assert len(setup.inserted) == 1


def test_already_processed_events_are_not_drawn_or_saved_again(orchestration):
    setup = orchestration
    setup.records = [record(at()), record(at(hour=20)), record(at(hour=22))]
    setup.crashes = {1: 60}
    setup.behaviors = ["reconnect_within_10_minutes"]
    rng = RANDOM_CLASS(1729)
    rng.choice = Mock(side_effect=lambda candidates: candidates[0])
    setup.rng_factory.side_effect = lambda seed: rng
    setup.run()
    assert len(setup.inserted) == 3
    setup.reward.assert_called_once()
    setup.mission.assert_called_once()
    setup.growth.assert_called_once()
    setup.gacha.assert_called_once()
    assert setup.mission.call_args.kwargs["completed_at"] == at(second=1)
    for mock in [setup.growth, setup.gacha]:
        assert mock.call_args.kwargs["session_id"] == 101


@pytest.mark.parametrize("problem, message", [
    ("overlap", "before previously executed"),
    ("negative-duration", "positive duration"),
    ("extra-id", "exactly one session ID"),
    ("crash-index-without-event", "present together"),
    ("out-of-time-attempt", "outside actual session"),
])
def test_invalid_execution_rolls_back_outer_transaction(orchestration, problem, message):
    setup = orchestration
    setup.records = [record(at())]
    if problem == "overlap":
        setup.records.append(record(at(minute=30)))
    elif problem == "negative-duration":
        setup.records[0]["ended_at"] = at()
    elif problem == "extra-id":
        setup.insert.side_effect = None
        setup.insert.return_value = [101, 102]
    else:
        result = stage_result(at(), 60)
        if problem == "out-of-time-attempt":
            result.crash_attempt_index = None
            result.stage_attempt_records[0]["ended_at"] = at(hour=12)
        setup.stage.side_effect = None
        setup.stage.return_value = (result, None)
    with pytest.raises(RuntimeError, match=message):
        setup.run()
    setup.engine.begin.assert_called_once()
    args = setup.transaction.__exit__.call_args.args
    assert args[0] is RuntimeError
    assert args[2] is not None
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


@pytest.mark.parametrize("gap", [0, 601])
def test_reconnection_rejects_invalid_delay(orchestration, gap):
    setup = orchestration
    setup.records = [record(at())]
    setup.crashes = {0: 60}
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.gap = gap
    with pytest.raises(RuntimeError, match="1 to 600"):
        setup.run()
    assert len(setup.inserted) == 1
    setup.link.assert_not_called()


def test_reproducibility_and_all_participants_share_one_rng_and_transaction(orchestration):
    setup = orchestration
    setup.records = [record(at())]
    setup.crashes = {0: 60}
    def run_and_snapshot():
        setup.behaviors = ["reconnect_within_10_minutes"]
        setup.inserted.clear()
        setup.stage_results.clear()
        setup.run()
        return copy.deepcopy(setup.inserted), copy.deepcopy(setup.mission.call_args.kwargs["completed_at"])
    first = run_and_snapshot()
    rng = setup.stage.call_args.kwargs["rng"]
    setup.rng_factory.assert_called_once_with(1729)
    setup.engine.begin.assert_called_once_with()
    assert setup.incident.call_args_list == [
        call(setup.connection, "ios_stage_1_3_crash"),
        call(setup.connection, "stage_1_4_difficulty_spike"),
        call(setup.connection, "adena_balance_issue"),
    ]
    assert setup.stage.call_args.kwargs["difficulty_incident_rule"] is setup.difficulty_rule
    for mock in [setup.sessions, setup.stage, setup.growth, setup.gacha, setup.reward,
                 setup.completion, setup.behavior, setup.reconnect, setup.duration, setup.cs]:
        for invocation in mock.call_args_list:
            assert invocation.kwargs["rng"] is rng
    for mock in [setup.stage, setup.growth, setup.gacha, setup.mission, setup.recovery, setup.link, setup.cs]:
        for invocation in mock.call_args_list:
            assert invocation.kwargs["connection"] is setup.connection
    assert first == run_and_snapshot()
    assert setup.rng_factory.call_count == 2
    assert setup.engine.begin.call_count == 2
    setup.connection.begin.assert_not_called()
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


def test_crash_in_midnight_reconnection_cancels_new_day_and_skips_its_next_day(orchestration):
    setup = orchestration
    setup.arguments["end_date"] = DAY + timedelta(days=3)
    setup.records = [record(at(hour=23, minute=50), 30), record(at(DAY + timedelta(days=1), 10))]
    setup.crashes = {0: 590, 1: 60}
    setup.behaviors = ["reconnect_within_10_minutes", "skip_next_day"]
    setup.run()
    assert len(setup.inserted) == 2
    assert setup.inserted[1]["started_at"] == at(DAY + timedelta(days=1), 0, 0, 50)
    day_calls = {entry.kwargs["start_date"]: entry.kwargs for entry in setup.sessions.call_args_list}
    assert day_calls[DAY + timedelta(days=1)]["login_probability_override"] == .75
    assert DAY + timedelta(days=2) not in day_calls
    assert day_calls[DAY + timedelta(days=3)]["login_probability_override"] == .8
    assert [entry.kwargs["occurred_at"].date() for entry in setup.recovery.call_args_list] == [DAY, DAY + timedelta(days=1)]
    setup.growth.assert_not_called()
    setup.gacha.assert_not_called()
    assert [entry.kwargs["mission_date"] for entry in setup.mission.call_args_list] == [DAY, DAY + timedelta(days=1)]


def test_outside_period_reconnection_can_crash_and_reconnect_again(orchestration):
    setup = orchestration
    setup.arguments["end_date"] = DAY
    setup.records = [record(at(hour=23, minute=50), 30)]
    setup.crashes = {0: 590, 1: 60}
    setup.behaviors = ["reconnect_within_10_minutes"] * 2
    setup.run()
    assert setup.stage.call_count == 3
    assert setup.link.call_count == 2
    setup.sessions.assert_called_once()
    assert setup.inserted[2]["started_at"] - setup.stage_results[1].stage_attempt_records[-1]["ended_at"] == timedelta(seconds=60)
    assert setup.recovery.call_count == 2
    setup.mission.assert_called_once()
    setup.reward.assert_called_once()
    setup.growth.assert_not_called()
    setup.gacha.assert_not_called()


@pytest.mark.parametrize("configuration, message", [
    ({"post_crash_behavior": {"reconnect_within_10_minutes": .6,
                              "stop_playing_same_day": .3, "skip_next_day": .2}}, "sum to 1"),
    ({"post_crash_behavior": {"reconnect_within_10_minutes": 1.1,
                              "stop_playing_same_day": 0., "skip_next_day": -.1}}, "between 0 and 1"),
    ({"next_day_login_penalty_pp": {"reconnected": True, "stopped_same_day": 12}}, "non-negative integers"),
])
def test_invalid_incident_configuration_rejects_before_session_insert(orchestration, configuration, message):
    setup = orchestration
    setup.rule["parameter_config"].update(configuration)
    with pytest.raises(ValueError, match=message):
        setup.run()
    setup.insert.assert_not_called()
    setup.sessions.assert_not_called()
    assert setup.transaction.__exit__.call_args.args[0] is ValueError


def test_invalid_date_range_does_not_open_transaction_or_create_rng(orchestration):
    setup = orchestration
    setup.arguments["end_date"] = DAY - timedelta(days=1)
    with pytest.raises(ValueError, match="start_date"):
        setup.run()
    setup.engine.begin.assert_not_called()
    setup.rng_factory.assert_not_called()


def test_actual_daily_generator_is_called_once_for_login_but_not_reconnection(orchestration, monkeypatch):
    from src.generators import session_generator
    setup = orchestration
    setup.arguments["end_date"] = DAY
    # Even an endpoint fixture now obeys rule9's 98% limit; use a controlled
    # positive seed to exercise the real Session/reconnection path.
    setup.arguments["user_profile"] = SessionUserProfile(1, "ios", "normal", 1., 42)
    monkeypatch.setattr(service, "generate_session_records_for_user", session_generator.generate_session_records_for_user)
    login = Mock(wraps=session_generator.should_login)
    monkeypatch.setattr(session_generator, "should_login", login)
    monkeypatch.setattr(session_generator, "determine_session_count", Mock(return_value=1))
    monkeypatch.setattr(session_generator, "generate_session_timing", Mock(return_value=(at(), at(hour=11), 60)))
    setup.crashes = {0: 60}
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.run()
    login.assert_called_once_with(.98, setup.stage.call_args.kwargs["rng"])
    assert setup.stage.call_count == 2
    assert len(setup.inserted) == 2


@pytest.mark.parametrize("ticket_id", [None, 7001])
@pytest.mark.parametrize("probability", [0.0, 1.0, .73])
def test_cs_is_checked_only_at_first_crash_even_after_negative_decision(
    orchestration, ticket_id, probability,
):
    setup = orchestration
    setup.rule["parameter_config"]["cs_ticket_probability"] = probability
    setup.cs.return_value = ticket_id
    setup.records = [record(at()), record(at(DAY + timedelta(days=1)))]
    setup.crashes = {0: 60, 1: 120, 2: 60}
    setup.behaviors = ["reconnect_within_10_minutes", "stop_playing_same_day", "stop_playing_same_day"]
    setup.run()
    setup.cs.assert_called_once()
    arguments = setup.cs.call_args.kwargs
    assert arguments["user_id"] == 1
    assert arguments["crash_event_id"] == 900
    assert arguments["related_stage_id"] == 3
    assert arguments["cs_ticket_probability"] == probability
    assert arguments["connection"] is setup.connection
    assert arguments["rng"] is setup.stage.call_args.kwargs["rng"]
    assert setup.behavior.call_count == 3
    setup.link.assert_called_once()
    setup.engine.begin.assert_called_once()


def test_cs_uses_actual_final_attempt_stage_and_crash_time(orchestration):
    setup = orchestration
    setup.records = [record(at())]
    result = stage_result(at(), 120)
    result.stage_attempt_records[0]["stage_id"] = 7
    result.stage_attempt_records.insert(0, dict(
        stage_id=2, result="win", attempted_at=at(), ended_at=at(second=30), stamina_spent=10,
    ))
    result.crash_attempt_index = 1
    result.updated_player_state.current_stage_id = 9
    setup.stage.side_effect = None
    setup.stage.return_value = result, 987654
    setup.behaviors = ["stop_playing_same_day"]
    setup.run()
    arguments = setup.cs.call_args.kwargs
    assert arguments["crash_event_id"] == 987654
    assert arguments["related_stage_id"] == 7
    assert isinstance(arguments["crashed_at"], datetime)
    assert arguments["crashed_at"] == at(minute=2)


@pytest.mark.parametrize("probability, expected_inserts", [(0.0, 0), (1.0, 1)])
def test_real_cs_service_probability_endpoints_in_orchestration(
    orchestration, monkeypatch, probability, expected_inserts,
):
    from src.services import cs_service
    setup = orchestration
    setup.rule["parameter_config"]["cs_ticket_probability"] = probability
    setup.records = [record(at())]
    setup.crashes = {0: 60, 1: 60}
    setup.behaviors = ["reconnect_within_10_minutes", "stop_playing_same_day"]
    decision = Mock(wraps=cs_service.should_generate_crash_cs_ticket)
    insert = Mock(return_value=7001)
    monkeypatch.setattr(cs_service, "should_generate_crash_cs_ticket", decision)
    monkeypatch.setattr(cs_service, "insert_crash_cs_ticket", insert)
    monkeypatch.setattr(service, "generate_and_save_crash_cs_ticket_with_connection",
                        cs_service.generate_and_save_crash_cs_ticket_with_connection)
    setup.run()
    decision.assert_called_once_with(cs_ticket_probability=probability,
                                     rng=setup.stage.call_args.kwargs["rng"])
    assert insert.call_count == expected_inserts
    if expected_inserts:
        arguments = insert.call_args.kwargs
        assert arguments["connection"] is setup.connection
        ticket = arguments["record"]
        assert ticket["related_crash_event_id"] == 900
        assert ticket["related_stage_id"] == 3
        assert 60 <= (ticket["created_at"] - at(minute=1)).total_seconds() <= 86400


def test_cs_check_state_is_reset_for_each_user(orchestration):
    setup = orchestration
    setup.records = [record(at())]
    for user_id in (1, 2):
        setup.arguments["user_profile"] = SessionUserProfile(user_id, "ios", "normal", .8, 1729 + user_id)
        setup.stage_results.clear()
        setup.crashes = {0: 60}
        setup.behaviors = ["stop_playing_same_day"]
        setup.run()
    assert [entry.kwargs["user_id"] for entry in setup.cs.call_args_list] == [1, 2]
    assert setup.rng_factory.call_count == setup.engine.begin.call_count == 2
    assert setup.cs.call_args_list[0].kwargs["rng"] is not setup.cs.call_args_list[1].kwargs["rng"]


def test_cs_error_propagates_to_outer_user_transaction(orchestration):
    setup = orchestration
    setup.records = [record(at())]
    setup.crashes = {0: 60}
    setup.behaviors = ["stop_playing_same_day"]
    setup.cs.side_effect = RuntimeError("CS insert failed")
    with pytest.raises(RuntimeError, match="CS insert failed"):
        setup.run()
    setup.cs.assert_called_once()
    args = setup.transaction.__exit__.call_args.args
    assert args[0] is RuntimeError
    assert str(args[1]) == "CS insert failed"
    assert args[2] is not None
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


def test_cs_is_not_checked_without_crash(orchestration):
    orchestration.records = [record(at())]
    orchestration.run()
    orchestration.cs.assert_not_called()


@pytest.fixture
def payment_states(monkeypatch):
    states = []
    run_daily = service._run_daily_analysis_sessions

    def observe(context, state, processing_date, sessions):
        if not any(existing is state for existing in states):
            states.append(state)
        return run_daily(context, state, processing_date, sessions)

    monkeypatch.setattr(service, "_run_daily_analysis_sessions", observe)
    return states


@pytest.mark.parametrize("payer,minimum,maximum", [
    ("non_payer", 0, 0), ("low", 1, 2), ("middle", 2, 4), ("high", 5, 7),
])
def test_payment_target_initializes_once_before_login_with_shared_rng(
    orchestration, payment_states, monkeypatch, payer, minimum, maximum,
):
    setup = orchestration
    setup.payer.return_value = payer
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.records = [record(at()), record(at(DAY + timedelta(days=6)))]
    expected_rng = RANDOM_CLASS(1729)
    expected_target = determine_seven_day_payment_count(payer, expected_rng)
    count = Mock(wraps=service.determine_period_payment_budget)
    monkeypatch.setattr(service, "determine_period_payment_budget", count)
    original_daily = setup.sessions.side_effect
    rng_states_before_login = []

    def daily(**kwargs):
        rng_states_before_login.append(kwargs["rng"].getstate())
        return original_daily(**kwargs)

    setup.sessions.side_effect = daily
    setup.run()
    setup.payer.assert_called_once_with(connection=setup.connection, user_id=1)
    rng = setup.stage.call_args.kwargs["rng"]
    count.assert_called_once_with(payer_profile=payer, day_count=7, rng=rng)
    assert rng_states_before_login[0] == expected_rng.getstate()
    assert len(payment_states) == 1
    state = payment_states[0]
    assert state.payer_profile == payer
    assert minimum <= state.target_payment_count == expected_target <= maximum
    assert state.actual_payment_count == 0  # A positive, unmet target is allowed.
    assert state.remaining_payment_count == expected_target
    assert setup.stage.call_count == 2
    setup.engine.begin.assert_called_once_with()
    setup.rng_factory.assert_called_once_with(1729)
    setup.connection.begin.assert_not_called()
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


@pytest.mark.parametrize("payer", ["non_payer", "low", "middle", "high"])
@pytest.mark.parametrize("seed", [42, 1729])
def test_seven_day_budget_preserves_legacy_initialization_and_later_behavior_rng(
    orchestration, payment_states, monkeypatch, payer, seed,
):
    setup = orchestration
    setup.payer.return_value = payer
    setup.arguments["user_profile"] = SessionUserProfile(1, "ios", "normal", .8, seed)
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.records = [record(at()), record(at(DAY + timedelta(days=6)))]
    period_budget = service.determine_period_payment_budget
    original_daily = setup.sessions.side_effect
    original_stage = setup.stage.side_effect
    draws = []

    def daily(**kwargs):
        draws.append(("login", kwargs["rng"].random()))
        return original_daily(**kwargs)

    def stage(**kwargs):
        draws.append(("stage", kwargs["rng"].random()))
        return original_stage(**kwargs)

    def legacy_budget(*, payer_profile, day_count, rng):
        assert day_count == 7
        return determine_seven_day_payment_count(payer_profile, rng)

    setup.sessions.side_effect = daily
    setup.stage.side_effect = stage
    snapshots = []
    for initializer in (legacy_budget, period_budget):
        setup.inserted.clear()
        setup.stage_results.clear()
        draws.clear()
        observed_initialization = []

        def initialize(**kwargs):
            spy = Mock(wraps=kwargs["rng"], spec=RANDOM_CLASS)
            value = initializer(**{**kwargs, "rng": spy})
            observed_initialization.append((value, spy.mock_calls, kwargs["rng"].getstate()))
            return value

        monkeypatch.setattr(service, "determine_period_payment_budget", initialize)
        setup.run()
        state = payment_states[-1]
        snapshots.append((observed_initialization, list(draws), copy.deepcopy(setup.inserted),
                          state.target_payment_count, state.actual_payment_count,
                          state.remaining_payment_count, state.next_payment_sequence,
                          setup.sessions.call_args.kwargs["rng"].getstate()))

    assert snapshots[0] == snapshots[1]
    assert len(snapshots[0][0]) == 1
    assert len(draws) == 9  # 7 daily decisions and 2 Stage executions.


@pytest.mark.parametrize("days", [1, 6, 8, 30, 90])
@pytest.mark.parametrize("payer", ["low", "middle", "high"])
def test_other_period_payment_budget_initializes_once_without_forced_purchase(
    orchestration, payment_states, monkeypatch, days, payer,
):
    setup = orchestration
    setup.payer.return_value = payer
    setup.arguments["end_date"] = DAY + timedelta(days=days - 1)
    expected_rng = RANDOM_CLASS(1729)
    expected = service.determine_period_payment_budget(payer, days, expected_rng)
    count = Mock(wraps=service.determine_period_payment_budget)
    monkeypatch.setattr(service, "determine_period_payment_budget", count)
    setup.run()
    setup.payer.assert_called_once_with(connection=setup.connection, user_id=1)
    rng = setup.sessions.call_args.kwargs["rng"]
    count.assert_called_once_with(payer_profile=payer, day_count=days, rng=rng)
    assert setup.sessions.call_count == days
    assert rng.getstate() == expected_rng.getstate()
    state = payment_states[0]
    assert state.payer_profile == payer
    assert state.target_payment_count == state.remaining_payment_count == expected
    assert type(state.target_payment_count) is int
    assert state.actual_payment_count == 0
    setup.insert.assert_not_called()
    setup.payment_times.assert_not_called()
    setup.prepare_payments.assert_not_called()


@pytest.mark.parametrize("days", [1, 6, 7, 8, 30, 90])
def test_non_payer_target_is_zero_without_rng_consumption(
    orchestration, payment_states, monkeypatch, days,
):
    setup = orchestration
    setup.arguments["end_date"] = DAY + timedelta(days=days - 1)
    count = Mock(wraps=service.determine_period_payment_budget)
    monkeypatch.setattr(service, "determine_period_payment_budget", count)
    setup.run()
    rng = setup.sessions.call_args.kwargs["rng"]
    count.assert_called_once_with(payer_profile="non_payer", day_count=days, rng=rng)
    assert rng.getstate() == RANDOM_CLASS(1729).getstate()
    state = payment_states[0]
    assert (state.target_payment_count, state.actual_payment_count, state.remaining_payment_count) == (0, 0, 0)
    with pytest.raises(RuntimeError, match="must not be exceeded"):
        state.record_successful_payment()
    assert state.actual_payment_count == 0


@pytest.mark.parametrize("target", [0, 1, 7])
def test_actual_payment_count_cannot_exceed_target(target):
    state = service._AnalysisPeriodState(target_payment_count=target)
    for actual in range(target):
        assert state.remaining_payment_count == target - actual
        state.record_successful_payment()
    with pytest.raises(RuntimeError, match="must not be exceeded"):
        state.record_successful_payment()
    assert state.actual_payment_count == state.target_payment_count == target
    assert state.remaining_payment_count == 0


def test_payment_target_not_redrawn_after_crashes_reconnections_or_skipped_login(
    orchestration, payment_states, monkeypatch,
):
    setup = orchestration
    setup.payer.return_value = "high"
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.records = [record(at()), record(at(hour=20)), record(at(DAY + timedelta(days=2)))]
    setup.crashes = {0: 60, 1: 60}
    setup.behaviors = ["reconnect_within_10_minutes", "skip_next_day"]
    count = Mock(wraps=service.determine_period_payment_budget)
    monkeypatch.setattr(service, "determine_period_payment_budget", count)
    setup.run()
    count.assert_called_once()
    setup.payer.assert_called_once()
    assert len(payment_states) == 1
    assert setup.stage.call_count == 3
    setup.link.assert_called_once()
    assert DAY + timedelta(days=1) not in [entry.kwargs["start_date"] for entry in setup.sessions.call_args_list]
    assert payment_states[0].actual_payment_count == 0


def test_payment_state_is_fresh_for_each_user(orchestration, payment_states):
    setup = orchestration
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.payer.side_effect = ["high", "non_payer"]
    setup.run()
    payment_states[0].record_successful_payment()  # Exercise in-memory isolation only.
    setup.arguments["user_profile"] = SessionUserProfile(2, "ios", "normal", .8, 1730)
    setup.run()
    assert len(payment_states) == 2
    assert payment_states[0] is not payment_states[1]
    assert payment_states[0].actual_payment_count == 1
    assert payment_states[1].actual_payment_count == payment_states[1].target_payment_count == 0
    assert [entry.kwargs["user_id"] for entry in setup.payer.call_args_list] == [1, 2]


def test_seven_day_target_can_remain_unmet_without_login(orchestration, payment_states, monkeypatch):
    setup = orchestration
    setup.payer.return_value = "high"
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    count = Mock(wraps=service.determine_period_payment_budget)
    monkeypatch.setattr(service, "determine_period_payment_budget", count)
    setup.run()
    count.assert_called_once()
    state = payment_states[0]
    assert 5 <= state.target_payment_count <= 7
    assert state.remaining_payment_count == state.target_payment_count
    assert state.actual_payment_count == 0
    setup.insert.assert_not_called()
    setup.stage.assert_not_called()


def test_seven_day_payer_execution_is_reproducible(orchestration, payment_states):
    setup = orchestration
    setup.payer.return_value = "high"
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.records = [record(at()), record(at(DAY + timedelta(days=6)))]
    snapshots = []
    for _ in range(2):
        setup.inserted.clear()
        setup.stage_results.clear()
        setup.run()
        snapshots.append((copy.deepcopy(setup.inserted), payment_states[-1].target_payment_count,
                          setup.stage.call_args.kwargs["rng"].getstate()))
    assert snapshots[0] == snapshots[1]
    assert payment_states[0] is not payment_states[1]
    assert setup.rng_factory.call_count == setup.engine.begin.call_count == 2


@pytest.mark.parametrize("failure_at", ["payer", "count"])
def test_payment_initialization_failure_propagates_to_user_transaction(orchestration, monkeypatch, failure_at):
    from sqlalchemy.exc import NoResultFound

    setup = orchestration
    setup.payer.return_value = "high"
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    error = NoResultFound("missing payer profile") if failure_at == "payer" else RuntimeError("count failed")
    if failure_at == "payer":
        setup.payer.side_effect = error
    else:
        monkeypatch.setattr(service, "determine_period_payment_budget", Mock(side_effect=error))
    with pytest.raises(type(error)) as raised:
        setup.run()
    assert raised.value is error
    assert setup.transaction.__exit__.call_args.args[1] is error
    setup.sessions.assert_not_called()
    setup.insert.assert_not_called()
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


def fake_payment_execution(setup):
    """owner의 순번/성공 집계만 분리 검증하며 DB 저장은 PostgreSQL 테스트가 담당한다."""
    def prepare(**kwargs):
        return [PreparedPaymentRecord(kwargs['user_id'], sid, paid_at, sequence, 3, 1200,
                    f"fixture-{kwargs['user_id']}-{sequence}",120,0,0,0)
                for sequence,(paid_at,sid) in enumerate(kwargs['payment_times'],kwargs['payment_sequence_start'])]
    setup.prepare_payments.side_effect = prepare
    original = setup.timeline.side_effect
    def timeline(**kwargs):
        result = original(**kwargs)
        stage = kwargs['stage_records']
        crashed = stage.result.crash_attempt_index is not None
        end = stage.result.stage_attempt_records[-1]['ended_at'] if crashed else None
        result.payments = [SimpleNamespace(prepared=p, payment_id=1000+p.payment_sequence)
                           for p in kwargs['prepared_payments'] if not crashed or p.paid_at < end]
        return result
    setup.timeline.side_effect = timeline


@pytest.mark.parametrize('payer,target', [('low',2),('middle',4),('high',5)])
def test_online_payment_uses_inserted_id_policy_shared_rng_and_remaining_cap(
    orchestration,payment_states,monkeypatch,payer,target,
):
    setup=orchestration
    setup.payer.return_value=payer
    setup.arguments['end_date']=DAY+timedelta(days=6)
    setup.records=[record(at()),record(at(hour=20)),record(at(DAY+timedelta(days=1)))]
    monkeypatch.setattr(service,'determine_period_payment_budget',Mock(return_value=target))
    fake_payment_execution(setup)
    def plan(**kwargs):
        assert setup.inserted  # 실제 INSERT 결과 이후의 기회만 계획한다.
        start,_,sid=kwargs['session_timing']
        assert sid==100+len(setup.inserted)
        return [(start+timedelta(seconds=i),sid) for i in range(min(2,kwargs['remaining_payment_count']))]
    setup.payment_times.side_effect=plan
    setup.run()
    state=payment_states[0]
    assert state.actual_payment_count==target and state.remaining_payment_count==0
    assert state.next_payment_sequence==target+1
    assert setup.payment_times.call_count == (target+1)//2
    shared=setup.stage.call_args.kwargs['rng']
    for entry in setup.payment_times.call_args_list:
        assert entry.kwargs['payment_probability']==PAYMENT_SESSION_PROBABILITIES[payer]
        assert entry.kwargs['payment_count_weights'] is PAYMENT_SESSION_COUNT_WEIGHTS
        assert entry.kwargs['analysis_start_date']==DAY and entry.kwargs['analysis_end_date']==DAY+timedelta(days=6)
        assert entry.kwargs['rng'] is shared
    for prepare,stage,save in zip(setup.prepare_payments.call_args_list,setup.stage.call_args_list,setup.timeline.call_args_list):
        assert prepare.kwargs['connection'] is save.kwargs['connection'] is setup.connection
        assert prepare.kwargs['rng'] is shared
        assert stage.kwargs['prepared_payments'] is save.kwargs['prepared_payments']
    assert setup.timeline.call_count==setup.stage.call_count==setup.records_save.call_count==3
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


def test_crash_cancelled_sequences_are_not_reused_in_reconnection(orchestration,payment_states,monkeypatch):
    setup=orchestration
    setup.payer.return_value='high'
    setup.arguments['end_date']=DAY+timedelta(days=6)
    setup.records=[record(at()),record(at(hour=20))]
    setup.crashes={0:60}
    setup.behaviors=['reconnect_within_10_minutes']
    monkeypatch.setattr(service,'determine_period_payment_budget',Mock(return_value=5))
    fake_payment_execution(setup)
    setup.payment_times.side_effect=lambda **kw:[(kw['session_timing'][0]+timedelta(seconds=i),kw['session_timing'][2])
        for i in ([59,60,61] if kw['session_timing'][0]==at() else [0,1])]
    setup.run()
    assert [c.kwargs['payment_sequence_start'] for c in setup.prepare_payments.call_args_list]==[1,4]
    assert [c.kwargs['remaining_payment_count'] for c in setup.payment_times.call_args_list]==[5,4]
    assert payment_states[0].actual_payment_count==3
    assert payment_states[0].next_payment_sequence==6
    assert setup.growth.call_count==1 and setup.growth.call_args.kwargs['session_id']==102


def test_outside_period_reconnection_has_no_payment_plan(orchestration,payment_states,monkeypatch):
    setup=orchestration
    setup.payer.return_value='high'
    setup.arguments.update(start_date=DAY-timedelta(days=6),end_date=DAY)
    setup.records=[record(at(hour=23,minute=50),30)]
    setup.crashes={0:590}
    setup.behaviors=['reconnect_within_10_minutes']
    fake_payment_execution(setup)
    setup.payment_times.side_effect=lambda **kw:[(kw['session_timing'][0],kw['session_timing'][2])]
    setup.run()
    assert setup.stage.call_count==setup.timeline.call_count==2
    setup.payment_times.assert_called_once()
    setup.prepare_payments.assert_called_once()
    assert payment_states[0].actual_payment_count==1 and payment_states[0].next_payment_sequence==2
    assert not setup.timeline.call_args.kwargs['prepared_payments']


@pytest.mark.parametrize('payer,days',[('non_payer',7),('non_payer',90)])
def test_non_payer_skips_planning_and_product_queries(orchestration,payer,days):
    setup=orchestration
    setup.payer.return_value=payer
    setup.arguments['end_date']=DAY+timedelta(days=days-1)
    setup.records=[record(at())]
    setup.run()
    setup.payment_times.assert_not_called()
    setup.prepare_payments.assert_not_called()
    assert 'prepared_payments' not in setup.stage.call_args.kwargs
    assert setup.timeline.call_args.kwargs['prepared_payments']==()


@pytest.mark.parametrize("payer,days", [
    ("high", 1), ("high", 6), ("low", 8), ("middle", 30), ("low", 90),
])
def test_other_period_passes_budget_to_session_without_forcing_unused_purchases(
    orchestration, payment_states, payer, days,
):
    setup = orchestration
    setup.payer.return_value = payer
    setup.arguments["end_date"] = DAY + timedelta(days=days - 1)
    setup.records = [record(at())]
    expected = service.determine_period_payment_budget(payer, days, RANDOM_CLASS(1729))

    setup.run()

    state = payment_states[0]
    assert state.target_payment_count == state.remaining_payment_count == expected
    assert state.actual_payment_count == 0
    assert state.next_payment_sequence == 1
    if expected:
        setup.payment_times.assert_called_once()
        assert setup.payment_times.call_args.kwargs["remaining_payment_count"] == expected
    else:
        setup.payment_times.assert_not_called()
    setup.prepare_payments.assert_not_called()
    assert setup.timeline.call_args.kwargs["prepared_payments"] == ()


def test_payment_preparation_failure_keeps_reserved_sequences_and_aborts_owner(orchestration,payment_states,monkeypatch):
    setup=orchestration
    setup.payer.return_value='high'
    setup.arguments['end_date']=DAY+timedelta(days=6)
    setup.records=[record(at())]
    setup.payment_times.return_value=[(at(),101),(at(second=1),101)]
    setup.prepare_payments.side_effect=ValueError('catalog exhausted')
    with pytest.raises(ValueError,match='catalog exhausted'):
        setup.run()
    assert payment_states[0].next_payment_sequence==3 and payment_states[0].actual_payment_count==0
    setup.stage.assert_not_called()
    setup.timeline.assert_not_called()
    assert isinstance(setup.transaction.__exit__.call_args.args[1],ValueError)


@pytest.fixture
def required_orchestration(orchestration, monkeypatch):
    setup = orchestration
    setup.arguments.update(
        start_date=date(2026, 9, 25), end_date=date(2026, 10, 1),
        required_refund_source="balance_complaint",
    )
    setup.payer.return_value = "middle"
    def prepare_required(**kwargs):
        records = []
        for index, (paid_at, session_id) in enumerate(sorted(kwargs["payment_times"], key=lambda value: value[0])):
            adena = index == 0 and kwargs.get("required_first_product_code") == "ADENA_GACHA_PACK"
            sequence = kwargs["payment_sequence_start"] + index
            records.append(PreparedPaymentRecord(
                kwargs["user_id"], session_id, paid_at, sequence,
                5 if adena else 3, 33000 if adena else 1200,
                f"required-fixture-{kwargs['user_id']}-{sequence}", 500 if adena else 120, 0, 0, 30 if adena else 0,
            ))
        return records
    setup.prepare_payments.side_effect = prepare_required
    original_timeline = setup.timeline.side_effect
    def save_required_timeline(**kwargs):
        result = original_timeline(**kwargs)
        stage = kwargs["stage_records"]
        crashed = stage.result.crash_attempt_index is not None
        end = stage.result.stage_attempt_records[-1]["ended_at"] if crashed else None
        result.payments = [SavedTimelinePayment(payment, 1000 + payment.payment_sequence)
                           for payment in kwargs["prepared_payments"] if not crashed or payment.paid_at < end]
        return result
    setup.timeline.side_effect = save_required_timeline
    setup.confirmation_product = Mock(side_effect=lambda **kwargs: {
        3: dict(product_type="diamond", product_code="DIAMOND_SMALL"),
        5: dict(product_type="gacha_pack", product_code="ADENA_GACHA_PACK"),
    }[kwargs["product_id"]])
    monkeypatch.setattr(service, "fetch_payment_product_for_save", setup.confirmation_product)
    return setup


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("player_type", ["light", "normal", "hardcore", "churn_risk"])
@pytest.mark.parametrize("platform", ["ios", "android"])
def test_required_user_without_login_gets_one_real_session(
    required_orchestration, payment_states, source, player_type, platform,
):
    setup = required_orchestration
    setup.arguments["required_refund_source"] = source
    setup.arguments["user_profile"] = SessionUserProfile(1, platform, player_type, 0.0, 1729)
    setup.arguments["game_versions"] = [GameVersion(20, platform, "1.0", at(date(2026, 9, 1)), None)]
    setup.run()
    assert len(setup.inserted) == 1
    saved = setup.inserted[0]
    assert saved["started_at"].date() == setup.arguments["end_date"]
    assert saved["ended_at"] <= at(date(2026, 10, 2), hour=0)
    duration = (saved["ended_at"] - saved["started_at"]).total_seconds() / 60
    minimum, maximum = SESSION_DURATION_RANGES[player_type]
    assert minimum <= duration <= maximum
    minute = saved["started_at"].hour * 60 + saved["started_at"].minute
    assert any(
        (start * 60 <= minute < end * 60) if start < end
        else (minute >= start * 60 or minute < end * 60)
        for start, end, weight in SESSION_TIME_WINDOWS[player_type] if weight > 0
    )
    assert str(saved["started_at"].tzinfo) == "Asia/Seoul"
    assert saved["platform"] == platform and saved["game_version_id"] == 20
    assert payment_states[0].required_refund_session_id == 101
    assert payment_states[0].actual_payment_count == 1
    setup.sessions.assert_not_called()  # 기존 확률 0 경로를 재추첨하지 않는다.
    setup.prepare_payments.assert_called_once()
    assert payment_states[0].required_refund_prepared_payment_sequence == 1
    assert payment_states[0].required_payment_id == 1001
    setup.stage.assert_called_once()
    setup.engine.begin.assert_called_once()
    setup.rng_factory.assert_called_once_with(1729)


def test_two_selected_required_users_get_independent_sessions(required_orchestration, payment_states):
    from src.generators.refund_generator import select_required_refund_target_user_ids

    setup = required_orchestration
    payment_user, balance_user = select_required_refund_target_user_ids(
        [(1, "low"), (2, "middle")], RANDOM_CLASS(7),
    )
    setup.payer.side_effect = ["low", "middle"]
    for user_id, source in [(payment_user, "payment_error"), (balance_user, "balance_complaint")]:
        setup.arguments["user_profile"] = SessionUserProfile(user_id, "ios", "normal", 0.0, 1729 + user_id)
        setup.arguments["required_refund_source"] = source
        setup.run()
    assert payment_user != balance_user
    assert [row["user_id"] for row in setup.inserted] == [payment_user, balance_user]
    assert [state.required_refund_session_id for state in payment_states] == [101, 102]


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
def test_existing_eligible_session_adds_no_extra_session(required_orchestration, monkeypatch, source):
    setup = required_orchestration
    setup.records = [record(at(date(2026, 9, 26), hour=10), minutes=30)]
    build = Mock(side_effect=AssertionError("extra session must not be built"))
    monkeypatch.setattr(service, "_build_required_refund_session", build)
    snapshots = []
    for required_source in [None, source]:
        setup.inserted.clear()
        setup.stage_results.clear()
        setup.arguments["required_refund_source"] = required_source
        setup.run()
        snapshots.append(copy.deepcopy(setup.inserted))
    assert snapshots[0] == snapshots[1]
    assert len(setup.inserted) == 1
    build.assert_not_called()


def test_pre_release_sessions_only_get_one_later_session(required_orchestration, payment_states):
    setup = required_orchestration
    setup.records = [record(at(date(2026, 9, 25)), 30), record(at(date(2026, 9, 26), hour=9), 30)]
    originals = copy.deepcopy(setup.records)
    setup.run()
    assert len(setup.inserted) == 3
    assert setup.inserted[:2] == originals
    assert setup.inserted[2]["started_at"] >= at(date(2026, 9, 26), hour=10)
    assert payment_states[0].required_refund_session_id == 103
    assert setup.records == originals


@pytest.mark.parametrize("reason,offset,expected", [
    ("logout", -1, False), ("logout", 0, True), ("logout", 1, True),
    ("crash", -1, False), ("crash", 0, False), ("crash", 1, True),
])
def test_required_session_opportunity_uses_actual_release_and_crash_boundaries(reason, offset, expected):
    release = at(date(2026, 9, 26), hour=10)
    context = SimpleNamespace(required_refund_available_from=release,
                              start_date=date(2026, 9, 25), end_date=date(2026, 10, 1))
    session = service._PlannedAnalysisSession(record(release - timedelta(minutes=30)), session_id=7)
    session.record.update(ended_at=release + timedelta(microseconds=offset), end_reason=reason)
    # UTC 표현도 KST 달력과 동일한 실제 시각으로 판단한다.
    session.record["started_at"] = session.record["started_at"].astimezone(timezone.utc)
    session.record["ended_at"] = session.record["ended_at"].astimezone(timezone.utc)
    assert service._has_required_refund_session_opportunity(context, session) is expected


def test_unexecuted_and_outside_period_sessions_are_not_required_opportunities():
    release = at(date(2026, 9, 26), hour=10)
    context = SimpleNamespace(required_refund_available_from=release,
                              start_date=date(2026, 9, 25), end_date=date(2026, 10, 1))
    pending = service._PlannedAnalysisSession(record(release))
    outside = service._PlannedAnalysisSession(record(at(date(2026, 10, 2), hour=0)), session_id=8)
    assert not service._has_required_refund_session_opportunity(context, pending)
    assert not service._has_required_refund_session_opportunity(context, outside)


def test_crash_cancels_eligible_candidate_and_blocks_same_day_fallback(
    required_orchestration, payment_states,
):
    setup = required_orchestration
    final = date(2026, 9, 26)
    setup.arguments.update(start_date=final - timedelta(days=6), end_date=final)
    setup.records = [record(at(final, hour=9), 30), record(at(final, hour=12), 30)]
    setup.crashes = {0: 60}
    setup.behaviors = ["stop_playing_same_day"]
    with pytest.raises(RuntimeError, match="Crash login restrictions") as error:
        setup.run()
    assert len(setup.inserted) == 1
    assert payment_states[0].required_refund_session_id is None
    assert setup.transaction.__exit__.call_args.args[1] is error.value


def test_skip_next_day_is_not_overridden_for_required_login(required_orchestration, payment_states):
    setup = required_orchestration
    final = date(2026, 9, 26)
    setup.arguments.update(start_date=final - timedelta(days=6), end_date=final)
    setup.records = [record(at(final - timedelta(days=1)), 30)]
    setup.crashes = {0: 60}
    setup.behaviors = ["skip_next_day"]
    with pytest.raises(RuntimeError, match="Crash login restrictions"):
        setup.run()
    assert len(setup.inserted) == 1
    assert final not in [entry.kwargs["start_date"] for entry in setup.sessions.call_args_list]
    assert payment_states[0].required_refund_session_id is None


def test_eligible_reconnection_satisfies_required_session_without_extra(required_orchestration, payment_states, monkeypatch):
    setup = required_orchestration
    final = date(2026, 9, 26)
    setup.arguments.update(start_date=final - timedelta(days=6), end_date=final)
    setup.records = [record(at(final, hour=9, minute=59), 30)]
    setup.crashes = {0: 60}  # Crash 정각이 출시 시각이므로 원 세션은 부적격이다.
    setup.behaviors = ["reconnect_within_10_minutes"]
    build = Mock(side_effect=AssertionError("reconnection already satisfies the requirement"))
    monkeypatch.setattr(service, "_build_required_refund_session", build)
    setup.run()
    assert len(setup.inserted) == 2
    assert setup.inserted[1]["started_at"] == at(final, hour=10, minute=1)
    assert payment_states[0].required_refund_session_id == 102
    setup.link.assert_called_once()
    build.assert_not_called()


def test_fallback_session_keeps_actual_crash_handling(required_orchestration, payment_states, monkeypatch):
    setup = required_orchestration
    final = setup.arguments["end_date"]
    start = at(final, hour=18)
    monkeypatch.setattr(service, "generate_session_timing", Mock(return_value=(start, start + timedelta(minutes=30), 30)))
    setup.crashes = {0: 60}
    setup.behaviors = ["stop_playing_same_day"]
    setup.run()
    assert len(setup.inserted) == 1
    assert payment_states[0].actual_session_timings[0][1] == start + timedelta(seconds=60)
    assert payment_states[0].required_refund_session_id == 101
    assert final in payment_states[0].stopped_dates
    setup.cs.assert_called_once()


@pytest.fixture
def required_builder_context():
    final = date(2026, 10, 1)
    return SimpleNamespace(
        user_profile=SessionUserProfile(1, "ios", "normal", .8, 1729),
        start_date=final - timedelta(days=6), end_date=final,
        required_refund_available_from=at(date(2026, 9, 26)), rng=RANDOM_CLASS(1729),
        game_versions=[GameVersion(2, "ios", "1.0", at(date(2026, 9, 1)), None)],
    )


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("days,start_offset", [(8, 0), (30, 0), (90, 0), (1, 7), (8, 7)])
def test_required_refund_window_supports_longer_period(source, days, start_offset):
    from src.generators import refund_generator

    start = date(2026, 9, 25) + timedelta(days=start_offset)
    end = start + timedelta(days=days - 1)
    period_start = at(start, hour=0)
    h = at(end + timedelta(days=1), hour=0)
    q = h - timedelta(microseconds=1)
    global_state = random.getstate()

    available = service._resolve_required_refund_session_available_from(source, start, end)

    release = at(date(2026, 9, 26)) if source == "balance_complaint" else period_start
    assert available == max(period_start, release)
    assert period_start <= available < h
    context = SimpleNamespace(start_date=start, end_date=end, required_refund_available_from=available)
    assert service._analysis_period_bounds(context) == (q, h)
    # A real saved Session must reach the release; mere calendar overlap is insufficient.
    session = service._PlannedAnalysisSession(record(available, 1), session_id=101)
    assert service._has_required_refund_session_opportunity(context, session)
    outside = service._PlannedAnalysisSession(record(h, 1), session_id=102)
    assert not service._has_required_refund_session_opportunity(context, outside)
    before = service._PlannedAnalysisSession(record(period_start, 1), session_id=103)
    if available > before.record["ended_at"]:
        assert not service._has_required_refund_session_opportunity(context, before)
    for paid_at in (available, q):
        deadline = refund_generator.determine_latest_refund_requested_at(paid_at, source, q)
        expected = min(at(paid_at.date() + timedelta(days=2), hour=0) - timedelta(microseconds=1), q)
        assert deadline == (expected if source == "payment_error" else q)
        requested_at = refund_generator.generate_refund_requested_at(paid_at, deadline, RANDOM_CLASS(42))
        assert paid_at <= requested_at <= deadline <= q < h
    assert random.getstate() == global_state


@pytest.mark.parametrize("source,start,end,message", [
    ("payment_error", date(2026, 9, 26), date(2026, 9, 25), "start_date"),
    ("balance_complaint", date(2026, 9, 26), date(2026, 9, 25), "start_date"),
    ("balance_complaint", date(2026, 9, 25), date(2026, 9, 25), "not released"),
    ("balance_complaint", date(2026, 9, 20), date(2026, 9, 25), "not released"),
    ("unknown", date(2026, 9, 25), date(2026, 10, 2), "Unsupported"),
])
def test_required_refund_window_rejects_ineligible_period(
    orchestration, monkeypatch, source, start, end, message,
):
    setup = orchestration
    setup.arguments.update(required_refund_source=source, start_date=start, end_date=end)
    budget = Mock(side_effect=AssertionError("invalid window must not draw payment budget"))
    monkeypatch.setattr(service, "determine_period_payment_budget", budget)

    with pytest.raises(ValueError, match=message):
        service._resolve_required_refund_session_available_from(source, start, end)
    with pytest.raises(ValueError, match=message):
        setup.run()

    budget.assert_not_called()
    setup.rng_factory.assert_not_called()
    setup.engine.begin.assert_not_called()
    setup.insert.assert_not_called()


def test_required_refund_window_rejects_release_at_exclusive_end(monkeypatch):
    start = date(2026, 9, 25)
    end = start + timedelta(days=7)
    h = at(end + timedelta(days=1), hour=0)
    monkeypatch.setattr(service, "PAYMENT_PRODUCT_AVAILABLE_FROM", {"ADENA_GACHA_PACK": h})

    with pytest.raises(ValueError, match="not released.*source=balance_complaint"):
        service._resolve_required_refund_session_available_from("balance_complaint", start, end)


def test_required_builder_rejects_past_and_overlapping_pending_sessions(required_builder_context, monkeypatch):
    context = required_builder_context
    final = context.end_date
    state = service._AnalysisPeriodState()
    state.actual_session_timings = [(at(final, hour=11, minute=45), at(final, hour=12, minute=15), 1)]
    state.last_session_ended_at = at(final, hour=12, minute=15)
    state.pending_reconnections = {final: [service._PlannedAnalysisSession(record(at(final, hour=12, minute=30), 30))]}
    original = copy.deepcopy(state)
    candidates = [
        (at(final, hour=11), at(final, hour=11, minute=30), 30),
        (at(final, hour=12, minute=30), at(final, hour=13), 30),
        (at(final, hour=23, minute=50), at(final + timedelta(days=1), hour=0, minute=20), 30),
        (at(final, hour=18), at(final, hour=18, minute=30), 30),
    ]
    timing = Mock(side_effect=candidates)
    monkeypatch.setattr(service, "generate_session_timing", timing)
    built = service._build_required_refund_session(context, state)
    assert built.record["started_at"] == at(final, hour=18)
    assert built.record["game_version_id"] == 2
    assert timing.call_count == 4
    for invocation in timing.call_args_list:
        assert invocation.kwargs["rng"] is context.rng
        assert invocation.kwargs["calendar_day_only"] is True
    assert state.actual_session_timings == original.actual_session_timings
    assert state.last_session_ended_at == original.last_session_ended_at
    assert state.pending_reconnections[final][0].record == original.pending_reconnections[final][0].record


def test_required_builder_does_not_backdate_or_shorten_session(required_builder_context, monkeypatch):
    context = required_builder_context
    state = service._AnalysisPeriodState(last_session_ended_at=at(context.end_date, hour=23, minute=59))
    timing = Mock()
    monkeypatch.setattr(service, "generate_session_timing", timing)
    with pytest.raises(RuntimeError, match="no remaining time; backdating is not allowed"):
        service._build_required_refund_session(context, state)
    timing.assert_not_called()


def test_required_builder_reports_bounded_sampling_failure(required_builder_context, monkeypatch):
    context = required_builder_context
    state = service._AnalysisPeriodState(last_session_ended_at=at(context.end_date, hour=18))
    past = at(context.end_date, hour=12)
    timing = Mock(return_value=(past, past + timedelta(minutes=30), 30))
    monkeypatch.setattr(service, "generate_session_timing", timing)
    with pytest.raises(RuntimeError, match="cannot safely generate.*after 100 attempts"):
        service._build_required_refund_session(context, state)
    assert timing.call_count == service.MAX_SESSION_GENERATION_ATTEMPTS


def test_required_login_does_not_exceed_daily_session_limit(required_orchestration):
    setup = required_orchestration
    final = date(2026, 9, 26)
    setup.arguments.update(start_date=final - timedelta(days=6), end_date=final)
    setup.records = [record(at(final, hour=hour), 30) for hour in (7, 8, 9)]
    with pytest.raises(RuntimeError, match="daily session limit"):
        setup.run()
    assert len(setup.inserted) == 3


def test_required_fallback_cannot_invent_platform_version(required_orchestration):
    setup = required_orchestration
    setup.arguments["game_versions"] = [GameVersion(5, "android", "1.0", at(date(2026, 9, 1)), None)]
    with pytest.raises(ValueError, match="정확히 하나"):
        setup.run()
    setup.insert.assert_not_called()


@pytest.mark.parametrize("source,start,end", [
    ("unknown", date(2026, 9, 25), date(2026, 10, 1)),
    ("payment_error", date(2026, 9, 25), date(2026, 9, 24)),
    ("balance_complaint", date(2026, 9, 19), date(2026, 9, 25)),
])
def test_required_login_rejects_invalid_request_before_rng_or_transaction(orchestration, source, start, end):
    setup = orchestration
    setup.arguments.update(required_refund_source=source, start_date=start, end_date=end)
    with pytest.raises(ValueError):
        setup.run()
    setup.rng_factory.assert_not_called()
    setup.engine.begin.assert_not_called()


@pytest.mark.parametrize("source,payer", [
    ("payment_error", "non_payer"), ("payment_error", "unknown"),
    ("balance_complaint", "non_payer"), ("balance_complaint", "low"),
    ("balance_complaint", "unknown"),
])
def test_required_login_rejects_ineligible_payer(required_orchestration, source, payer):
    setup = required_orchestration
    setup.arguments["required_refund_source"] = source
    setup.payer.return_value = payer
    with pytest.raises(ValueError, match="payer_profile is not eligible"):
        setup.run()
    setup.sessions.assert_not_called()
    setup.insert.assert_not_called()
    setup.payer.assert_called_once_with(connection=setup.connection, user_id=1)
    assert isinstance(setup.transaction.__exit__.call_args.args[1], ValueError)


@pytest.mark.parametrize("payer", ["non_payer", "low", "middle", "high"])
@pytest.mark.parametrize("seed", [7, 1729])
def test_default_none_required_source_preserves_general_sessions_and_rng(orchestration, payer, seed, monkeypatch):
    setup = orchestration
    setup.payer.return_value = payer
    setup.arguments["end_date"] = DAY + timedelta(days=6)
    setup.arguments["user_profile"] = SessionUserProfile(1, "ios", "normal", .8, seed)
    setup.records = [record(at()), record(at(DAY + timedelta(days=3)))]
    confirmation_query = Mock(side_effect=AssertionError("general users require no refund confirmation query"))
    monkeypatch.setattr(service, "fetch_payment_product_for_save", confirmation_query)
    snapshots = []
    for explicit_none in [False, True]:
        setup.inserted.clear()
        setup.stage_results.clear()
        if explicit_none:
            setup.arguments["required_refund_source"] = None
        assert setup.run() is None
        snapshots.append((copy.deepcopy(setup.inserted), setup.stage.call_args.kwargs["rng"].getstate()))
    assert snapshots[0] == snapshots[1]
    confirmation_query.assert_not_called()


def test_required_fallback_is_reproducible(required_orchestration, payment_states):
    setup = required_orchestration
    snapshots = []
    for _ in range(2):
        setup.inserted.clear()
        setup.stage_results.clear()
        setup.run()
        snapshots.append((copy.deepcopy(setup.inserted), setup.stage.call_args.kwargs["rng"].getstate()))
    assert snapshots[0] == snapshots[1]
    assert len(payment_states) == 2
    assert payment_states[0] is not payment_states[1]
    assert [state.required_refund_session_id for state in payment_states] == [101, 101]


def test_required_session_failure_propagates_to_user_transaction(required_orchestration, payment_states):
    setup = required_orchestration
    error = RuntimeError("required session timeline failed")
    setup.timeline.side_effect = error
    with pytest.raises(RuntimeError) as caught:
        setup.run()
    assert caught.value is error
    assert setup.transaction.__exit__.call_args.args[1] is error
    assert payment_states[0].required_refund_session_id is None
    setup.insert.assert_called_once()


def test_required_builder_uses_version_at_actual_start(required_builder_context, monkeypatch):
    context = required_builder_context
    start = at(context.end_date, hour=18)
    context.game_versions = [
        GameVersion(2, "ios", "1.0", at(date(2026, 9, 1)), start),
        GameVersion(3, "ios", "1.1", start, None),
        GameVersion(5, "android", "1.0", at(date(2026, 9, 1)), None),
    ]
    monkeypatch.setattr(service, "generate_session_timing", Mock(return_value=(start, start + timedelta(minutes=30), 30)))
    built = service._build_required_refund_session(context, service._AnalysisPeriodState())
    assert built.record["game_version_id"] == 3
    assert built.record["platform"] == "ios"


@pytest.fixture
def required_payment_execution(required_orchestration, monkeypatch):
    """상품 준비는 실제 함수, 조회와 원장 저장은 mock으로 슬롯 연결만 검증한다."""
    from src.services import payment_service

    setup = required_orchestration
    setup.prepare_payments.side_effect = payment_service.prepare_payment_records_with_connection
    setup.payment_products = [
        dict(product_id=product_id, product_code=code, product_type=kind, price_krw=price,
             grant_diamonds=diamonds, grant_gold=0, grant_material=0, grant_tickets=tickets,
             is_active=True, is_repeatable=True)
        for product_id, code, kind, price, diamonds, tickets in [
            (3, "DIAMOND_SMALL", "diamond", 1200, 120, 0),
            (4, "DIAMOND_MEDIUM", "diamond", 11900, 1300, 0),
            (5, "ADENA_GACHA_PACK", "gacha_pack", 33000, 500, 30),
        ]
    ]
    purchased = set()
    def timings(**kwargs):
        return [(setup.inserted[session_id - 101]["started_at"],
                 setup.inserted[session_id - 101]["ended_at"], session_id)
                for session_id in kwargs["session_ids"]]
    monkeypatch.setattr(payment_service, "fetch_user_payment_session_timings", Mock(side_effect=timings))
    monkeypatch.setattr(payment_service, "fetch_active_payment_products", Mock(return_value=setup.payment_products))
    monkeypatch.setattr(payment_service, "fetch_user_successfully_purchased_product_ids", Mock(return_value=purchased))
    setup.confirmation_product = Mock(side_effect=lambda **kwargs: next(
        product for product in setup.payment_products if product["product_id"] == kwargs["product_id"]
    ))
    monkeypatch.setattr(service, "fetch_payment_product_for_save", setup.confirmation_product)
    setup.catalog_selection = Mock(wraps=payment_service._select_payment_product_from_catalog)
    monkeypatch.setattr(payment_service, "_select_payment_product_from_catalog", setup.catalog_selection)
    timeline = setup.timeline.side_effect
    setup.timeline_results = []
    def save_timeline(**kwargs):
        result = timeline(**kwargs)
        purchased.update(saved.prepared.product_id for saved in result.payments)
        setup.timeline_results.append(result)
        return result
    setup.timeline.side_effect = save_timeline
    return setup


def test_required_slot_reservation_preserves_weekly_cap(required_payment_execution, payment_states, monkeypatch):
    setup = required_payment_execution
    target = Mock(return_value=2)
    monkeypatch.setattr(service, "determine_period_payment_budget", target)
    before = date(2026, 9, 25)
    release_day = date(2026, 9, 26)
    setup.records = [record(at(before), 30), record(at(before, hour=20), 30), record(at(release_day), 30)]
    def plan(**kwargs):
        start, _, session_id = kwargs["session_timing"]
        return [(start + timedelta(minutes=index + 1), session_id)
                for index in range(min(2, kwargs["remaining_payment_count"]))]
    setup.payment_times.side_effect = plan
    setup.run()
    state = payment_states[0]
    assert state.target_payment_count == state.actual_payment_count == 2
    assert state.remaining_payment_count == 0
    assert [entry.kwargs["remaining_payment_count"] for entry in setup.payment_times.call_args_list] == [1, 1]
    assert [entry.kwargs["session_timing"][0] for entry in setup.payment_times.call_args_list] == [at(before), at(release_day)]
    assert [entry.kwargs["payment_sequence_start"] for entry in setup.prepare_payments.call_args_list] == [1, 2]
    assert setup.timeline_results[0].payments[0].prepared.product_id in {3, 4}
    assert setup.timeline_results[1].payments == []
    assert setup.timeline_results[2].payments[0].prepared.product_id == 5
    assert state.required_refund_prepared_payment_sequence == 2
    assert state.next_payment_sequence == 3
    target.assert_called_once()


@pytest.mark.parametrize("source,expected_ids,expected_type,expected_code", [
    ("payment_error", {3, 4}, "diamond", None),
    ("balance_complaint", {5}, "gacha_pack", "ADENA_GACHA_PACK"),
])
def test_required_payment_is_prepared_when_ordinary_plan_is_empty(
    required_payment_execution, payment_states, monkeypatch, source, expected_ids, expected_type, expected_code,
):
    setup = required_payment_execution
    setup.arguments["required_refund_source"] = source
    start = at(date(2026, 9, 26), hour=12)
    setup.records = [record(start, 30)]
    setup.payment_times.return_value = []
    stage = setup.stage.side_effect
    def observe_stage(**kwargs):
        # 준비 직후에도 성공 횟수는 증가하지 않는다.
        assert payment_states[0].actual_payment_count == 0
        assert payment_states[0].required_payment_id is None
        assert payment_states[0].required_refund_prepared_payment_sequence == 1
        return stage(**kwargs)
    setup.stage.side_effect = observe_stage
    setup.run()
    setup.prepare_payments.assert_called_once()
    arguments = setup.prepare_payments.call_args.kwargs
    assert arguments["payment_times"] == [(start, 101)]
    assert arguments["required_first_product_type"] == expected_type
    assert arguments["required_first_product_code"] == expected_code
    saved = setup.timeline_results[0].payments[0]
    assert saved.prepared.product_id in expected_ids
    assert saved.prepared.paid_at == start
    assert payment_states[0].actual_payment_count == 1
    assert payment_states[0].required_payment_id == saved.payment_id
    assert setup.stage.call_args.kwargs["prepared_payments"] is setup.timeline.call_args.kwargs["prepared_payments"]


@pytest.mark.parametrize("source,expected_ids", [("payment_error", {3, 4}), ("balance_complaint", {5})])
def test_required_payment_converts_first_plan_without_adding_count(
    required_payment_execution, monkeypatch, source, expected_ids,
):
    setup = required_payment_execution
    setup.arguments["required_refund_source"] = source
    monkeypatch.setattr(service, "determine_period_payment_budget", Mock(return_value=2))
    start = at(date(2026, 9, 26), hour=12)
    setup.records = [record(start, 30)]
    original_plan = [(start + timedelta(minutes=2), 101), (start + timedelta(minutes=10), 101)]
    setup.payment_times.return_value = original_plan
    setup.run()
    assert original_plan == [(start + timedelta(minutes=2), 101), (start + timedelta(minutes=10), 101)]
    assert setup.prepare_payments.call_args.kwargs["payment_times"] == [(start, 101), original_plan[1]]
    prepared = setup.stage.call_args.kwargs["prepared_payments"]
    assert len(prepared) == 2 and prepared[0].product_id in expected_ids
    assert prepared[1].paid_at == original_plan[1][0]
    assert [payment.payment_sequence for payment in prepared] == [1, 2]
    assert "required_product_type" in setup.catalog_selection.call_args_list[0].kwargs
    assert "required_product_type" not in setup.catalog_selection.call_args_list[1].kwargs
    assert "required_product_code" not in setup.catalog_selection.call_args_list[1].kwargs


@pytest.mark.parametrize("session_timezone", [GAME_TIMEZONE, timezone.utc])
def test_adena_crossing_session_plans_from_release_before_first_constraint(
    required_payment_execution, monkeypatch, session_timezone,
):
    setup = required_payment_execution
    monkeypatch.setattr(service, "determine_period_payment_budget", Mock(return_value=2))
    release = at(date(2026, 9, 26), hour=10)
    start = release - timedelta(minutes=30)
    setup.records = [record(start.astimezone(session_timezone), 60)]
    def plan(**kwargs):
        planned_start, _, session_id = kwargs["session_timing"]
        return [(planned_start + timedelta(minutes=2), session_id),
                (planned_start + timedelta(minutes=5), session_id)]
    setup.payment_times.side_effect = plan
    setup.run()
    assert setup.payment_times.call_args.kwargs["session_timing"] == (release, release + timedelta(minutes=30), 101)
    assert setup.prepare_payments.call_args.kwargs["payment_times"] == [(release, 101), (release + timedelta(minutes=5), 101)]
    prepared = setup.stage.call_args.kwargs["prepared_payments"]
    assert prepared[0].product_id == 5 and prepared[0].paid_at == release
    assert setup.inserted[0]["started_at"] == start  # 실제 세션 시각은 변경하지 않는다.
    assert setup.inserted[0]["started_at"].tzinfo == session_timezone


def test_adena_release_at_normal_session_end_prepares_one_without_zero_duration_plan(
    required_payment_execution, payment_states,
):
    setup = required_payment_execution
    release = at(date(2026, 9, 26), hour=10)
    setup.records = [record(release - timedelta(minutes=30), 30)]
    setup.run()
    setup.payment_times.assert_not_called()
    assert setup.prepare_payments.call_args.kwargs["payment_times"] == [(release, 101)]
    assert setup.timeline_results[0].payments[0].prepared.product_id == 5
    assert payment_states[0].actual_payment_count == 1


@pytest.mark.parametrize("crash_seconds,cancelled", [(59, True), (60, True), (61, False)])
def test_crash_cancels_required_plan_and_reconnection_uses_new_sequence(
    required_payment_execution, payment_states, crash_seconds, cancelled,
):
    setup = required_payment_execution
    release = at(date(2026, 9, 26), hour=10)
    setup.records = [record(release - timedelta(minutes=1), 31)]
    setup.crashes = {0: crash_seconds}
    setup.behaviors = ["reconnect_within_10_minutes"]
    setup.run()
    first = setup.stage.call_args_list[0].kwargs["prepared_payments"][0]
    assert first.paid_at == release and first.payment_sequence == 1 and first.product_id == 5
    assert setup.timeline.call_args_list[0].kwargs["prepared_payments"][0] is first
    state = payment_states[0]
    if cancelled:
        assert setup.timeline_results[0].payments == []
        assert [entry.kwargs["payment_sequence_start"] for entry in setup.prepare_payments.call_args_list] == [1, 2]
        assert setup.timeline_results[1].payments[0].prepared.product_id == 5
        assert state.required_refund_prepared_payment_sequence == 2
        assert state.next_payment_sequence == 3
        assert state.required_payment_id == setup.timeline_results[1].payments[0].payment_id
    else:
        assert setup.timeline_results[0].payments[0].prepared is first
        setup.prepare_payments.assert_called_once()
        assert state.required_refund_prepared_payment_sequence == 1
        assert state.next_payment_sequence == 2
        assert state.required_payment_id == setup.timeline_results[0].payments[0].payment_id
    assert state.actual_payment_count == 1
    assert state.actual_payment_count <= state.target_payment_count


def test_live_required_preparation_is_not_repeated_and_normal_payments_use_remaining_cap(
    required_payment_execution, payment_states, monkeypatch,
):
    setup = required_payment_execution
    monkeypatch.setattr(service, "determine_period_payment_budget", Mock(return_value=3))
    day = date(2026, 9, 26)
    setup.records = [record(at(day), 30), record(at(day, hour=20), 30), record(at(day + timedelta(days=1)), 30)]
    def plan(**kwargs):
        start, _, session_id = kwargs["session_timing"]
        return [(start + timedelta(minutes=index + 1), session_id)
                for index in range(min(2, kwargs["remaining_payment_count"]))]
    setup.payment_times.side_effect = plan
    setup.run()
    assert [entry.kwargs["remaining_payment_count"] for entry in setup.payment_times.call_args_list] == [3, 1]
    assert setup.prepare_payments.call_count == 2
    assert "required_first_product_code" in setup.prepare_payments.call_args_list[0].kwargs
    assert "required_first_product_code" not in setup.prepare_payments.call_args_list[1].kwargs
    state = payment_states[0]
    assert state.actual_payment_count == state.target_payment_count == 3
    assert state.required_refund_prepared_payment_sequence == 1
    assert state.next_payment_sequence == 4


def test_required_preparation_failure_reserves_sequence_without_success(required_payment_execution, payment_states):
    setup = required_payment_execution
    setup.records = [record(at(date(2026, 9, 26)), 30)]
    error = ValueError("required product unavailable")
    setup.prepare_payments.side_effect = error
    with pytest.raises(ValueError) as caught:
        setup.run()
    assert caught.value is error
    state = payment_states[0]
    assert state.next_payment_sequence == 2
    assert state.required_refund_prepared_payment_sequence is None
    assert state.actual_payment_count == 0
    setup.stage.assert_not_called()
    assert setup.transaction.__exit__.call_args.args[1] is error


def test_missing_required_weekly_slot_is_reported_without_raising_cap(required_payment_execution, payment_states, monkeypatch):
    setup = required_payment_execution
    setup.records = [record(at(date(2026, 9, 26)), 30)]
    monkeypatch.setattr(service, "determine_period_payment_budget", Mock(return_value=0))
    with pytest.raises(RuntimeError, match="no available weekly slot"):
        setup.run()
    assert payment_states[0].target_payment_count == 0
    assert payment_states[0].next_payment_sequence == 1
    setup.payment_times.assert_not_called()
    setup.prepare_payments.assert_not_called()


def test_negative_payment_draw_still_prepares_required_without_time_redraw(required_payment_execution):
    from src.generators.payment_generator import generate_payment_times_for_session

    setup = required_payment_execution
    start = at(date(2026, 9, 26), hour=12)
    setup.records = [record(start, 30)]
    rng = Mock(spec=RANDOM_CLASS, wraps=RANDOM_CLASS(7))
    rng.random.return_value = .999
    setup.rng_factory.side_effect = lambda seed: rng
    setup.payment_times.side_effect = generate_payment_times_for_session
    setup.run()
    rng.random.assert_called_once()
    rng.uniform.assert_not_called()
    rng.choices.assert_called_once_with(population=["gacha_pack"], weights=[.35], k=1)
    assert setup.prepare_payments.call_args.kwargs["payment_times"] == [(start, 101)]
    assert setup.timeline_results[0].payments[0].prepared.product_id == 5


@pytest.mark.parametrize("failure_at", ["timeline", "confirmation"])
def test_required_payment_sql_error_propagates_to_owner_rollback(
    required_payment_execution, payment_states, failure_at,
):
    from sqlalchemy.exc import SQLAlchemyError

    setup = required_payment_execution
    setup.records = [record(at(date(2026, 9, 26)), 30)]
    error = SQLAlchemyError("payment INSERT failed" if failure_at == "timeline" else "product SELECT failed")
    if failure_at == "timeline":
        setup.timeline.side_effect = error
    else:
        setup.confirmation_product.side_effect = error
    with pytest.raises(SQLAlchemyError) as caught:
        setup.run()
    assert caught.value is error
    assert setup.transaction.__exit__.call_args.args[1] is error
    assert payment_states[0].required_payment_id is None
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


def test_confirmed_payment_id_remains_provisional_if_later_sql_save_fails(
    required_payment_execution, payment_states,
):
    from sqlalchemy.exc import SQLAlchemyError

    setup = required_payment_execution
    setup.records = [record(at(date(2026, 9, 26)), 30)]
    error = SQLAlchemyError("daily growth INSERT failed after payment confirmation")
    setup.growth.side_effect = error
    with pytest.raises(SQLAlchemyError) as caught:
        setup.run()
    assert caught.value is error
    assert payment_states[0].required_payment_id == setup.timeline_results[0].payments[0].payment_id
    # 메모리는 복원하지 않지만 owner는 반환하지 않고 사용자 transaction 전체를 rollback한다.
    assert setup.transaction.__exit__.call_args.args[1] is error
    setup.connection.commit.assert_not_called()


@pytest.mark.parametrize("source,payer", [
    ("payment_error", "low"), ("payment_error", "middle"), ("payment_error", "high"),
    ("balance_complaint", "middle"), ("balance_complaint", "high"),
])
def test_required_payment_final_check_allows_saved_payment_and_normal_transaction_exit(
    required_payment_execution, payment_states, source, payer,
):
    setup = required_payment_execution
    setup.arguments["required_refund_source"] = source
    setup.payer.return_value = payer
    setup.records = [record(at(date(2026, 9, 26), hour=12), 30)]
    def exit_transaction(exception_type, exception, traceback):
        assert exception_type is exception is traceback is None
        assert payment_states[0].required_payment_id == setup.timeline_results[0].payments[0].payment_id
        return False
    setup.transaction.__exit__.side_effect = exit_transaction
    assert setup.run() is None
    assert payment_states[0].payer_profile == payer
    setup.payer.assert_called_once_with(connection=setup.connection, user_id=1)
    setup.transaction.__exit__.assert_called_once_with(None, None, None)
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


@pytest.mark.parametrize("source", ["payment_error", "balance_complaint"])
@pytest.mark.parametrize("saved_but_ineligible", [False, True])
def test_required_payment_final_check_fails_after_all_days_and_rolls_back(
    required_payment_execution, payment_states, monkeypatch, source, saved_but_ineligible,
):
    setup = required_payment_execution
    setup.arguments["required_refund_source"] = source
    setup.records = [record(at(date(2026, 9, 26), hour=12), 30)]
    if saved_but_ineligible:
        monkeypatch.setattr(service, "is_eligible_refund_payment", Mock(return_value=False))
    else:
        timeline = setup.timeline.side_effect
        def omit_unsaved_payment(**kwargs):
            result = timeline(**kwargs)
            result.payments = []
            return result
        setup.timeline.side_effect = omit_unsaved_payment
    with pytest.raises(RuntimeError, match=f"required refund payment was not saved: user_id=1, refund_source={source}") as caught:
        setup.run()
    state = payment_states[0]
    assert state.required_refund_session_id == 101
    assert state.required_payment_id is None
    assert state.actual_payment_count == int(saved_but_ineligible)
    assert setup.sessions.call_count == 7
    setup.prepare_payments.assert_called_once()
    setup.growth.assert_called_once()
    setup.gacha.assert_called_once()
    assert setup.transaction.__exit__.call_args.args[:2] == (RuntimeError, caught.value)
    setup.connection.commit.assert_not_called()
    setup.connection.rollback.assert_not_called()


@pytest.mark.parametrize("source", ["additional", "unknown", ""])
def test_owner_rejects_non_required_sources_even_if_present_in_configuration(orchestration, monkeypatch, source):
    setup = orchestration
    setup.arguments.update(required_refund_source=source, end_date=DAY + timedelta(days=6))
    monkeypatch.setitem(service.REQUIRED_REFUND_PAYMENT_RULES, source, dict(product_type="diamond", product_code=None))
    with pytest.raises(ValueError, match="Unsupported required_refund_source"):
        setup.run()
    setup.rng_factory.assert_not_called()
    setup.engine.begin.assert_not_called()
    setup.payer.assert_not_called()


def test_required_payment_commit_failure_is_propagated_without_returning_success(required_payment_execution, payment_states):
    from sqlalchemy.exc import SQLAlchemyError

    setup = required_payment_execution
    setup.records = [record(at(date(2026, 9, 26)), 30)]
    error = SQLAlchemyError("required user commit failed")
    setup.transaction.__exit__.side_effect = error
    with pytest.raises(SQLAlchemyError) as caught:
        setup.run()
    assert caught.value is error
    assert payment_states[0].required_payment_id is not None
    setup.transaction.__exit__.assert_called_once_with(None, None, None)
