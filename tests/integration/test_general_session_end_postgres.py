"""Actual owner: existing loss choices end normal Sessions through the shared D2 path."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, time, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.generators.mission_generator import MissionDecision
from src.services import data_generation_service as owner
from test_incident_a_behavior_postgres import episode
from test_analysis_refund_gap_completion_postgres import gap_owner
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_period_payment_postgres import (
    context, record, fixed_sessions, assert_ledger, canonical_state, set_payer,
)


@pytest.fixture
def general(episode, monkeypatch):
    g = episode
    monkeypatch.setattr(stage, 'select_stage_id_for_attempt', Mock(return_value=3))
    g.ends = []
    settle = owner._settle_analysis_natural_end
    def settled(c, state, runtime, session, at):
        value = settle(c, state, runtime, session, at)
        g.ends.append((session.session_id, at, runtime.stage_cursor.last_post_loss_action))
        return value
    monkeypatch.setattr(owner, '_settle_analysis_natural_end', settled)
    return g


def saved_session(g):
    with engine.connect() as c:
        row = c.execute(text('SELECT session_id,ended_at,end_reason FROM ops.sessions WHERE user_id=:uid AND started_at=:at'),
                        dict(uid=g.context.user_id, at=g.at)).one()
        attempts = c.execute(text('SELECT result,ended_at FROM ops.stage_attempts WHERE session_id=:sid ORDER BY ended_at'),
                             dict(sid=row.session_id)).all()
        assert_ledger(c, g.context.user_id)
        return row, attempts


@pytest.mark.parametrize('profile', ['light', 'normal', 'hardcore', 'churn_risk'])
def test_general_exit_uses_one_existing_choice_per_loss_and_one_settlement(general, profile):
    g = general
    g.context.arguments['user_profile'] = replace(g.context.arguments['user_profile'], player_type=profile)
    with engine.begin() as c:
        c.execute(text('UPDATE simulation.user_profiles SET player_type=:p WHERE user_id=:uid'), dict(p=profile, uid=g.context.user_id))
    g.run()
    row, attempts = saved_session(g)
    assert len(attempts) == stage.determine_post_loss_action.call_count == stage.determine_stage_battle_result.call_count == 3
    assert attempts[-1].result == 'loss' and row.ended_at == attempts[-1].ended_at == g.at + timedelta(seconds=180)
    assert row.end_reason == 'logout' and g.ends == [(row.session_id, row.ended_at, 'session_end')]
    assert not g.cs.called and all(value is None for _, value in g.seen)
    assert not owner.generate_and_save_daily_growth_action_with_connection.called
    assert not owner.generate_and_save_gacha_pull_results_with_connection.called


@pytest.mark.parametrize('outcome,action', [('loss', 'immediate_retry'), ('loss', 'growth_retry'), ('win', 'session_end'), ('interrupted', 'session_end')])
def test_without_actual_loss_and_selected_exit_original_end_remains(general, monkeypatch, outcome, action):
    g = general
    monkeypatch.setattr(stage, 'determine_stage_battle_result', Mock(return_value='loss' if outcome == 'interrupted' else outcome))
    if outcome == 'interrupted':
        monkeypatch.setattr(stage, 'apply_interrupted_stage_result', lambda **kw: 'interrupted')
    monkeypatch.setattr(stage, 'determine_post_loss_action', Mock(return_value=action))
    g.run()
    row, attempts = saved_session(g)
    assert row.ended_at == g.at + timedelta(minutes=30) and row.end_reason == 'logout'
    assert not g.ends and not g.cs.called
    assert stage.determine_post_loss_action.call_count == (len(attempts) if outcome == 'loss' else 0)


@pytest.mark.parametrize('offset', [120, 180, 181])
@pytest.mark.parametrize('bonus', [(1000, 0, 0), (0, 10, 0), (0, 0, 50)])
def test_before_equal_and_future_mission_keep_original_times_and_rewards(general, monkeypatch, offset, bonus):
    g = general
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(owner, 'plan_mission_decision', Mock(return_value=MissionDecision('completed', *bonus)))
    monkeypatch.setattr(owner, 'generate_daily_mission_completed_at', lambda **kw: g.at + timedelta(seconds=offset))
    g.run()
    row, _ = saved_session(g)
    with engine.connect() as c:
        actual = c.execute(text('SELECT status,completed_at,reward_gold,reward_material,account_exp,reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid'), dict(uid=g.context.user_id)).one()
        assert actual == (('completed', g.at + timedelta(seconds=offset), *bonus, 1) if offset <= 180 else ('started', None, 0, 0, 0, 0))
        assert c.execute(text('SELECT count(*) FROM ops.resource_transactions WHERE session_id=:sid AND occurred_at>:at'), dict(sid=row.session_id, at=row.ended_at)).scalar_one() == 0
    assert owner.plan_mission_decision.call_count == 1


@pytest.mark.parametrize('same_end', [False, True])
def test_terminal_payment_survives_future_payment_cancelled_and_equal_end_daily_preserved(general, monkeypatch, same_end):
    from src.services import payment_service
    g = general
    if same_end:
        g.sessions[:] = [record(g.context, g.at, 3)]
    set_payer(g.context, 'high')
    monkeypatch.setattr(owner, 'determine_period_payment_budget', Mock(return_value=3))
    monkeypatch.setattr(owner, 'should_generate_additional_refund', lambda *args: False)
    monkeypatch.setattr(payment_service, 'select_payment_product_type', lambda **kw: 'diamond')
    times = (0, 120, 180) if same_end else (0, 180, 181)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw:
        [(g.at + timedelta(seconds=s), kw['session_timing'][2]) for s in times])
    timelines = []
    finalize = owner._finalize_analysis_timeline
    def finalized(**kwargs):
        result = finalize(**kwargs); timelines.append(result); return result
    monkeypatch.setattr(owner, '_finalize_analysis_timeline', finalized)
    g.run()
    saved_session(g)
    with engine.connect() as c:
        assert c.execute(text('SELECT paid_at FROM ops.payments WHERE user_id=:uid ORDER BY paid_at'), dict(uid=g.context.user_id)).scalars().all() == [g.at + timedelta(seconds=s) for s in times if s <= 180]
    assert [p.paid_at for p in timelines[0].cancelled_payments] == ([] if same_end else [g.at + timedelta(seconds=181)])
    assert owner.generate_and_save_daily_growth_action_with_connection.call_count == int(same_end)
    assert owner.generate_and_save_gacha_pull_results_with_connection.call_count == int(same_end)


@pytest.mark.parametrize('boundary', ['midnight', 'e1-before', 'e1-at'])
def test_midnight_and_e1_preserve_only_actual_period_participation(general, monkeypatch, boundary):
    g = general
    if boundary == 'midnight':
        g.at = g.at.replace(hour=23, minute=57)
    else:
        horizon = datetime.combine(g.context.arguments['end_date'] + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
        g.at = horizon - timedelta(seconds=181 if boundary == 'e1-before' else 180)
    g.sessions[:] = [record(g.context, g.at, 30)]
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(owner, 'plan_mission_decision', Mock(return_value=MissionDecision('started')))
    g.run()
    row, _ = saved_session(g)
    assert row.ended_at == g.at + timedelta(seconds=180)
    with engine.connect() as c:
        assert c.execute(text('SELECT mission_date,status FROM ops.daily_mission_events WHERE user_id=:uid'), dict(uid=g.context.user_id)).all() == [(g.at.date(), 'started')]


def test_crash_after_previous_loss_does_not_reuse_stale_action(general, monkeypatch):
    g = general
    monkeypatch.setattr(stage, 'should_generate_crash', Mock(side_effect=[False, True]))
    monkeypatch.setattr(stage, 'determine_post_loss_action', Mock(return_value='immediate_retry'))
    monkeypatch.setattr(owner, 'select_post_crash_behavior', Mock(return_value='stop_playing_same_day'))
    g.run()
    row, attempts = saved_session(g)
    assert [a.result for a in attempts] == ['loss', 'interrupted']
    assert row.end_reason == 'crash' and row.ended_at == attempts[-1].ended_at
    assert not g.ends and stage.determine_post_loss_action.call_count == 1


def test_later_session_mission_retains_proved_prefix_after_current_exit(general, monkeypatch):
    g = general
    later = g.at + timedelta(hours=2)
    g.sessions[:] = [record(g.context, g.at, 30), record(g.context, later, 30)]
    monkeypatch.setattr(stage, 'determine_post_loss_action', Mock(return_value='session_end'))
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(owner, 'plan_mission_decision', Mock(return_value=MissionDecision('completed', reward_gold=1000)))
    monkeypatch.setattr(owner, 'generate_daily_mission_completed_at', lambda **kw: later + timedelta(seconds=30))
    g.run()
    with engine.connect() as c:
        assert c.execute(text('SELECT started_at,ended_at FROM ops.sessions WHERE user_id=:uid AND started_at>=:at ORDER BY started_at'), dict(uid=g.context.user_id, at=g.at)).all() == [(at, at + timedelta(seconds=60)) for at in (g.at, later)]
        assert c.execute(text('SELECT completed_at FROM ops.daily_mission_events WHERE user_id=:uid'), dict(uid=g.context.user_id)).scalar_one() == later + timedelta(seconds=30)
        assert_ledger(c, g.context.user_id)


def test_midnight_exit_keeps_unsealed_refund_unattempted_at_original_candidate(inside, monkeypatch):
    g = inside
    g.current_payments = False
    g.candidate = datetime.combine(g.start.date() + timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)
    g.second = g.candidate - timedelta(seconds=60)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 20)]
    g.rows[0]['ended_at'] = g.start + timedelta(seconds=30)
    monkeypatch.setattr(stage, 'determine_stage_attempt_duration', lambda **kw: 60)
    monkeypatch.setattr(stage, 'select_stage_id_for_attempt', Mock(return_value=3))
    monkeypatch.setattr(stage, 'determine_post_loss_action', Mock(return_value='session_end'))
    g.run()
    plan = g.seen.states[0].refund_plans[0]
    assert plan.prepared_request.completion_candidate_at == g.candidate and not plan.completion_attempted
    assert not g.complete_calls
    with engine.connect() as c:
        assert c.execute(text('SELECT ended_at,end_reason FROM ops.sessions WHERE user_id=:uid AND started_at=:at'), dict(uid=g.context.user_id, at=g.second)).one() == (g.candidate, 'logout')
        assert c.execute(text('SELECT r.status,r.completed_at FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'), dict(uid=g.context.user_id)).one() == ('approved', None)
        assert_ledger(c, g.context.user_id)


@pytest.mark.parametrize('failure', ['settlement', 'after-update'])
def test_error_rolls_back_entire_user_including_session_and_economics(general, monkeypatch, failure):
    from src.services import payment_service
    g = general
    set_payer(g.context, 'high')
    monkeypatch.setattr(owner, 'determine_period_payment_budget', Mock(return_value=3))
    monkeypatch.setattr(owner, 'should_generate_additional_refund', lambda *args: False)
    monkeypatch.setattr(payment_service, 'select_payment_product_type', lambda **kw: 'diamond')
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw:
        [(g.at + timedelta(seconds=s), kw['session_timing'][2]) for s in (0, 180, 181)])
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(owner, 'plan_mission_decision', Mock(return_value=MissionDecision('completed', account_exp=50)))
    monkeypatch.setattr(owner, 'generate_daily_mission_completed_at', lambda **kw: g.at + timedelta(seconds=180))
    def fail(c, *args, **kwargs):
        connection = c.connection if failure == 'settlement' else c
        connection.execute(text('SELECT general_exit_injected_failure'))
    monkeypatch.setattr(owner, '_settle_analysis_natural_end' if failure == 'settlement' else '_close_incremental_stage_records', fail)
    with engine.connect() as c: before = canonical_state(c, g.context.user_id)
    with pytest.raises(DBAPIError): g.run()
    with engine.connect() as c:
        assert canonical_state(c, g.context.user_id) == before
        assert c.execute(text('SELECT count(*) FROM ops.payments WHERE user_id=:uid'), dict(uid=g.context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('seed', [7, 1729])
def test_real_general_exit_policy_reproduces_saved_data_and_rng(context, monkeypatch, seed):
    arguments = {**context.arguments, 'mission_policy_enabled': True,
                 'user_profile': replace(context.arguments['user_profile'], random_seed=seed)}
    streams, snapshots = [], []
    actual_random = random.Random
    def rng(value):
        stream = actual_random(value); streams.append(stream); return stream
    @contextmanager
    def rollback_run():
        with engine.connect() as c:
            tx = c.begin()
            try:
                yield c
                c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                snapshots.append(canonical_state(c, context.user_id))
                assert_ledger(c, context.user_id)
            finally: tx.rollback()
    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=rollback_run))
    monkeypatch.setattr(owner.random, 'Random', rng)
    for _ in range(2): owner.generate_and_save_user_analysis_period(**arguments)
    assert snapshots[0] == snapshots[1] and streams[0].getstate() == streams[1].getstate()
