"""Real first-day rows, owner transaction, historical D1 and censor boundaries."""
from dataclasses import replace
from datetime import datetime, timedelta
from random import Random
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE, ANALYSIS_START
from src.generators import stage_attempt_generator as stage
from src.repositories.d1_repository import fetch_d1_first_day_experience
from src.services import data_generation_service as owner, d1_service, d1_bootstrap_service
from test_analysis_period_payment_postgres import context, record, canonical_state, assert_ledger


@pytest.fixture
def new_user(context):
    # Prepare a controlled new user before executing the owner, not a migration
    # of a generated dataset. Existing sample financial events are Day0 12:00.
    signup = datetime(2026, 9, 20, tzinfo=GAME_TIMEZONE)
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET signup_at=:at,current_stage_id=1 WHERE user_id=:uid'),
                  dict(uid=context.user_id, at=signup))
        c.execute(text('UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid'),
                  dict(uid=context.user_id, at=signup))
    context.signup = signup
    return context


def insert_attempt(c, uid, at, result, number, stage_id=4):
    sid = c.execute(text('''INSERT INTO ops.sessions(user_id,game_version_id,platform,
        started_at,ended_at,end_reason) VALUES(:uid,1,'ios',:at,:end,'logout')
        RETURNING session_id'''), dict(uid=uid, at=at, end=at+timedelta(minutes=2))).scalar_one()
    stamina = 0 if result == 'interrupted' else c.execute(text('''SELECT CASE WHEN EXISTS(
        SELECT 1 FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
        WHERE s.user_id=:uid AND a.stage_id=:stage AND result='win') THEN retry_stamina_cost ELSE 0 END
        FROM ops.stages WHERE stage_id=:stage'''), dict(uid=uid, stage=stage_id)).scalar_one()
    aid = c.execute(text('''INSERT INTO ops.stage_attempts(session_id,stage_id,attempted_at,ended_at,
        result,user_power_snapshot,recommended_power_snapshot,is_first_attempt,attempt_number,stamina_spent)
        VALUES(:sid,:stage,:at,:end,:result,900,900,:first,:n,:stamina) RETURNING stage_attempt_id'''),
        dict(sid=sid, stage=stage_id, at=at, end=at+timedelta(minutes=1),
             result=result, first=number == 1, n=number, stamina=stamina)).scalar_one()
    c.execute(text('''INSERT INTO ops.stage_party_members(stage_attempt_id,slot_number,
        user_character_id,character_power_snapshot) SELECT :aid,row_number() OVER(ORDER BY user_character_id),
        user_character_id,300 FROM ops.user_characters WHERE user_id=:uid'''),dict(aid=aid,uid=uid))


@pytest.mark.parametrize('breaker,expected', [('win', 2), ('interrupted', 2), ('loss', 5)])
def test_first_day_streak_is_chronological_across_sessions_and_ignores_future(new_user, breaker, expected):
    g = new_user
    with engine.begin() as c:
        for n, outcome in enumerate(['loss', 'loss', breaker, 'loss', 'loss'], 1):
            insert_attempt(c, g.user_id, g.signup+timedelta(hours=n), outcome, n)
        insert_attempt(c, g.user_id, g.signup+timedelta(days=1, hours=1), 'win', 6)
        facts = fetch_d1_first_day_experience(c, g.user_id, g.signup)
        assert facts['max_loss_streak'] == expected
        assert facts['losses'] == (5 if breaker == 'loss' else 4)
        assert facts['new_stage_clear'] is (breaker == 'win')
        assert facts['long_stay'] is (breaker == 'loss')
        with pytest.raises(ValueError, match='signup'):
            fetch_d1_first_day_experience(c, g.user_id, g.signup-timedelta(days=1))


def test_regular_growth_trigger_and_cutoff_exclude_breakthrough_and_future(new_user):
    g = new_user
    with engine.begin() as c:
        char = c.execute(text('SELECT min(user_character_id) FROM ops.user_characters WHERE user_id=:uid'),
                         dict(uid=g.user_id)).scalar_one()
        for i, (kind, delta) in enumerate([('character_level', 45), ('breakthrough', 600),
                                           ('equipment_upgrade', 45), ('skill_upgrade', 500)], 1):
            at = g.signup+timedelta(hours=i if i < 4 else 25)
            c.execute(text('''INSERT INTO ops.growth_events(user_id,user_character_id,growth_type,
                power_before,power_after,power_delta,occurred_at) VALUES(:uid,:cid,:kind,0,:delta,:delta,:at)'''),
                dict(uid=g.user_id, cid=char, kind=kind, delta=delta, at=at))
        facts = fetch_d1_first_day_experience(c, g.user_id, g.signup)
        assert facts['regular_growth_before'] == 900 and facts['regular_growth_delta'] == 90
        assert c.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid'),
                         dict(uid=g.user_id)).scalar_one() == 2090
        result = d1_service.decide_d1_login_with_connection(c, g.user_id, g.signup, 'normal', Random(42), .82, .82, {})
        assert result.positive_pp['growth'] == 3


@pytest.mark.parametrize('status,in_day,positive', [('succeeded', True, True),
    ('failed', True, False), ('succeeded', False, False)])
def test_payment_requires_actual_success_in_first_day(new_user, status, in_day, positive):
    g = new_user
    with engine.begin() as c:
        at = g.signup+timedelta(hours=1 if in_day else 24)
        c.execute(text('''INSERT INTO ops.payments(user_id,product_id,paid_at,amount_krw,status,provider_reference)
            SELECT :uid,product_id,:at,price_krw,:status,:ref FROM ops.products WHERE product_id=1'''),
            dict(uid=g.user_id, at=at, status=status, ref=f'd1-test-{g.user_id}'))
        assert fetch_d1_first_day_experience(c, g.user_id, g.signup)['successful_payment'] is positive


@pytest.mark.parametrize('positive', [False, True])
@pytest.mark.parametrize('mission', [False, True])
def test_owner_reads_actual_day0_once_and_reuses_normal_session_path(new_user, monkeypatch, positive, mission):
    g = new_user
    g.arguments.update(start_date=g.signup.date(), end_date=(g.signup+timedelta(days=2)).date(),
                       mission_policy_enabled=mission)
    rows = [record(g, g.signup+timedelta(days=i, hours=13)) for i in range(3)]
    generated = []
    def sessions(**kw):
        generated.append(kw)
        if kw.get('login_decision_override') is False:
            return []
        return [r.copy() for r in rows if r['started_at'].date() == kw['start_date']]
    monkeypatch.setattr(owner, 'generate_session_records_for_user', sessions)
    monkeypatch.setattr(stage, 'should_generate_crash', Mock(return_value=False))
    monkeypatch.setattr(stage, 'determine_stage_attempt_count', Mock(return_value=3))
    monkeypatch.setattr(stage, 'determine_stage_battle_result', Mock(return_value='loss'))
    monkeypatch.setattr(stage, 'determine_post_loss_action', Mock(return_value='immediate_retry'))
    monkeypatch.setattr(owner, 'generate_and_save_daily_growth_action_with_connection', Mock(return_value=None))
    monkeypatch.setattr(owner, 'generate_and_save_gacha_pull_results_with_connection', Mock(return_value=None))
    def draw(p, rng):
        rng.random()
        return positive
    draw = Mock(side_effect=draw)
    monkeypatch.setattr(d1_service, 'should_login', draw)
    decisions = []
    decide = owner.decide_d1_login_with_connection
    def watch(*args, **kw):
        decision = decide(*args, **kw)
        assert args[0].in_transaction() and not args[0].in_nested_transaction()
        decisions.append(decision)
        return decision
    monkeypatch.setattr(owner, 'decide_d1_login_with_connection', watch)
    generate_day = owner._generate_daily_analysis_sessions
    def twice(c, state, day, reconnect):
        plans = generate_day(c, state, day, reconnect)
        if day == g.signup.date()+timedelta(days=1):
            before = c.rng.getstate()
            assert generate_day(c, state, day, reconnect) == plans
            assert c.rng.getstate() == before
        return plans
    monkeypatch.setattr(owner, '_generate_daily_analysis_sessions', twice)
    owner.generate_and_save_user_analysis_period(**g.arguments)
    assert len(decisions) == draw.call_count == 1
    decision, = decisions
    assert decision.facts['losses'] == 3 and decision.facts['max_loss_streak'] == 3
    assert decision.negative_pp['loss'] == 2 and decision.negative_pp['two_losses'] == 5
    assert decision.negative_pp['three_losses'] == 10
    assert decision.probability == pytest.approx(.65)
    day1 = [kw for kw in generated if kw['start_date'] == decision.day]
    assert len(day1) == 1 and day1[0]['login_decision_override'] is positive
    with engine.connect() as c:
        days = c.execute(text("SELECT DISTINCT (started_at AT TIME ZONE 'Asia/Seoul')::date FROM ops.sessions WHERE user_id=:uid"), dict(uid=g.user_id)).scalars().all()
        assert (decision.day in days) is positive
        assert decision.day+timedelta(days=1) in days  # D2 remains possible after negative D1.
        assert_ledger(c, g.user_id)


def test_owner_d1_error_rolls_back_prior_day_session_stage_mission_and_ledger(new_user, monkeypatch):
    g = new_user
    g.arguments.update(start_date=g.signup.date(), end_date=(g.signup+timedelta(days=1)).date(),
                       mission_policy_enabled=True)
    monkeypatch.setattr(owner, 'generate_session_records_for_user', lambda **kw:
        [record(g, datetime.combine(kw['start_date'], datetime.min.time(), tzinfo=GAME_TIMEZONE)+timedelta(hours=13))])
    monkeypatch.setattr(stage, 'should_generate_crash', Mock(return_value=False))
    monkeypatch.setattr(owner, 'decide_d1_login_with_connection', Mock(side_effect=RuntimeError('D1 SELECT failed')))
    with engine.connect() as c:
        before = canonical_state(c, g.user_id)
    with pytest.raises(RuntimeError, match='D1 SELECT failed'):
        owner.generate_and_save_user_analysis_period(**g.arguments)
    with engine.connect() as c:
        assert canonical_state(c, g.user_id) == before


def test_right_censored_d1_never_draws_or_marks_absence(new_user, monkeypatch):
    g = new_user
    g.arguments.update(start_date=g.signup.date(), end_date=g.signup.date())
    decide = Mock(side_effect=AssertionError('future D1'))
    monkeypatch.setattr(owner, 'decide_d1_login_with_connection', decide)
    monkeypatch.setattr(owner, 'generate_session_records_for_user', Mock(return_value=[]))
    owner.generate_and_save_user_analysis_period(**g.arguments)
    decide.assert_not_called()


def prepare_bootstrap_plan(g, original_id):
    """Prepare a new synthetic initial plan, before any generated history exists."""
    user = next(u for u in owner.build_users(42, g.arguments['required_exp_by_level']) if u.user_id == original_id)
    user = replace(user, user_id=g.user_id)
    with engine.begin() as c:
        for table in ('resource_transactions', 'user_resources', 'user_characters', 'sessions'):
            c.execute(text('DELETE FROM ops.'+table+' WHERE user_id=:uid'), dict(uid=g.user_id))
        c.execute(text('''UPDATE ops.users SET signup_at=:signup,created_at=GREATEST(created_at,:signup),platform=:platform,current_power=:power,
            current_stage_id=:stage,account_level=:level,account_exp_total=:exp WHERE user_id=:uid'''),
            dict(uid=g.user_id, signup=user.signup_at, platform=user.platform, power=user.current_power, stage=user.current_stage_id,
                 level=user.account_level, exp=user.account_exp_total))
    return user


@pytest.mark.parametrize('original_id', [7, 12, 63, 98])
@pytest.mark.parametrize('positive', [False, True])
@pytest.mark.parametrize('fail_resources', [False, True])
def test_new_bootstrap_preserves_initial_state_and_never_infers_future_facts(context, monkeypatch, original_id, positive, fail_resources):
    g = context
    user = prepare_bootstrap_plan(g, original_id)
    draws = []
    def draw(p, rng):
        draws.append(p); rng.random(); return positive
    monkeypatch.setattr(d1_service, 'should_login', draw)
    decisions = []
    decide = d1_bootstrap_service.decide_d1_login_with_connection
    def watch(*args, **kw):
        decision = decide(*args, **kw)
        # No D1/D2 rows exist at the time of the actual draw.
        assert args[0].execute(text('SELECT count(*) FROM ops.sessions WHERE user_id=:uid AND started_at>=:at'),
            dict(uid=g.user_id, at=datetime.combine(decision.day, datetime.min.time(), tzinfo=GAME_TIMEZONE))).scalar_one() == 0
        decisions.append(decision)
        return decision
    monkeypatch.setattr(d1_bootstrap_service, 'decide_d1_login_with_connection', watch)
    if fail_resources:
        with engine.connect() as c:
            before = canonical_state(c, g.user_id)
        monkeypatch.setattr(owner, 'generate_and_save_initial_resources',
                            Mock(side_effect=RuntimeError('initial resource failure')))
        with pytest.raises(RuntimeError, match='initial resource failure'):
            owner.generate_and_save_user_bootstrap(user, ANALYSIS_START, g.arguments['stage_configs_by_id'],
                g.arguments['characters_by_id'], g.arguments['game_versions'])
        with engine.connect() as c:
            assert canonical_state(c, g.user_id) == before
        return
    owner.generate_and_save_user_bootstrap(user, ANALYSIS_START, g.arguments['stage_configs_by_id'],
        g.arguments['characters_by_id'], g.arguments['game_versions'])
    age = (ANALYSIS_START.date()-user.signup_at.date()).days
    assert len(draws) == len(decisions) == int(age >= 2)
    with engine.connect() as c:
        sessions = c.execute(text('SELECT started_at,ended_at FROM ops.sessions WHERE user_id=:uid ORDER BY started_at'),dict(uid=g.user_id)).all()
        assert all(user.signup_at <= s.started_at <= s.ended_at < ANALYSIS_START for s in sessions)
        assert all(a.ended_at <= b.started_at for a, b in zip(sessions, sessions[1:]))
        row = c.execute(text('SELECT current_stage_id,current_power FROM ops.users WHERE user_id=:uid'),dict(uid=g.user_id)).one()
        assert row == (user.current_stage_id,user.current_power)
        clears = c.execute(text('''SELECT DISTINCT a.stage_id FROM ops.stage_attempts a
            JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid AND a.result='win' ORDER BY 1'''),
            dict(uid=g.user_id)).scalars().all()
        assert clears == list(range(1,user.current_stage_id))
        if decisions:
            decision, = decisions
            assert any(s.started_at.date() == decision.day for s in sessions) is positive
            assert not decision.facts['regular_growth_delta'] and not decision.facts['successful_payment']
        violations = c.execute(text('''SELECT count(*) FROM ops.stage_party_members pm
            JOIN ops.stage_attempts a USING(stage_attempt_id) JOIN ops.sessions s USING(session_id)
            JOIN ops.user_characters uc USING(user_character_id)
            WHERE s.user_id=:uid AND (uc.user_id<>s.user_id OR uc.acquired_at>a.attempted_at)'''),dict(uid=g.user_id)).scalar_one()
        assert violations == 0


def test_new_bootstrap_reproduces_real_history_and_rng_without_persisted_rewrites(context, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    g = context
    user = prepare_bootstrap_plan(g, 12)
    snapshots=[];rngs=[]
    @contextmanager
    def rollback_run():
        with engine.connect() as c:
            tx=c.begin()
            try:
                yield c
                c.execute(text('SET CONSTRAINTS ALL IMMEDIATE'))
                snapshots.append(canonical_state(c,g.user_id))
            finally:
                tx.rollback()
    def factory(seed):
        rng=Random(seed);rngs.append(rng);return rng
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback_run))
    monkeypatch.setattr(owner,'random',SimpleNamespace(Random=factory))
    for _ in range(2):
        owner.generate_and_save_user_bootstrap(user,ANALYSIS_START,g.arguments['stage_configs_by_id'],
            g.arguments['characters_by_id'],g.arguments['game_versions'])
    assert snapshots[0]==snapshots[1] and rngs[0].getstate()==rngs[1].getstate()


def test_bootstrap_impossible_day0_fails_before_draw_and_keeps_initial_plan(context, monkeypatch):
    g=context
    user=prepare_bootstrap_plan(g,12)
    user=replace(user,signup_at=ANALYSIS_START-timedelta(days=1,seconds=1),current_stage_id=4)
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET signup_at=:at,created_at=:at,current_stage_id=4 WHERE user_id=:uid'),
            dict(uid=g.user_id,at=user.signup_at))
    draw=Mock(side_effect=AssertionError('cannot draw before real Day0 exists'))
    monkeypatch.setattr(d1_bootstrap_service,'decide_d1_login_with_connection',draw)
    with engine.connect() as c:before=canonical_state(c,g.user_id)
    with pytest.raises(ValueError,match='not enough time'):
        owner.generate_and_save_user_bootstrap(user,ANALYSIS_START,g.arguments['stage_configs_by_id'],
            g.arguments['characters_by_id'],g.arguments['game_versions'])
    draw.assert_not_called()
    with engine.connect() as c:assert canonical_state(c,g.user_id)==before


@pytest.mark.parametrize('common,expected', [(0, 0), (.70, .43)])
def test_owner_d1_crash_priority_and_shared_a_causes_use_actual_day0(new_user, monkeypatch, common, expected):
    from types import SimpleNamespace
    from src.models.session_models import SessionUserProfile
    g = new_user
    day = g.signup.date()+timedelta(days=1)
    with engine.begin() as c:
        for n in range(1, 6):
            insert_attempt(c, g.user_id, g.signup+timedelta(hours=n), 'loss', n)
        ctx = SimpleNamespace(connection=c, signup_at=g.signup,
            user_profile=SessionUserProfile(g.user_id, 'ios', 'normal', .82, 42),
            rng=Random(42), game_versions=g.arguments['game_versions'])
        state = owner._AnalysisPeriodState()
        state.next_day_login_probabilities[day] = common
        state.difficulty_day_penalties[g.signup.date()] = dict(three_losses=7,long_stay=8,incident_a=2)
        draw = Mock(wraps=d1_service.should_login)
        monkeypatch.setattr(d1_service, 'should_login', draw)
        monkeypatch.setattr(owner, 'generate_session_records_for_user', Mock(return_value=[]))
        before = ctx.rng.getstate()
        owner._generate_daily_analysis_sessions(ctx, state, day, [])
        owner._generate_daily_analysis_sessions(ctx, state, day, [])
        decision = state.d1_decisions[day]
        assert decision.probability == pytest.approx(expected)
        assert decision.negative_pp['three_losses'] == 10 and decision.negative_pp['long_stay'] == 8
        assert draw.call_count == int(common != 0)
        if common == 0:
            assert ctx.rng.getstate() == before and not decision.is_login


@pytest.mark.parametrize('reconnect_hour,unreturned', [(13, 0), (25, 1), (None, 1)])
def test_first_day_crash_uses_actual_reconnection_cutoff(new_user, reconnect_hour, unreturned):
    g = new_user
    with engine.begin() as c:
        sid = c.execute(text('SELECT session_id FROM ops.sessions WHERE user_id=:uid'),dict(uid=g.user_id)).scalar_one()
        c.execute(text("UPDATE ops.sessions SET end_reason='crash' WHERE session_id=:sid"),dict(sid=sid))
        rid = None; reconnected = None
        if reconnect_hour is not None:
            reconnected = g.signup+timedelta(hours=reconnect_hour)
            rid = c.execute(text('''INSERT INTO ops.sessions(user_id,platform,game_version_id,started_at,ended_at,end_reason)
                VALUES(:uid,'ios',1,:at,:end,'logout') RETURNING session_id'''),
                dict(uid=g.user_id, at=reconnected, end=reconnected+timedelta(minutes=1))).scalar_one()
        c.execute(text('''INSERT INTO ops.crash_events(user_id,session_id,game_version_id,occurred_at,
            crash_code,reconnected_session_id,reconnected_at) VALUES(:uid,:sid,1,:at,'controlled',:rid,:reconnected)'''),
            dict(uid=g.user_id,sid=sid,at=g.signup+timedelta(hours=12,minutes=30),rid=rid,reconnected=reconnected))
        facts = fetch_d1_first_day_experience(c, g.user_id, g.signup)
        assert facts['crashes'] == 1 and facts['unreconnected_crashes'] == unreturned


@pytest.mark.parametrize('character,in_day,expected', [(5,True,(True,False)),
    (5,False,(False,False)), (8,True,(False,True)), (8,False,(False,False))])
def test_first_acquisition_uses_actual_character_and_timestamp(context, character, in_day, expected):
    # Fresh synthetic acquisition plan: ADENA is already released at this signup.
    signup = datetime(2026,9,30,12,tzinfo=GAME_TIMEZONE)
    with engine.begin() as c:
        c.execute(text('UPDATE ops.users SET signup_at=:at,created_at=:at WHERE user_id=:uid'),dict(uid=context.user_id,at=signup))
        at = signup+timedelta(hours=1 if in_day else 12)
        from src.services.gacha_service import save_new_gacha_pull_result
        save_new_gacha_pull_result(c,context.user_id,None,at,'ADENA_PICKUP','free',0,character,300,'free_gacha')
        facts = fetch_d1_first_day_experience(c, context.user_id, signup)
        assert (facts['general_five'],facts['adena']) == expected


def test_actual_owner_day0_crash_skip_next_day_has_priority_over_d1_floor(new_user, monkeypatch):
    g = new_user
    g.arguments.update(start_date=g.signup.date(),end_date=(g.signup+timedelta(days=2)).date(),mission_policy_enabled=True)
    generated = []
    def sessions(**kw):
        generated.append(kw['start_date'])
        return [record(g,datetime.combine(kw['start_date'],datetime.min.time(),tzinfo=GAME_TIMEZONE)+timedelta(hours=13))]
    monkeypatch.setattr(owner,'generate_session_records_for_user',sessions)
    monkeypatch.setattr(stage,'should_generate_crash',Mock(side_effect=[True]+[False]*1000))
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='skip_next_day'))
    monkeypatch.setattr(owner,'generate_and_save_daily_growth_action_with_connection',Mock(return_value=None))
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',Mock(return_value=None))
    draw=Mock(side_effect=AssertionError('forced zero must not draw'))
    monkeypatch.setattr(d1_service,'should_login',draw)
    decisions=[]
    decide=owner.decide_d1_login_with_connection
    def watch(*args,**kw):
        d=decide(*args,**kw);decisions.append(d);return d
    monkeypatch.setattr(owner,'decide_d1_login_with_connection',watch)
    owner.generate_and_save_user_analysis_period(**g.arguments)
    decision,=decisions
    assert decision.probability==0 and decision.forced_no_login and not decision.is_login
    assert decision.facts['crashes']==decision.facts['unreconnected_crashes']==1
    assert decision.day not in generated and decision.day+timedelta(days=1) in generated
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM ops.sessions WHERE user_id=:uid AND (started_at AT TIME ZONE 'Asia/Seoul')::date=:day"),dict(uid=g.user_id,day=decision.day)).scalar_one()==0
        assert_ledger(c,g.user_id)
