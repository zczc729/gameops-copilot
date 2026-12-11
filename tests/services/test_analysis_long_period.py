"""A continuous owner keeps budget, sequences, and first-Crash state after day 7."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services import data_generation_service as owner
from src.generators.crash_generator import determine_crash_probability
from src.generators.stage_attempt_generator import _is_stage_difficulty_incident_target
from src.generators.cs_generator import is_incident_c_cs_experience
from test_analysis_period_crash import (
    orchestration, payment_states, record, at, DAY, fake_payment_execution,
)


@pytest.mark.parametrize("days", [7, 8, 30, 90])
def test_period_bounds_keep_q_inclusive_h_exclusive(days):
    end = DAY + timedelta(days=days-1)
    context = SimpleNamespace(start_date=DAY, end_date=end)
    q, h = owner._analysis_period_bounds(context)

    assert h == at(end+timedelta(days=1), hour=0)
    assert q == h-timedelta(microseconds=1)
    assert owner._event_is_in_analysis_period(context, at(DAY, hour=0))
    assert owner._event_is_in_analysis_period(context, q)
    assert not owner._event_is_in_analysis_period(context, h)


@pytest.mark.parametrize("days", [8, 30, 90])
def test_week_boundary_does_not_reset_budget_sequences_or_first_crash_cache(
    orchestration, payment_states, monkeypatch, days,
):
    setup = orchestration
    setup.payer.return_value = "high"
    setup.arguments["end_date"] = DAY+timedelta(days=days-1)
    starts = [at(), at(DAY+timedelta(days=7))]
    setup.records = [record(start) for start in starts]
    setup.crashes = {0: 60, 2: 60}
    setup.behaviors = ["reconnect_within_10_minutes", "reconnect_within_10_minutes"]
    setup.cs.return_value = None
    budget = Mock(wraps=owner.determine_period_payment_budget)
    monkeypatch.setattr(owner, "determine_period_payment_budget", budget)
    fake_payment_execution(setup)

    def plan(**kwargs):
        start, _, sid = kwargs["session_timing"]
        offsets = [59, 60, 61] if start in starts else [0]
        return [(start+timedelta(seconds=offset), sid) for offset in offsets]

    setup.payment_times.side_effect = plan
    setup.run()

    budget.assert_called_once()
    assert budget.call_args.kwargs["day_count"] == days
    assert len(payment_states) == 1
    state = payment_states[0]
    assert state.actual_payment_count == 4 <= state.target_payment_count
    assert state.remaining_payment_count == state.target_payment_count-4
    assert [c.kwargs["payment_sequence_start"] for c in setup.prepare_payments.call_args_list] == [1, 4, 5, 8]
    assert state.next_payment_sequence == 9
    assert len(state.actual_session_timings) == 4
    assert set(state.event_plans) == {DAY+timedelta(days=i) for i in range(days)}
    assert state.crash_cs_ticket_checked
    setup.cs.assert_called_once()
    assert setup.link.call_count == 2
    setup.engine.begin.assert_called_once()


@pytest.mark.parametrize("days", [8, 30, 90])
def test_long_period_preserves_absolute_incident_times_and_rule_identity(
    orchestration, monkeypatch, days,
):
    setup = orchestration
    setup.arguments["end_date"] = DAY+timedelta(days=days-1)
    setup.records = [record(at())]
    setup.rule.update(starts_at=at(DAY-timedelta(days=4)), ends_at=at(DAY-timedelta(days=2), hour=18),
                      target_platform="ios", target_stage_id=3, target_version_id=2)
    setup.rule["parameter_config"].update(baseline_crash_probability=.01, incident_crash_probability=.18)
    balance = dict(incident_code="adena_balance_issue", starts_at=at(DAY-timedelta(days=4)),
                   ends_at=None, target_stage_id=None, target_platform=None, target_version_id=None,
                   parameter_config={"character_id": 8})
    rules = {"ios_stage_1_3_crash": setup.rule,
             "stage_1_4_difficulty_spike": setup.difficulty_rule, "adena_balance_issue": balance}
    before = deepcopy(rules)
    setup.incident.side_effect = lambda connection, code: rules[code]
    run = owner._run_daily_analysis_sessions
    contexts = []

    def daily(context, state, processing_date, sessions):
        contexts.append(context)
        return run(context, state, processing_date, sessions)

    monkeypatch.setattr(owner, "_run_daily_analysis_sessions", daily)
    setup.run()

    assert setup.incident.call_count == 3
    assert contexts[0].incident_rule is setup.rule
    assert contexts[0].difficulty_incident_rule is setup.difficulty_rule
    assert contexts[0].balance_incident_rule is balance
    for when in (at(), at(setup.arguments["end_date"])):
        assert determine_crash_probability("ios", 2, 3, when, setup.rule) == .01
        assert _is_stage_difficulty_incident_target(4, when, "ios", 2, setup.difficulty_rule)
        assert is_incident_c_cs_experience(dict(result="win", attempted_at=when, stage_id=3),
                                         [1, 2, 8], "ios", 2, balance)
    assert rules == before  # A/C have no end in the original policy; B has ended.
