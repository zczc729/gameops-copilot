"""사용자별 실제 7일 owner와 Payment/Stage/Mission/Growth/Gacha 저장을 검증한다."""

import hashlib
import json
import random
from dataclasses import replace
from contextlib import contextmanager
from collections import Counter
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.session_models import SessionUserProfile
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id, fetch_required_exp_by_level, fetch_stage_configs_by_id,
)
from src.repositories.session_repository import fetch_game_versions
from src.generators.session_generator import select_game_version_id
from src.services import data_generation_service as owner
from src.generators import stage_attempt_generator as stage_generator
from src.generators import gacha_generator
from src.generators.payment_generator import determine_seven_day_payment_count
from src.services import payment_service, analysis_session_timeline_service, growth_action_service, gacha_service

START = date(2026, 9, 25)
END = START + timedelta(days=6)
RANDOM_CLASS = random.Random


@pytest.fixture
def context(postgres_sample):
    uid, other = postgres_sample
    with engine.begin() as connection:
        for user_id in (uid, other):
            connection.execute(text("""
                INSERT INTO simulation.user_profiles(user_id,player_type,payer_profile,
                    login_probability,failure_sensitivity,crash_sensitivity,random_seed)
                VALUES (:uid,'normal','non_payer',0.82,0.5,0.5,1729)
            """), dict(uid=user_id))
    value = SimpleNamespace(user_id=uid, other_id=other, arguments=dict(
        mission_policy_enabled=False,  # Preserve the ticket-only engine/RNG reference.
        user_profile=SessionUserProfile(uid, 'ios', 'normal', .82, 1729),
        start_date=START, end_date=END, stage_configs_by_id=fetch_stage_configs_by_id(),
        required_exp_by_level=fetch_required_exp_by_level(),
        characters_by_id=fetch_character_configs_by_id(), game_versions=fetch_game_versions(),
    ))
    try:
        yield value
    finally:
        with engine.begin() as connection:
            for user_id in (uid, other):
                connection.execute(text('''DELETE FROM ops.refunds WHERE payment_id IN
                    (SELECT payment_id FROM ops.payments WHERE user_id=:uid)'''), dict(uid=user_id))
                connection.execute(text('DELETE FROM ops.cs_tickets WHERE user_id=:uid'), dict(uid=user_id))
                connection.execute(text('DELETE FROM ops.crash_events WHERE user_id=:uid'), dict(uid=user_id))
                connection.execute(text('DELETE FROM ops.payments WHERE user_id=:uid'), dict(uid=user_id))
                connection.execute(text('''DELETE FROM ops.stage_party_members WHERE stage_attempt_id IN
                    (SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
                     WHERE s.user_id=:uid)'''), dict(uid=user_id))
                connection.execute(text('DELETE FROM ops.stage_attempts WHERE session_id IN (SELECT session_id FROM ops.sessions WHERE user_id=:uid)'), dict(uid=user_id))
                connection.execute(text('DELETE FROM simulation.user_profiles WHERE user_id=:uid'), dict(uid=user_id))


def canonical_state(connection, uid):
    """생성 ID/저장 순서를 제외하고 시각·판정·비용·잔액·전투력을 비교한다."""
    queries = {
        'sessions': 'SELECT game_version_id,started_at,ended_at,end_reason FROM ops.sessions WHERE user_id=:uid ORDER BY started_at',
        'attempts': '''SELECT a.stage_id,a.attempted_at,a.ended_at,a.result,a.user_power_snapshot,
            a.recommended_power_snapshot,a.is_first_attempt,a.attempt_number,a.stamina_spent
            FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid ORDER BY a.attempted_at''',
        'party': '''SELECT a.attempted_at,p.slot_number,c.character_id,p.character_power_snapshot
            FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
            JOIN ops.sessions s USING(session_id) JOIN ops.user_characters c USING(user_character_id)
            WHERE s.user_id=:uid ORDER BY a.attempted_at,p.slot_number''',
        'growth': '''SELECT c.character_id,g.growth_type,g.power_before,g.power_after,g.power_delta,g.occurred_at
            FROM ops.growth_events g JOIN ops.user_characters c USING(user_character_id)
            WHERE g.user_id=:uid ORDER BY g.occurred_at,g.growth_event_id''',
        'missions': 'SELECT mission_date,status,completed_at,reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid ORDER BY mission_date',
        'gacha': 'SELECT pulled_at,result_character_id,is_duplicate,breakthrough_level_after FROM ops.gacha_pulls WHERE user_id=:uid ORDER BY pulled_at,gacha_pull_id',
        'resources': 'SELECT resource_type,amount_delta,balance_after,transaction_type,occurred_at FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_type,occurred_at,resource_transaction_id',
        'balances': 'SELECT resource_type,balance,updated_at FROM ops.user_resources WHERE user_id=:uid ORDER BY resource_type',
        'user': 'SELECT current_stage_id,current_power,account_level,account_exp_total FROM ops.users WHERE user_id=:uid',
        'characters': 'SELECT character_id,acquired_at,breakthrough_level,power_contribution FROM ops.user_characters WHERE user_id=:uid ORDER BY character_id',
        'crashes': 'SELECT game_version_id,occurred_at,crash_code,reconnected_at FROM ops.crash_events WHERE user_id=:uid ORDER BY occurred_at',
        # non_payer 기준값을 보존하기 위해 결제 행은 아래 별도 검증에서 조회한다.
    }
    return {name: [tuple(row) for row in connection.execute(text(query), dict(uid=uid))]
            for name, query in queries.items()}


@pytest.mark.parametrize('seed', [7, 1729])
def test_non_payer_without_difficulty_or_general_adjustments_preserves_revisit_reference_rng(context, monkeypatch, seed):
    # Preserve every original Stage/economy reference hash. The new general
    # policy is verified separately using actual SQL, owner data and RNG.
    from analysis_owner_timeline_support import prepare_empty_general_login
    monkeypatch.setattr(owner, 'prepare_general_login_decision_with_connection', prepare_empty_general_login)
    # Keep the pre-5-4C-7-10 Stage/RNG reference scoped to its original Session
    # schedule. Actual selected exits and reproducibility are tested separately.
    monkeypatch.setattr(owner, '_settle_analysis_natural_end', lambda *args: None)
    # Keep this original Stage/RNG hash scoped to its original actions. The
    # enabled free policy has separate actual-owner reproducibility coverage.
    monkeypatch.setattr(owner, '_try_analysis_free_gacha', lambda *args: None)
    # 난이도 사건을 비활성화하고 C안 일정과 현재 Stage 재방문 정책을 검증한다.
    # 활성 사건의 실제 master/저장/재현성은 아래 별도 테스트에서 검증한다.
    fetch_rule = owner.fetch_crash_incident_rule
    def inactive_difficulty(connection, code):
        rule = fetch_rule(connection, code)
        return {**rule, 'starts_at': datetime(2027, 1, 1, tzinfo=GAME_TIMEZONE)} if code == 'stage_1_4_difficulty_spike' else rule
    monkeypatch.setattr(owner, 'fetch_crash_incident_rule', inactive_difficulty)
    rngs = []
    def factory(value):
        rng = RANDOM_CLASS(value)
        rngs.append(rng)
        return rng
    observations = []
    @contextmanager
    def rollback_run():
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                yield connection
                connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                observations.append(canonical_state(connection, context.user_id))
            finally:
                transaction.rollback()
    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=rollback_run))
    monkeypatch.setattr(owner.random, 'Random', factory)
    arguments = {**context.arguments, 'user_profile': SessionUserProfile(context.user_id, 'ios', 'normal', .82, seed)}
    for _ in range(2):
        owner.generate_and_save_user_analysis_period(**arguments)
    assert len(rngs) == len(observations) == 2
    assert observations[0] == observations[1]
    assert rngs[0].getstate() == rngs[1].getstate()
    data_digest = hashlib.sha256(json.dumps(observations[0], default=str, sort_keys=True).encode()).hexdigest()
    rng_digest = hashlib.sha256(repr(rngs[0].getstate()).encode()).hexdigest()
    # C안 master에서 전체 기클리어 Stage 반복과 최종 클리어 후 전환을 적용한 결과.
    # seed 7은 최종 클리어 후 choice로 RNG 상태도 바뀌며, seed 1729는
    # 반복 대상·보상만 바뀌고 최종 RNG 상태는 유지된다. 생성 ID 등은 제외했다.
    expected = {
        7: ('838d1b1376395b9a08e58439f3f45e13a8056f60eaa05be897342483809c190d',
            'b6cd2f041b4a46b16f3c26a2f5bbf76cc6f4cfb218ce92d5bf26d0fa7915b83c'),
        1729: ('3b49476bcaddf845a36ef59f96be56e9f6b2e5a72298a079189e10dcb29f8097',
               '767e2fd0f00fb21af61dca6daa0c34d6323bc26d19e86aaabf71826650c6cbb5'),
    }
    assert (data_digest, rng_digest) == expected[seed]


def set_payer(context, payer, seed=7):
    with engine.begin() as connection:
        connection.execute(text('UPDATE simulation.user_profiles SET payer_profile=:payer,random_seed=:seed WHERE user_id=:uid'),
                           dict(uid=context.user_id, payer=payer, seed=seed))
    context.arguments['user_profile'] = SessionUserProfile(context.user_id, 'ios', 'normal', .82, seed)


def observe(monkeypatch):
    seen = SimpleNamespace(states=[], results=[], connections=[], rngs=[], prepared=[], stage_payments=[])
    daily, save = owner._run_daily_analysis_sessions, owner._finalize_analysis_timeline
    prepare, stage = owner.prepare_payment_records_with_connection, owner.prepare_stage_session_with_connection
    incremental_stage = owner._prepare_incremental_stage_session_with_connection
    def run_day(context, state, processing_date, sessions):
        if not any(item is state for item in seen.states):
            seen.states.append(state)
        seen.connections.append(context.connection)
        seen.rngs.append(context.rng)
        return daily(context, state, processing_date, sessions)
    def save_timeline(**kwargs):
        result = save(**kwargs)
        seen.results.append(result)
        assert kwargs['connection'] is seen.connections[0]
        return result
    def prepare_payments(**kwargs):
        assert kwargs['connection'] is seen.connections[0]
        assert kwargs['rng'] is seen.rngs[0]
        records = prepare(**kwargs)
        seen.prepared.extend(records)
        return records
    def prepare_stage(**kwargs):
        assert kwargs['connection'] is seen.connections[0]
        assert kwargs['rng'] is seen.rngs[0]
        seen.stage_payments.extend(kwargs.get('prepared_payments', ()))
        return stage(**kwargs)
    def prepare_incremental_stage(**kwargs):
        assert kwargs['connection'] is seen.connections[0]
        assert kwargs['rng'] is seen.rngs[0]
        seen.stage_payments.extend(kwargs.get('prepared_payments', ()))
        return incremental_stage(**kwargs)
    monkeypatch.setattr(owner, '_run_daily_analysis_sessions', run_day)
    monkeypatch.setattr(owner, '_finalize_analysis_timeline', save_timeline)
    monkeypatch.setattr(owner, 'prepare_payment_records_with_connection', prepare_payments)
    monkeypatch.setattr(owner, 'prepare_stage_session_with_connection', prepare_stage)
    monkeypatch.setattr(owner, '_prepare_incremental_stage_session_with_connection', prepare_incremental_stage)
    return seen


def assert_ledger(connection, uid):
    assert connection.execute(text('''WITH ledger AS (
        SELECT balance_after,SUM(amount_delta) OVER(PARTITION BY resource_type
            ORDER BY occurred_at,resource_transaction_id ROWS UNBOUNDED PRECEDING) AS by_time
        FROM ops.resource_transactions WHERE user_id=:uid)
        SELECT COUNT(*) FROM ledger WHERE balance_after<>by_time OR by_time<0'''), dict(uid=uid)).scalar_one() == 0
    times = connection.execute(text('SELECT occurred_at FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_transaction_id'), dict(uid=uid)).scalars().all()
    assert times == sorted(times)
    assert connection.execute(text('''SELECT COUNT(*) FROM ops.user_resources r WHERE user_id=:uid AND
        (balance<>(SELECT SUM(amount_delta) FROM ops.resource_transactions t WHERE t.user_id=r.user_id AND t.resource_type=r.resource_type)
         OR updated_at<>(SELECT MAX(occurred_at) FROM ops.resource_transactions t WHERE t.user_id=r.user_id AND t.resource_type=r.resource_type))'''), dict(uid=uid)).scalar_one() == 0
    powers = connection.execute(text('SELECT power_before,power_after,power_delta FROM ops.growth_events WHERE user_id=:uid ORDER BY occurred_at,growth_event_id'), dict(uid=uid)).all()
    power = 900
    for before, after, delta in powers:
        assert before == power and after == before + delta
        power = after
    assert connection.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid'), dict(uid=uid)).scalar_one() == power


@pytest.mark.parametrize('payer', ['low', 'middle', 'high'])
def test_real_seven_day_payer_flow_reproducibility_bounds_and_user_isolation(context, monkeypatch, payer):
    set_payer(context, payer)
    seen = observe(monkeypatch)
    with engine.connect() as connection:
        other = canonical_state(connection, context.other_id)
    outputs = []
    @contextmanager
    def replay():
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                yield connection
                connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                assert_ledger(connection, context.user_id)
                data = canonical_state(connection, context.user_id)
                payments = connection.execute(text('SELECT product_id,paid_at,amount_krw,status FROM ops.payments WHERE user_id=:uid ORDER BY paid_at,payment_id'), dict(uid=context.user_id)).all()
                assert payments
                outputs.append((data, payments, seen.rngs[-1].getstate()))
                assert canonical_state(connection, context.other_id) == other
                state = seen.states[-1]
                assert 0 < len(payments) == state.actual_payment_count <= state.target_payment_count
                assert state.next_payment_sequence - 1 == len([p for p in seen.prepared if p in seen.stage_payments])
                assert connection.execute(text('''SELECT COUNT(*) FROM ops.resource_transactions t
                    LEFT JOIN ops.payments p ON p.payment_id=t.reference_id AND p.user_id=t.user_id
                    WHERE t.user_id=:uid AND t.transaction_type='payment_grant'
                      AND (p.payment_id IS NULL OR t.reference_type<>'payment' OR t.occurred_at<>p.paid_at OR t.session_id IS NULL)'''), dict(uid=context.user_id)).scalar_one() == 0
            finally:
                transaction.rollback()
    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=replay))
    period_budget = owner.determine_period_payment_budget

    def legacy_budget(*, payer_profile, day_count, rng):
        assert day_count == 7
        return determine_seven_day_payment_count(payer_profile, rng)

    # Compare the legacy initializer against the new path, including all later
    # SQL behavior and the final shared RNG state; keep the original bounds.
    for initializer in (legacy_budget, period_budget):
        monkeypatch.setattr(owner, 'determine_period_payment_budget', initializer)
        seen.prepared.clear()
        seen.stage_payments.clear()
        seen.connections.clear()
        seen.rngs.clear()
        owner.generate_and_save_user_analysis_period(**context.arguments)
    assert outputs[0] == outputs[1]
    assert len(seen.states) == 2 and seen.states[0] is not seen.states[1]


def fixed_sessions(context, monkeypatch, records):
    """시각만 고정하고 실제 Session INSERT/Stage/원장/일일 Service를 사용한다."""
    def generate(**kwargs):
        return [row.copy() for row in records if row['started_at'].date() == kwargs['start_date']]
    monkeypatch.setattr(owner, 'generate_session_records_for_user', generate)
    context.arguments.update(start_date=date(2026, 9, 30), end_date=date(2026, 10, 6))


def record(context, start, minutes=30):
    return dict(user_id=context.user_id, platform='ios',
                game_version_id=select_game_version_id('ios',start,context.arguments['game_versions']),
                started_at=start, ended_at=start+timedelta(minutes=minutes), end_reason='logout')


@pytest.mark.parametrize('started_at, version_id, probability', [
    (datetime(2026, 9, 26, 9, 59, 30, tzinfo=GAME_TIMEZONE), 1, .01),
    (datetime(2026, 9, 26, 10, tzinfo=GAME_TIMEZONE), 2, .18),
    (datetime(2026, 9, 28, 17, 58, 59, tzinfo=GAME_TIMEZONE), 2, .18),
    (datetime(2026, 9, 28, 17, 59, tzinfo=GAME_TIMEZONE), 2, .01),
    (datetime(2026, 9, 28, 17, 59, 30, tzinfo=GAME_TIMEZONE), 2, .01),
    (datetime(2026, 9, 28, 18, tzinfo=GAME_TIMEZONE), 3, .01),
])
def test_crash_c_schedule_reaches_owner_and_committed_session_at_boundaries(
    context, monkeypatch, started_at, version_id, probability,
):
    """실제 master/사건을 사용해 owner의 버전·Crash 시각 전달과 저장을 확인한다."""
    fixed_sessions(context, monkeypatch, [record(context, started_at)])
    context.arguments.update(start_date=START, end_date=END)
    monkeypatch.setattr(stage_generator, 'determine_stage_attempt_count', Mock(return_value=1))
    monkeypatch.setattr(stage_generator, 'select_stage_id_for_attempt', Mock(return_value=3))
    monkeypatch.setattr(stage_generator, 'determine_stage_attempt_duration', Mock(return_value=60))
    monkeypatch.setattr(stage_generator, 'generate_stage_attempt_timing',
                        Mock(return_value=(started_at, started_at + timedelta(seconds=60))))
    scope = Mock(wraps=stage_generator.determine_crash_probability)
    sample = Mock(return_value=False)
    monkeypatch.setattr(stage_generator, 'determine_crash_probability', scope)
    monkeypatch.setattr(stage_generator, 'should_generate_crash', sample)
    monkeypatch.setattr(stage_generator, 'determine_stage_battle_result', Mock(return_value='win'))
    monkeypatch.setattr(owner, 'generate_and_save_daily_growth_action_with_connection', Mock(return_value=None))
    monkeypatch.setattr(owner, 'generate_and_save_gacha_pull_results_with_connection', Mock(return_value=None))
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert scope.call_count == sample.call_count == 1
    assert scope.call_args.kwargs['occurred_at'] == started_at + timedelta(seconds=60)
    assert scope.call_args.kwargs['game_version_id'] == version_id
    assert sample.call_args.kwargs['crash_probability'] == probability
    with engine.connect() as connection:
        rows = connection.execute(text('''SELECT s.game_version_id,s.started_at,a.ended_at,a.result
            FROM ops.sessions s JOIN ops.stage_attempts a USING(session_id)
            WHERE s.user_id=:uid AND s.started_at=:start'''),
            dict(uid=context.user_id, start=started_at)).all()
        assert [tuple(row) for row in rows] == [
            (version_id, started_at, started_at + timedelta(seconds=60), 'win')]
        connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))


def configure_difficulty_sessions(context, monkeypatch, stage_id, platform='ios', after_only=False):
    """실제 owner/Stage/원장은 사용하고 사건 전후 관측 시각과 도전 대상만 고정한다."""
    starts = [datetime(2026, 9, 26, 22, tzinfo=GAME_TIMEZONE),
              datetime(2026, 9, 27, 10, tzinfo=GAME_TIMEZONE)]
    if after_only:
        starts = starts[1:]
    with engine.begin() as connection:
        connection.execute(text('UPDATE ops.users SET platform=:platform,current_stage_id=:stage WHERE user_id=:uid'),
                           dict(uid=context.user_id, platform=platform, stage=stage_id))
        for session_id, started_at in connection.execute(text('SELECT session_id,started_at FROM ops.sessions WHERE user_id=:uid'), dict(uid=context.user_id)):
            connection.execute(text('UPDATE ops.sessions SET platform=:platform,game_version_id=:version WHERE session_id=:sid'),
                               dict(sid=session_id, platform=platform,
                                    version=select_game_version_id(platform,started_at,context.arguments['game_versions'])))
    context.arguments['user_profile'] = SessionUserProfile(context.user_id, platform, 'normal', .82, 1729)
    records = [dict(user_id=context.user_id, platform=platform,
                    game_version_id=select_game_version_id(platform,start,context.arguments['game_versions']),
                    started_at=start, ended_at=start+timedelta(minutes=30), end_reason='logout') for start in starts]
    fixed_sessions(context, monkeypatch, records)
    context.arguments.update(start_date=START, end_date=END)
    monkeypatch.setattr(stage_generator, 'determine_stage_attempt_count', Mock(return_value=1))
    monkeypatch.setattr(stage_generator, 'select_stage_id_for_attempt', Mock(return_value=stage_id))
    monkeypatch.setattr(stage_generator, 'determine_post_loss_action', Mock(return_value='session_end'))
    monkeypatch.setattr(stage_generator, 'should_generate_crash', Mock(return_value=False))
    monkeypatch.setattr(owner, 'generate_and_save_daily_growth_action_with_connection', Mock(return_value=None))
    monkeypatch.setattr(owner, 'generate_and_save_gacha_pull_results_with_connection', Mock(return_value=None))
    return starts


@pytest.mark.parametrize('stage_id', [3, 4])
@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_actual_difficulty_seed_reaches_owner_probability_and_committed_snapshot(context, monkeypatch, stage_id, platform):
    starts = configure_difficulty_sessions(context, monkeypatch, stage_id, platform)
    calculate = stage_generator.calculate_base_win_probability
    probability = Mock(wraps=calculate)
    monkeypatch.setattr(stage_generator, 'calculate_base_win_probability', probability)
    modifier = Mock(wraps=stage_generator.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage_generator, 'apply_enemy_attack_win_probability_modifier', modifier)
    battle = Mock(wraps=stage_generator.determine_stage_battle_result)
    monkeypatch.setattr(stage_generator, 'determine_stage_battle_result', battle)
    master = context.arguments['stage_configs_by_id'][stage_id]
    with engine.connect() as connection:
        rule = owner.fetch_crash_incident_rule(connection, 'stage_1_4_difficulty_spike')
        assert rule['starts_at'] == datetime(2026, 9, 27, tzinfo=GAME_TIMEZONE)
        assert rule['target_stage_id'] == 4 and rule['ends_at'] is None
        assert rule['target_platform'] is rule['target_version_id'] is None
        assert rule['parameter_config']['recommended_power_multiplier'] == 1.2
        assert rule['parameter_config']['enemy_attack_multiplier'] == 1.25
    owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as connection:
        rows = connection.execute(text('''SELECT a.attempted_at,a.user_power_snapshot,a.recommended_power_snapshot
            FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid ORDER BY a.attempted_at'''), dict(uid=context.user_id)).all()
        assert len(rows) == 2
        expected = [master.base_recommended_power,
                    round(master.base_recommended_power * 1.2) if stage_id == 4 else master.base_recommended_power]
        assert [row.recommended_power_snapshot for row in rows] == expected
        assert [row.attempted_at.date() for row in rows] == [when.date() for when in starts]
        assert [call.kwargs for call in probability.call_args_list] == [
            dict(user_power=row.user_power_snapshot, recommended_power=power) for row,power in zip(rows,expected)]
        # 실제 DB seed → owner → Stage → 승패 RNG 경로에 전달한 확률을 검증한다.
        # 이 fixture 파티에는 ADENA가 없고 첫 전투는 사건 전이다.
        base = [calculate(row.user_power_snapshot, power) for row,power in zip(rows,expected)]
        expected_probabilities = [base[0],
            base[1] / (base[1] + 1.25 * (1 - base[1])) if stage_id == 4 else base[1]]
        assert [call.kwargs['win_probability'] for call in battle.call_args_list] == pytest.approx(expected_probabilities)
        if stage_id == 4:
            modifier.assert_called_once_with(base_win_probability=base[1], enemy_attack_multiplier=1.25)
        else:
            modifier.assert_not_called()
        assert_ledger(connection, context.user_id)
        assert connection.execute(text('SELECT base_recommended_power FROM ops.stages WHERE stage_id=:sid'), dict(sid=stage_id)).scalar_one() == master.base_recommended_power
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
            JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid'''), dict(uid=context.user_id)).scalar_one() == 6


def test_difficulty_owner_same_seed_replays_identical_sql_and_rng(context, monkeypatch):
    configure_difficulty_sessions(context, monkeypatch, 4)
    observations, rngs = [], []
    def factory(seed):
        rng = RANDOM_CLASS(seed)
        rngs.append(rng)
        return rng
    @contextmanager
    def rollback_run():
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                yield connection
                connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                observations.append(canonical_state(connection, context.user_id))
            finally:
                transaction.rollback()
    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=rollback_run))
    monkeypatch.setattr(owner.random, 'Random', factory)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert observations[0] == observations[1]
    assert rngs[0].getstate() == rngs[1].getstate()
    assert [row[5] for row in observations[0]['attempts']] == [1200, 1440]


@pytest.mark.parametrize('failure', ['invalid_multiplier', 'invalid_attack_multiplier',
                                  'missing_attack_multiplier', 'after_timeline_sql'])
def test_difficulty_error_rolls_back_complete_user_transaction(context, monkeypatch, failure):
    configure_difficulty_sessions(context, monkeypatch, 4, after_only=True)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)
        other = canonical_state(connection, context.other_id)
    observed = []
    if failure != 'after_timeline_sql':
        fetch = owner.fetch_crash_incident_rule
        def broken_rule(connection, code):
            rule = fetch(connection, code)
            if code != 'stage_1_4_difficulty_spike':
                return rule
            parameters = dict(rule['parameter_config'])
            if failure == 'missing_attack_multiplier':
                parameters.pop('enemy_attack_multiplier')
            else:
                key = 'enemy_attack_multiplier' if failure == 'invalid_attack_multiplier' else 'recommended_power_multiplier'
                parameters[key] = 0
            return {**rule, 'parameter_config': parameters}
        monkeypatch.setattr(owner, 'fetch_crash_incident_rule', broken_rule)
    else:
        save = owner._save_analysis_session_events
        def fail_after_save(context, state, session, result):
            save(context, state, session, result)
            observed.extend(row['recommended_power_snapshot'] for row in result.stage_attempt_records)
            context.connection.execute(text('SELECT 1 / 0'))
        monkeypatch.setattr(owner, '_save_analysis_session_events', fail_after_save)
    expected_error = (DBAPIError if failure == 'after_timeline_sql' else
                      KeyError if failure == 'missing_attack_multiplier' else ValueError)
    with pytest.raises(expected_error):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    if failure == 'after_timeline_sql':
        assert observed == [1440]
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert canonical_state(connection, context.other_id) == other


def force_losses(monkeypatch, crashes=()):
    monkeypatch.setattr(stage_generator, 'determine_stage_attempt_count', Mock(return_value=4))
    monkeypatch.setattr(stage_generator, 'should_attempt_new_stage', Mock(return_value=True))
    duration, timing = stage_generator.determine_stage_attempt_duration, stage_generator.generate_stage_attempt_timing
    fixed = SimpleNamespace(randint=lambda minimum, maximum: minimum)
    monkeypatch.setattr(stage_generator, 'determine_stage_attempt_duration', lambda **kw: duration(**{**kw, 'rng': fixed}))
    monkeypatch.setattr(stage_generator, 'generate_stage_attempt_timing', lambda **kw: timing(**{**kw, 'rng': fixed}))
    monkeypatch.setattr(stage_generator, 'determine_stage_battle_result', Mock(return_value='loss'))
    monkeypatch.setattr(stage_generator, 'determine_post_loss_action', lambda action_probabilities, rng:
                        'growth_retry' if action_probabilities['growth_retry'] else 'immediate_retry')
    monkeypatch.setattr(stage_generator, 'select_growth_type', Mock(return_value='character_level'))
    monkeypatch.setattr(stage_generator, 'determine_growth_power_gain', Mock(return_value=20))
    steps = iter(crashes)
    monkeypatch.setattr(stage_generator, 'should_generate_crash', lambda **kw: next(steps, False))


def starter_then_diamond(monkeypatch):
    monkeypatch.setattr(payment_service, 'select_payment_product_type', lambda available_product_types, **kw:
                        'starter_pack' if 'starter_pack' in available_product_types else 'diamond')


def poor_balance(context):
    with engine.begin() as connection:
        for resource, cost in [('gold', 9999), ('growth_material', 999)]:
            connection.execute(text('''INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,:amount,'admin_adjustment',:at)'''),
                dict(uid=context.user_id, resource=resource, amount=-cost, at=datetime(2026,9,24,tzinfo=GAME_TIMEZONE)))


def fixed_daily_growth(monkeypatch):
    calls = []
    def generate(**kwargs):
        calls.append(kwargs)
        if kwargs['current_gold'] < 1000 or kwargs['current_growth_material'] < 30:
            return None
        return dict(user_character_id=kwargs['user_character_ids'][0], growth_type='character_level',
                    power_delta=20, gold_cost=1000, growth_material_cost=30, occurred_at=kwargs['occurred_at'])
    monkeypatch.setattr(growth_action_service, 'generate_daily_growth_action', generate)
    return calls


@pytest.mark.parametrize('offset,first_growth', [(0,90), (90,90), (91,171), (172,252), (1800,None)])
def test_payment_time_drives_stage_then_daily_growth_and_ticket_gacha(context, monkeypatch, offset, first_growth):
    set_payer(context, 'high')
    poor_balance(context)
    start = datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw: [(start+timedelta(seconds=offset),kw['session_timing'][2])])
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(gacha_service, 'determine_gacha_pull_count', Mock(return_value=1))
    daily = fixed_daily_growth(monkeypatch)
    seen = observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(seen.results) == 1 and len(seen.prepared) == 1
    assert seen.prepared[0] is seen.stage_payments[0] is seen.results[0].payments[0].prepared
    stage = seen.results[0].stage_records.prepared.result
    times = [r['occurred_at'] for r in stage.growth_retry_records]
    assert (times[0] if times else None) == (start+timedelta(seconds=first_growth) if first_growth is not None else None)
    assert daily[0]['occurred_at'] == start+timedelta(minutes=30)
    assert daily[0]['current_gold'] == stage.updated_player_state.current_gold
    assert daily[0]['current_growth_material'] == stage.updated_player_state.current_growth_material
    with engine.connect() as connection:
        assert_ledger(connection, context.user_id)
        tickets = connection.execute(text('SELECT transaction_type FROM ops.resource_transactions WHERE user_id=:uid AND resource_type=\'gacha_ticket\' ORDER BY resource_transaction_id'), dict(uid=context.user_id)).scalars().all()
        assert tickets == ['initial_balance','daily_mission_reward','payment_grant','gacha_cost'] or tickets == ['initial_balance','payment_grant','daily_mission_reward','gacha_cost']
        assert connection.execute(text('SELECT COUNT(*) FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one() == 1
    assert 1 == seen.states[0].actual_payment_count < seen.states[0].target_payment_count


def test_daily_growth_cannot_use_a_later_sessions_payment(context, monkeypatch):
    set_payer(context, 'high')
    poor_balance(context)
    start = datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context,start), record(context,start+timedelta(hours=10))])
    force_losses(monkeypatch)
    starter_then_diamond(monkeypatch)
    def factory(seed):
        rng = RANDOM_CLASS(seed)
        choice = rng.choice
        rng.choice = lambda values: values[0] if hasattr(values[0], 'record') else choice(values)
        return rng
    monkeypatch.setattr(owner.random, 'Random', factory)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw:
        [] if kw['session_timing'][0] == start else [(kw['session_timing'][0]+timedelta(minutes=5),kw['session_timing'][2])])
    daily = fixed_daily_growth(monkeypatch)
    seen = observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(daily) == 1 and daily[0]['current_gold'] == daily[0]['current_growth_material'] == 1
    assert daily[0]['occurred_at'] == start+timedelta(minutes=30)
    plan = seen.states[0].event_plans[start.date()]
    assert plan.growth_processed and plan.growth_session.record['started_at'] == start
    assert seen.results[0].payments == () and len(seen.results[1].payments) == 1
    with engine.connect() as connection:
        assert_ledger(connection, context.user_id)
        assert connection.execute(text("SELECT COUNT(*) FROM ops.growth_events WHERE user_id=:uid AND occurred_at=:at AND growth_type<>'breakthrough'"),
            dict(uid=context.user_id,at=daily[0]['occurred_at'])).scalar_one() == 0


def test_crash_cancellation_keeps_sequences_and_reconnection_payment_opportunity(context, monkeypatch):
    set_payer(context, 'high')
    poor_balance(context)
    start = datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context,start),record(context,start+timedelta(hours=5))])
    force_losses(monkeypatch, [False,False,True])
    starter_then_diamond(monkeypatch)
    def plans(**kw):
        begun, _, sid = kw['session_timing']
        offsets = [90,252,253] if begun == start else [0,1]
        return [(begun+timedelta(seconds=offset),sid) for offset in offsets]
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', plans)
    monkeypatch.setattr(owner, 'select_post_crash_behavior', Mock(return_value='reconnect_within_10_minutes'))
    monkeypatch.setattr(owner, 'generate_reconnection_started_at', lambda crashed_at,rng: crashed_at+timedelta(seconds=60))
    daily = fixed_daily_growth(monkeypatch)
    seen = observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(seen.results) == 2
    first, reconnect = seen.results
    assert [p.prepared.payment_sequence for p in first.payments] == [1]
    assert [p.payment_sequence for p in first.cancelled_payments] == [2,3]
    assert [p.prepared.payment_sequence for p in reconnect.payments] == [4,5]
    state = seen.states[0]
    assert state.next_payment_sequence == 6 and state.actual_payment_count == 3
    assert state.remaining_payment_count == state.target_payment_count-3
    assert len(daily) == 1 and daily[0]['occurred_at'] > start+timedelta(seconds=252)
    with engine.connect() as connection:
        assert_ledger(connection, context.user_id)
        crash = connection.execute(text('SELECT occurred_at,reconnected_at FROM ops.crash_events WHERE user_id=:uid'),dict(uid=context.user_id)).one()
        assert crash.occurred_at == start+timedelta(seconds=252)
        assert crash.reconnected_at == crash.occurred_at+timedelta(seconds=60)
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one() == 3
        assert len({p.provider_reference for p in seen.prepared}) == 5


@pytest.mark.parametrize('failure', ['payment_grant','mission','timeline','growth','gacha'])
def test_owner_failure_rolls_back_whole_user_including_payment(context, monkeypatch, failure):
    set_payer(context, 'high')
    start = datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context,start)])
    starter_then_diamond(monkeypatch)
    force_losses(monkeypatch)
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:[(start,kw['session_timing'][2])])
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    fixed_daily_growth(monkeypatch)
    module, name = {
        'payment_grant':(payment_service,'insert_payment_grant_resource_transactions'),
        'mission':(analysis_session_timeline_service,'save_completed_daily_mission'),
        'timeline':(owner,'_finalize_analysis_timeline'),
        'growth':(owner,'generate_and_save_daily_growth_action_with_connection'),
        'gacha':(owner,'generate_and_save_gacha_pull_results_with_connection'),
    }[failure]
    original = getattr(module,name)
    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError('forced user rollback')
    monkeypatch.setattr(module,name,fail)
    with engine.connect() as connection:
        before = canonical_state(connection,context.user_id)
        other = canonical_state(connection,context.other_id)
    with pytest.raises(RuntimeError,match='forced user rollback'):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    with engine.connect() as connection:
        assert canonical_state(connection,context.user_id) == before
        assert canonical_state(connection,context.other_id) == other
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('source,payer', [('payment_error', 'low'), ('balance_complaint', 'middle')])
def test_required_payment_final_check_commits_real_eligible_payment(context, monkeypatch, source, payer):
    set_payer(context, payer)
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    context.arguments['required_refund_source'] = source
    seen = observe(monkeypatch)
    confirm = owner._confirm_required_refund_payment
    confirmation_sql, confirmed = [], []

    def confirm_payment(context, state, session, payments, *, session_complete=True):
        assert state.actual_payment_count == (len(payments) if session_complete else 0)
        assert session.prepared_payments
        transaction = context.connection.get_transaction()
        rng_state = context.rng.getstate()

        def capture(connection, cursor, statement, parameters, execution_context, executemany):
            confirmation_sql.append(statement)

        event.listen(context.connection, 'before_cursor_execute', capture)
        try:
            result = confirm(context, state, session, payments, session_complete=session_complete)
        finally:
            event.remove(context.connection, 'before_cursor_execute', capture)
        assert context.connection.get_transaction() is transaction
        assert transaction.is_active
        assert context.rng.getstate() == rng_state
        confirmed.append((session_complete, result))
        return result

    monkeypatch.setattr(owner, '_confirm_required_refund_payment', confirm_payment)
    assert owner.generate_and_save_user_analysis_period(**context.arguments) is None
    state = seen.states[0]
    assert state.payer_profile == payer
    assert state.required_payment_id == seen.results[0].payments[0].payment_id
    assert len(confirmed) == 2 and confirmed[0][0] is False
    assert confirmed[0][1] is seen.results[0].payments[0] and confirmed[1] == (True, None)
    # 기존 확인 블록과 동일한 상품 SELECT 한 번이며 INSERT/UPDATE는 없다.
    assert len(confirmation_sql) == 1
    assert confirmation_sql[0].lstrip().startswith('SELECT ')
    assert 'FROM ops.products' in confirmation_sql[0]
    assert 'FOR SHARE' in confirmation_sql[0]
    assert len(state.refund_plans) == 1 and state.next_refund_plan_sequence == 2
    plan = state.refund_plans[0]
    assert plan.is_required is True and plan.prepared_request.payment_id == state.required_payment_id
    assert plan.prepared_request.refund_source == source
    assert plan.refund_id is not None and state.required_refund_id == plan.refund_id
    if source == 'payment_error':
        # This unchanged seed's approved candidate falls on a later consecutive
        # empty day. The owner now proves each intervening date, rather than
        # leaving this otherwise eligible request permanently request-only.
        assert plan.completion_attempted is True and plan.completion_succeeded is True
        candidate = plan.prepared_request.completion_candidate_at
        assert start.date() + timedelta(days=1) < candidate.date() < context.arguments['end_date']
        assert state.no_login_day_closure.closed_through >= candidate.date()
        assert state.economic_runtime.source_boundaries == {
            'no_login_day': datetime.combine(candidate.date()+timedelta(days=1), time.min, tzinfo=GAME_TIMEZONE)}
    else:
        assert plan.completion_attempted is False and plan.completion_succeeded is None
    with engine.connect() as connection:
        payment = connection.execute(text('''
            SELECT p.user_id,p.status,r.product_type,r.product_code
            FROM ops.payments p JOIN ops.products r USING(product_id)
            WHERE p.payment_id=:pid
        '''), dict(pid=state.required_payment_id)).mappings().one()
        assert payment['user_id'] == context.user_id
        assert owner.is_eligible_refund_payment(
            payment['status'], payment['product_type'], payment['product_code'], payer, source,
        )
        assert_ledger(connection, context.user_id)
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.refunds r
            JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'''),
            dict(uid=context.user_id)).scalar_one() == 1
        if source == 'payment_error':
            assert connection.execute(text('SELECT status,completed_at FROM ops.refunds WHERE refund_id=:rid'),
                dict(rid=plan.refund_id)).one() == ('completed', candidate)
            transactions = connection.execute(text('''SELECT transaction_type,occurred_at
                FROM ops.resource_transactions WHERE user_id=:uid ORDER BY resource_transaction_id'''),
                dict(uid=context.user_id)).all()
            revokes = [row for row in transactions if row.transaction_type == 'refund_revoke']
            assert revokes and all(row.occurred_at == candidate for row in revokes)


@pytest.mark.parametrize('source', ['payment_error', 'balance_complaint'])
def test_required_payment_final_failure_rolls_back_real_saved_activity(context, monkeypatch, source):
    set_payer(context, 'middle')
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    context.arguments['required_refund_source'] = source
    prepare = owner.prepare_payment_records_with_connection
    def prepare_ineligible_product(**kwargs):
        # 실패 경로 검증을 위해 제약 전달만 생략하고 실제 상품 준비/저장을 실행한다.
        kwargs.pop('required_first_product_type', None)
        kwargs.pop('required_first_product_code', None)
        return prepare(**kwargs)
    monkeypatch.setattr(owner, 'prepare_payment_records_with_connection', prepare_ineligible_product)
    seen = observe(monkeypatch)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)
        other = canonical_state(connection, context.other_id)
    with pytest.raises(RuntimeError, match='required refund payment was not saved'):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(seen.results[0].payments) == seen.states[0].actual_payment_count == 1
    assert seen.states[0].required_refund_session_id is not None
    assert seen.states[0].required_payment_id is None
    assert seen.states[0].event_plans[start.date()].mission_saved
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert canonical_state(connection, context.other_id) == other
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('source,payer', [('payment_error', 'low'), ('balance_complaint', 'middle')])
def test_required_refund_planning_is_read_only_and_owner_replays_data_rng_and_requests(
    context, monkeypatch, source, payer, request,
):
    set_payer(context, payer)
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    context.arguments['required_refund_source'] = source
    real_plan = owner._plan_required_analysis_refund
    results, commands, snapshots, plans, rng_states = [], [], [], [], []
    planning_sql = []

    def traced_plan(context, state, payment):
        transaction = context.connection.get_transaction()
        before_rng = context.rng.getstate()
        before_economy = canonical_state(context.connection, context.user_profile.user_id)

        def capture(connection, cursor, statement, parameters, execution_context, executemany):
            planning_sql.append(statement)

        event.listen(context.connection, 'before_cursor_execute', capture)
        try:
            plan = real_plan(context, state, payment)
            assert real_plan(context, state, payment) is plan
        finally:
            event.remove(context.connection, 'before_cursor_execute', capture)
        assert context.connection.get_transaction() is transaction and transaction.is_active
        assert context.rng.getstate() == before_rng
        assert canonical_state(context.connection, context.user_profile.user_id) == before_economy
        assert state.required_refund_id is None and plan.refund_id is None
        plans.append(plan)
        return plan

    @contextmanager
    def rolled_back_owner():
        with engine.connect() as connection:
            transaction = connection.begin()
            statements = []

            def capture(connection, cursor, statement, parameters, execution_context, executemany):
                statements.append(statement)

            event.listen(connection, 'before_cursor_execute', capture)
            try:
                yield connection
                commands.append(Counter(statement.split()[0].upper() for statement in statements))
                snapshots.append(canonical_state(connection, context.user_id))
                results.append(connection.execute(text('''SELECT product_id,paid_at,amount_krw,status,
                    provider_reference FROM ops.payments WHERE user_id=:uid ORDER BY paid_at'''),
                    dict(uid=context.user_id)).all())
            finally:
                event.remove(connection, 'before_cursor_execute', capture)
                transaction.rollback()

    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=rolled_back_owner))
    seen = observe(monkeypatch)
    for _ in range(2):
        seen.connections.clear()
        seen.rngs.clear()
        monkeypatch.setattr(owner, '_plan_required_analysis_refund', traced_plan)
        owner.generate_and_save_user_analysis_period(**context.arguments)
        rng_states.append(seen.rngs[-1].getstate())

    assert snapshots[0] == snapshots[1] and results[0] == results[1]
    assert rng_states[0] == rng_states[1]
    assert commands[1] == commands[0]
    assert len(planning_sql) == 8
    assert all(statement.lstrip().startswith('SELECT ') for statement in planning_sql)
    assert all(any(table in statement for statement in planning_sql) for table in (
        'ops.payments', 'ops.products', 'simulation.user_profiles', 'ops.resource_transactions', 'ops.refunds',
    ))
    assert len(plans) == 2 and len(seen.states[-1].refund_plans) == 1
    assert replace(plans[0].prepared_request, payment_id=plans[1].prepared_request.payment_id) == plans[1].prepared_request
    assert all(plan.refund_id is not None for plan in plans)
    prepared = plans[0].prepared_request
    limit = datetime.combine(context.arguments['end_date'], time.max, tzinfo=GAME_TIMEZONE)
    assert start <= prepared.requested_at <= limit
    assert prepared.completion_candidate_at is None or prepared.requested_at <= prepared.completion_candidate_at <= limit
    with engine.connect() as connection:
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.refunds r
            JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'''),
            dict(uid=context.user_id)).scalar_one() == 0
    request.node.user_properties.append(('required_refund_plan_example', json.dumps(dict(
        source=source, sequence=plans[0].plan_sequence, amount_krw=prepared.amount_krw,
        requested_at=prepared.requested_at.isoformat(), review_status=prepared.review_status,
        completion_candidate_at=(prepared.completion_candidate_at.isoformat()
                                 if prepared.completion_candidate_at is not None else None),
        refund_id=plans[0].refund_id,
    ))))


@pytest.mark.parametrize('failure', ['payment', 'payment_grant', 'refund_context'])
def test_required_refund_plan_is_not_added_when_payment_grant_or_context_fails(context, monkeypatch, failure):
    set_payer(context, 'low')
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    context.arguments['required_refund_source'] = 'payment_error'
    seen = observe(monkeypatch)
    planner = Mock(wraps=owner._plan_required_analysis_refund)
    monkeypatch.setattr(owner, '_plan_required_analysis_refund', planner)
    module, name = {
        'payment': (payment_service, 'insert_payment'),
        'payment_grant': (payment_service, 'insert_payment_grant_resource_transactions'),
        'refund_context': (owner, 'fetch_refund_payment_context'),
    }[failure]
    dependency = Mock(side_effect=SQLAlchemyError('required refund planning dependency failed'))
    monkeypatch.setattr(module, name, dependency)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)

    with pytest.raises(SQLAlchemyError, match='required refund planning dependency failed'):
        owner.generate_and_save_user_analysis_period(**context.arguments)

    assert dependency.call_count == 1
    assert planner.call_count == (1 if failure == 'refund_context' else 0)
    state = seen.states[0]
    assert state.refund_plans == [] and state.next_refund_plan_sequence == 1
    assert state.required_refund_id is None
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('source,payer', [
    ('payment_error', 'non_payer'), ('balance_complaint', 'low'), ('balance_complaint', 'non_payer'),
])
def test_required_refund_eligibility_uses_real_database_profile(context, monkeypatch, source, payer):
    set_payer(context, payer)
    context.arguments['required_refund_source'] = source
    daily = Mock(side_effect=AssertionError('ineligible payer must fail before daily generation'))
    monkeypatch.setattr(owner, '_run_daily_analysis_sessions', daily)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)
    with pytest.raises(ValueError, match='payer_profile is not eligible'):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    daily.assert_not_called()
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before


def test_equal_time_multiple_payments_preserve_sequence_and_nonrepeat_reservation(context,monkeypatch):
    set_payer(context,'high')
    start=datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context,monkeypatch,[record(context,start)])
    force_losses(monkeypatch)
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:[(start,kw['session_timing'][2])]*2)
    seen=observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    payments=seen.results[0].payments
    assert [p.prepared.payment_sequence for p in payments]==[1,2]
    assert payments[0].prepared.product_id==2 and payments[1].prepared.product_id in (3,4)
    assert payments[0].payment_id<payments[1].payment_id
    assert payments[0].prepared.provider_reference!=payments[1].prepared.provider_reference
    with engine.connect() as connection:
        assert_ledger(connection,context.user_id)


def test_cancelled_nonrepeat_product_can_be_prepared_again_in_reconnection(context,monkeypatch):
    set_payer(context,'high')
    start=datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context,monkeypatch,[record(context,start)])
    force_losses(monkeypatch,[False,False,True])
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:
        [(kw['session_timing'][0]+timedelta(seconds=252 if kw['session_timing'][0]==start else 0),kw['session_timing'][2])])
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='reconnect_within_10_minutes'))
    seen=observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(seen.prepared)==2 and [p.product_id for p in seen.prepared]==[2,2]
    assert seen.results[0].payments==() and len(seen.results[0].cancelled_payments)==1
    assert seen.results[1].payments[0].prepared.payment_sequence==2
    assert seen.states[0].actual_payment_count==1 and seen.states[0].next_payment_sequence==3
    with engine.connect() as connection:
        assert_ledger(connection,context.user_id)
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid AND product_id=2'),dict(uid=context.user_id)).scalar_one()==1


def test_outside_period_direct_reconnection_saves_stage_without_payment_or_daily_growth(context,monkeypatch):
    set_payer(context,'high')
    start=datetime(2026,9,30,23,55,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context,monkeypatch,[record(context,start)])
    context.arguments.update(start_date=date(2026,9,24),end_date=date(2026,9,30))
    force_losses(monkeypatch,[False,False,True])
    starter_then_diamond(monkeypatch)
    plan=Mock(side_effect=lambda **kw:[(kw['session_timing'][0],kw['session_timing'][2])])
    monkeypatch.setattr(owner,'generate_payment_times_for_session',plan)
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='reconnect_within_10_minutes'))
    monkeypatch.setattr(owner,'generate_reconnection_started_at',lambda crashed_at,rng:crashed_at+timedelta(seconds=60))
    daily=fixed_daily_growth(monkeypatch)
    seen=observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    plan.assert_called_once()
    assert len(seen.results)==2 and seen.results[1].payments==() and daily==[]
    assert seen.states[0].actual_payment_count==1 and seen.states[0].next_payment_sequence==2
    with engine.connect() as connection:
        assert_ledger(connection,context.user_id)
        assert connection.execute(text('SELECT MAX(started_at) FROM ops.sessions WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one().date()==date(2026,10,1)


def test_cross_midnight_sessions_keep_growth_end_times_and_single_mission_per_date(context,monkeypatch):
    set_payer(context,'high')
    start=datetime(2026,9,30,23,50,tzinfo=GAME_TIMEZONE)
    next_start=datetime(2026,10,1,10,tzinfo=GAME_TIMEZONE)
    fixed_sessions(context,monkeypatch,[record(context,start),record(context,next_start)])
    force_losses(monkeypatch)
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner,'generate_payment_times_for_session',lambda **kw:[(kw['session_timing'][1],kw['session_timing'][2])])
    monkeypatch.setattr(owner,'determine_daily_mission_gacha_ticket_reward',Mock(return_value=1))
    daily=fixed_daily_growth(monkeypatch)
    seen=observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    assert [c['occurred_at'] for c in daily]==[start+timedelta(minutes=30),next_start+timedelta(minutes=30)]
    assert seen.states[0].event_plans[start.date()].growth_session.record['started_at']==start
    assert len(seen.results[0].missions)==2 and seen.results[1].missions==()
    with engine.connect() as connection:
        assert_ledger(connection,context.user_id)
        assert connection.execute(text('SELECT COUNT(*) FROM ops.daily_mission_events WHERE user_id=:uid'),dict(uid=context.user_id)).scalar_one()==2


def restrict_analysis_party(context, count):
    """전투 이력이 없는 fixture의 캐릭터 수만 줄이고 총 전투력은 유지한다."""
    with engine.begin() as connection:
        connection.execute(text('''DELETE FROM ops.user_characters
            WHERE user_id=:uid AND character_id>:count'''), dict(uid=context.user_id, count=count))
        connection.execute(text('''UPDATE ops.user_characters SET power_contribution=:power
            WHERE user_id=:uid'''), dict(uid=context.user_id, power=900 // count))


@pytest.mark.parametrize('count', [1, 2])
@pytest.mark.parametrize('payment_offset', [0, 900, 1800])
def test_deferred_analysis_commits_payment_recovery_and_daily_activities(
    context, monkeypatch, count, payment_offset,
):
    # This scenario isolates its original ticket acquisition and regular growth.
    # All three active summon modes are covered by the free-owner PG tests.
    from src.services import free_gacha_service
    monkeypatch.setattr(free_gacha_service, 'should_use_free_gacha', lambda *args: False)
    restrict_analysis_party(context, count)
    set_payer(context, 'high')
    poor_balance(context)
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    end = start + timedelta(minutes=30)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw:
                        [(start + timedelta(seconds=payment_offset), kw['session_timing'][2])])
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(owner, 'generate_daily_mission_completed_at', Mock(return_value=start + timedelta(minutes=10)))
    monkeypatch.setattr(gacha_service, 'determine_gacha_pull_count', Mock(return_value=1))
    monkeypatch.setattr(gacha_generator, 'select_gacha_character_id', Mock(return_value=4))
    daily = fixed_daily_growth(monkeypatch)
    recovery = Mock(wraps=owner.generate_and_save_daily_stamina_recovery_with_connection)
    growth = Mock(wraps=owner.generate_and_save_daily_growth_action_with_connection)
    gacha = Mock(wraps=owner.generate_and_save_gacha_pull_results_with_connection)
    crash = Mock(wraps=stage_generator.should_generate_crash)
    cs = Mock(wraps=owner.generate_and_save_crash_cs_ticket_with_connection)
    monkeypatch.setattr(owner, 'generate_and_save_daily_stamina_recovery_with_connection', recovery)
    monkeypatch.setattr(owner, 'generate_and_save_daily_growth_action_with_connection', growth)
    monkeypatch.setattr(owner, 'generate_and_save_gacha_pull_results_with_connection', gacha)
    monkeypatch.setattr(stage_generator, 'should_generate_crash', crash)
    monkeypatch.setattr(owner, 'generate_and_save_crash_cs_ticket_with_connection', cs)
    prepare = owner.prepare_stage_session_with_connection

    def prepare_deferred(**kwargs):
        assert kwargs['allow_stage_deferral'] is True
        # Payment는 아직 지급되지 않았고 Stage 준비 자체도 RNG/잔액을 바꾸지 않는다.
        connection = kwargs['connection']
        before_rng = kwargs['rng'].getstate()
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 0
        balances = dict(connection.execute(text('''SELECT resource_type,balance FROM ops.user_resources
            WHERE user_id=:uid'''), dict(uid=context.user_id)).all())
        assert balances['gold'] == balances['growth_material'] == 1
        prepared = prepare(**kwargs)
        assert kwargs['rng'].getstate() == before_rng
        return prepared

    monkeypatch.setattr(owner, 'prepare_stage_session_with_connection', prepare_deferred)
    seen = observe(monkeypatch)
    assert owner.generate_and_save_user_analysis_period(**context.arguments) is None
    timeline = seen.results[0]
    stage = timeline.stage_records.prepared
    assert stage.party_character_ids == timeline.stage_records.stage_attempt_ids == []
    assert stage.result.stage_attempt_records == stage.result.stage_reward_records == stage.result.growth_retry_records == []
    assert stage.result.crash_attempt_index is timeline.stage_records.crash_event_id is None
    assert len(timeline.payments) == len(timeline.missions) == 1
    payment = timeline.payments[0].prepared
    assert payment.paid_at == start + timedelta(seconds=payment_offset)
    assert stage.result.updated_player_state.current_gold == daily[0]['current_gold'] == 1 + payment.grant_gold
    assert stage.result.updated_player_state.current_growth_material == daily[0]['current_growth_material'] == 1 + payment.grant_material
    assert growth.call_args.kwargs['has_current_stage_loss'] is False
    assert growth.call_args.kwargs['occurred_at'] == gacha.call_args.kwargs['pulled_at'] == end
    recovery.assert_called_once()
    growth.assert_called_once()
    gacha.assert_called_once()
    crash.assert_not_called()
    cs.assert_not_called()
    assert seen.states[0].actual_payment_count == 1
    assert seen.states[0].actual_session_timings == [(start, end, 30)]
    with engine.connect() as connection:
        connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
        assert_ledger(connection, context.user_id)
        assert connection.execute(text('SELECT ended_at,end_reason FROM ops.sessions WHERE session_id=:sid'),
                                  dict(sid=stage.session_id)).one() == (end, 'logout')
        assert connection.execute(text('SELECT status FROM ops.payments WHERE payment_id=:pid'),
                                  dict(pid=timeline.payments[0].payment_id)).scalar_one() == 'succeeded'
        for query in (
            'SELECT COUNT(*) FROM ops.stage_attempts WHERE session_id=:sid',
            '''SELECT COUNT(*) FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
                WHERE a.session_id=:sid''',
            'SELECT COUNT(*) FROM ops.crash_events WHERE session_id=:sid',
            "SELECT COUNT(*) FROM ops.resource_transactions WHERE session_id=:sid AND transaction_type LIKE 'stage_%'",
        ):
            assert connection.execute(text(query), dict(sid=stage.session_id)).scalar_one() == 0
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.resource_transactions
            WHERE session_id=:sid AND resource_type='stamina' AND amount_delta>0'''),
            dict(sid=stage.session_id)).scalar_one() == 1
        assert connection.execute(text('SELECT growth_type,occurred_at FROM ops.growth_events WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).all() == [('character_level', end)]
        acquired = connection.execute(text('''SELECT c.acquisition_source,c.acquired_at,p.pulled_at,p.is_duplicate
            FROM ops.user_characters c JOIN ops.gacha_pulls p USING(user_id)
            WHERE c.user_id=:uid AND c.character_id=4 AND p.result_character_id=4'''),
            dict(uid=context.user_id)).one()
        assert acquired == ('ticket_gacha', end, end, False)


@pytest.mark.parametrize('next_start_minutes', [30, 60])
def test_analysis_resumes_stage_in_next_session_after_third_character_gacha(
    context, monkeypatch, next_start_minutes,
):
    from src.services import free_gacha_service
    monkeypatch.setattr(free_gacha_service, 'should_use_free_gacha', lambda *args: False)
    restrict_analysis_party(context, 2)
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    next_start = start + timedelta(minutes=next_start_minutes)
    fixed_sessions(context, monkeypatch, [record(context, start), record(context, next_start)])
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(gacha_service, 'determine_gacha_pull_count', Mock(return_value=1))
    monkeypatch.setattr(gacha_generator, 'select_gacha_character_id', Mock(return_value=3))

    def factory(seed):
        rng = RANDOM_CLASS(seed)
        choice = rng.choice
        rng.choice = lambda values: values[0] if hasattr(values[0], 'record') else choice(values)
        return rng

    monkeypatch.setattr(owner.random, 'Random', factory)
    seen = observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    first, second = [timeline.stage_records.prepared for timeline in seen.results]
    assert first.result.stage_attempt_records == first.party_character_ids == []
    assert second.result.stage_attempt_records
    assert set(second.party_character_ids) == {1, 2, 3}
    plan = seen.states[0].event_plans[start.date()]
    assert plan.gacha_processed and plan.gacha_session.session_id == first.session_id
    with engine.connect() as connection:
        connection.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
        assert_ledger(connection, context.user_id)
        assert connection.execute(text('''SELECT acquisition_source,acquired_at FROM ops.user_characters
            WHERE user_id=:uid AND character_id=3'''), dict(uid=context.user_id)).one() == (
                'ticket_gacha', start + timedelta(minutes=30))
        party = connection.execute(text('''SELECT a.attempted_at,COUNT(*) AS size,
            array_agg(c.character_id ORDER BY c.character_id) AS characters
            FROM ops.stage_attempts a JOIN ops.stage_party_members p USING(stage_attempt_id)
            JOIN ops.user_characters c USING(user_character_id)
            WHERE a.session_id=:sid GROUP BY a.stage_attempt_id ORDER BY a.attempted_at'''),
            dict(sid=second.session_id)).all()
        assert party and all(at >= next_start and size == 3 and characters == [1, 2, 3]
                             for at, size, characters in party)
        assert connection.execute(text('SELECT COUNT(*) FROM ops.gacha_pulls WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 1


@pytest.mark.parametrize('failure', ['timeline', 'gacha'])
def test_deferred_analysis_sql_failure_rolls_back_all_user_writes(context, monkeypatch, failure):
    restrict_analysis_party(context, 2)
    set_payer(context, 'high')
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    starter_then_diamond(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', lambda **kw:
                        [(start + timedelta(minutes=5), kw['session_timing'][2])])
    monkeypatch.setattr(owner, 'determine_daily_mission_gacha_ticket_reward', Mock(return_value=1))
    monkeypatch.setattr(gacha_service, 'determine_gacha_pull_count', Mock(return_value=1))
    monkeypatch.setattr(gacha_generator, 'select_gacha_character_id', Mock(return_value=3))
    fixed_daily_growth(monkeypatch)
    seen = observe(monkeypatch)
    name = ('_finalize_analysis_timeline' if failure == 'timeline'
            else 'generate_and_save_gacha_pull_results_with_connection')
    original = getattr(owner, name)

    def fail_after_save(**kwargs):
        original(**kwargs)
        kwargs['connection'].execute(text('SELECT 1 / 0'))

    monkeypatch.setattr(owner, name, fail_after_save)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)
        other = canonical_state(connection, context.other_id)
    with pytest.raises(DBAPIError):
        owner.generate_and_save_user_analysis_period(**context.arguments)
    assert len(seen.results[0].payments) == 1
    assert seen.results[0].stage_records.prepared.result.stage_attempt_records == []
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert canonical_state(connection, context.other_id) == other
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('scenario', ['inside_session', 'between_sessions', 'no_session_day', 'last_day_fallback'])
def test_owner_schedules_requests_at_checkpoints_without_changing_logical_time_or_resources(
    context, monkeypatch, scenario,
):
    # This is the original request checkpoint contract, independently of the
    # new incident A causal Session execution. Active A + refunds has its own tests.
    fetch_rule = owner.fetch_crash_incident_rule
    def outside_incident(connection, code):
        rule = fetch_rule(connection,code)
        return {**rule,'starts_at':datetime(2027,1,1,tzinfo=GAME_TIMEZONE)} if code=='stage_1_4_difficulty_spike' else rule
    monkeypatch.setattr(owner,'fetch_crash_incident_rule',outside_incident)
    source = 'balance_complaint' if scenario in {'inside_session', 'no_session_day'} else 'payment_error'
    set_payer(context, 'middle' if source == 'balance_complaint' else 'low')
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    records = [] if scenario == 'last_day_fallback' else [record(context, start)]
    if scenario == 'between_sessions':
        records.append(record(context, start.replace(hour=20)))
    fixed_sessions(context, monkeypatch, records)
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    context.arguments['required_refund_source'] = source
    period_limit = datetime.combine(context.arguments['end_date'], time.max, tzinfo=GAME_TIMEZONE)
    requested_at, expected_checkpoint = {
        'inside_session': (start + timedelta(seconds=1), start + timedelta(minutes=30)),
        'between_sessions': (start.replace(hour=15), start.replace(hour=20)),
        'no_session_day': (datetime(2026, 10, 2, 12, tzinfo=GAME_TIMEZONE),
                           datetime(2026, 10, 2, 23, 59, 59, 999999, tzinfo=GAME_TIMEZONE)),
        'last_day_fallback': (period_limit, period_limit),
    }[scenario]
    if scenario == 'inside_session':
        with engine.begin() as connection:
            connection.execute(text('''INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'gacha_ticket',-10,'admin_adjustment',:at)'''),
                dict(uid=context.user_id, at=datetime(2026, 9, 24, tzinfo=GAME_TIMEZONE)))
        monkeypatch.setattr(gacha_service, 'determine_gacha_pull_count', Mock(return_value=2))
    prepare = owner.prepare_refund_request

    def prepare_at_checkpoint(**kwargs):
        return replace(prepare(**kwargs), requested_at=requested_at, completion_candidate_at=None)

    monkeypatch.setattr(owner, 'prepare_refund_request', prepare_at_checkpoint)
    save = owner._save_analysis_refund_request_if_due
    saved = []

    def save_due(context, state, plan, as_of):
        before = canonical_state(context.connection, context.user_profile.user_id)
        rng_state = context.rng.getstate()
        transaction = context.connection.get_transaction()
        assert as_of == expected_checkpoint
        assert plan.prepared_request.requested_at == requested_at
        if scenario == 'inside_session':
            daily = state.event_plans[start.date()]
            assert daily.growth_processed and daily.gacha_processed
            assert context.connection.execute(text('''SELECT balance FROM ops.user_resources
                WHERE user_id=:uid AND resource_type='gacha_ticket' '''),
                dict(uid=context.user_profile.user_id)).scalar_one() < 30
        result = save(context, state, plan, as_of)
        assert canonical_state(context.connection, context.user_profile.user_id) == before
        assert context.rng.getstate() == rng_state
        assert context.connection.get_transaction() is transaction and transaction.is_active
        saved.append(result)
        return result

    monkeypatch.setattr(owner, '_save_analysis_refund_request_if_due', save_due)
    seen = observe(monkeypatch)
    owner.generate_and_save_user_analysis_period(**context.arguments)
    state = seen.states[0]
    assert len(saved) == 1 and state.required_refund_id == saved[0]
    assert state.refund_plans[0].refund_id == saved[0]
    assert state.refund_plans[0].completion_attempted is False
    with engine.connect() as connection:
        row = connection.execute(text('''SELECT * FROM ops.refunds WHERE refund_id=:rid'''),
                                 dict(rid=saved[0])).mappings().one()
        assert row['requested_at'] == requested_at and row['completed_at'] is None
        assert row['payment_id'] == state.required_payment_id
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.resource_transactions
            WHERE user_id=:uid AND transaction_type='refund_revoke' '''),
            dict(uid=context.user_id)).scalar_one() == 0
        dates = connection.execute(text('''SELECT started_at FROM ops.sessions WHERE user_id=:uid
            AND started_at>=:start AND started_at<=:limit'''), dict(
                uid=context.user_id,
                start=datetime.combine(context.arguments['start_date'], time.min, tzinfo=GAME_TIMEZONE),
                limit=period_limit,
            )).scalars().all()
        if scenario == 'no_session_day':
            assert all(at.astimezone(GAME_TIMEZONE).date() != requested_at.date() for at in dates)
            assert max(dates) < requested_at
        if scenario == 'last_day_fallback':
            assert len(dates) == 1 and dates[0].astimezone(GAME_TIMEZONE).date() == context.arguments['end_date']
        assert_ledger(connection, context.user_id)


@pytest.mark.parametrize('failure', ['scheduler_skipped', 'invalid_amount'])
def test_missing_required_request_or_save_failure_rolls_back_entire_owner(context, monkeypatch, failure):
    set_payer(context, 'low')
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    monkeypatch.setattr(owner, 'generate_payment_times_for_session', Mock(return_value=[]))
    context.arguments['required_refund_source'] = 'payment_error'
    if failure == 'scheduler_skipped':
        monkeypatch.setattr(owner, '_run_due_analysis_refund_requests', Mock(return_value=0))
        error, message = RuntimeError, 'required refund request was not saved'
    else:
        prepare = owner.prepare_refund_request

        def too_large(**kwargs):
            prepared = prepare(**kwargs)
            return replace(prepared, amount_krw=prepared.amount_krw + 1)

        monkeypatch.setattr(owner, 'prepare_refund_request', too_large)
        error, message = ValueError, 'Invalid refund amount'
    seen = observe(monkeypatch)
    with engine.connect() as connection:
        before = canonical_state(connection, context.user_id)
        other = canonical_state(connection, context.other_id)

    with pytest.raises(error, match=message):
        owner.generate_and_save_user_analysis_period(**context.arguments)

    state = seen.states[0]
    assert state.required_payment_id is not None and state.required_refund_id is None
    assert len(state.refund_plans) == 1 and state.refund_plans[0].refund_id is None
    with engine.connect() as connection:
        assert canonical_state(connection, context.user_id) == before
        assert canonical_state(connection, context.other_id) == other
        assert connection.execute(text('SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid'),
                                  dict(uid=context.user_id)).scalar_one() == 0
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.refunds r
            JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'''),
            dict(uid=context.user_id)).scalar_one() == 0


@pytest.mark.parametrize('payer', ['non_payer', 'low'])
def test_users_without_refund_plans_keep_original_sql_economy_and_rng(context, monkeypatch, payer):
    set_payer(context, payer)
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    fixed_sessions(context, monkeypatch, [record(context, start)])
    force_losses(monkeypatch)
    actual_scheduler = owner._run_due_analysis_refund_requests
    seen = observe(monkeypatch)
    runs, rng_states, sql_counts = [], [], []

    @contextmanager
    def rolled_back():
        with engine.connect() as connection:
            transaction = connection.begin()
            sql = []

            def capture(conn, cursor, statement, parameters, execution_context, executemany):
                sql.append(statement)

            event.listen(connection, 'before_cursor_execute', capture)
            try:
                yield connection
                sql_counts.append(Counter(statement.split()[0] for statement in sql))
                runs.append((canonical_state(connection, context.user_id), connection.execute(text('''
                    SELECT product_id,paid_at,amount_krw,status,provider_reference FROM ops.payments
                    WHERE user_id=:uid ORDER BY paid_at'''), dict(uid=context.user_id)).all()))
            finally:
                event.remove(connection, 'before_cursor_execute', capture)
                transaction.rollback()

    monkeypatch.setattr(owner, 'engine', SimpleNamespace(begin=rolled_back))
    for scheduler in (Mock(return_value=0), actual_scheduler):
        seen.connections.clear()
        seen.rngs.clear()
        monkeypatch.setattr(owner, '_run_due_analysis_refund_requests', scheduler)
        owner.generate_and_save_user_analysis_period(**context.arguments)
        rng_states.append(seen.rngs[-1].getstate())
        assert seen.states[-1].refund_plans == []
        assert seen.states[-1].required_refund_id is None
    assert runs[0] == runs[1]
    assert rng_states[0] == rng_states[1] and sql_counts[0] == sql_counts[1]
