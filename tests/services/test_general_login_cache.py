"""One normal login plan per user/date, preserving the existing RNG draw site."""
from datetime import date, datetime, timedelta
from random import Random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.generation_config import GAME_TIMEZONE
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as owner


@pytest.fixture(autouse=True)
def no_sql_stage_rows(monkeypatch):
    from analysis_owner_timeline_support import prepare_empty_general_login
    monkeypatch.setattr(owner, 'prepare_general_login_decision_with_connection', prepare_empty_general_login)


@pytest.mark.parametrize('positive', [False, True])
def test_general_positive_and_negative_plans_are_cached_without_an_extra_draw(monkeypatch, positive):
    day = date(2026, 9, 26)
    at = datetime.combine(day, datetime.min.time(), tzinfo=GAME_TIMEZONE)
    ctx = SimpleNamespace(signup_at=None, connection=Mock(),
        user_profile=SessionUserProfile(1, 'ios', 'normal', .82, 42), rng=Random(42), game_versions=[])
    state = owner._AnalysisPeriodState()
    record = dict(user_id=1, started_at=at, ended_at=at+timedelta(minutes=30),
                  game_version_id=1, platform='ios', end_reason='logout')
    def generate(**kw):
        kw['rng'].random()
        return [record] if positive else []
    generate = Mock(side_effect=generate)
    monkeypatch.setattr(owner, 'generate_session_records_for_user', generate)
    first = owner._generate_daily_analysis_sessions(ctx, state, day, [])
    after = ctx.rng.getstate()
    assert owner._generate_daily_analysis_sessions(ctx, state, day, []) == first
    assert ctx.rng.getstate() == after
    assert not state.d1_session_plans and day in state.general_session_plans
    generate.assert_called_once()
    assert 'login_decision_override' not in generate.call_args.kwargs
    if first:
        first[0].session_id = 77
        assert owner._generate_daily_analysis_sessions(ctx, state, day, []) == []


def test_general_plan_error_propagates_without_a_success_cache(monkeypatch):
    day = date(2026,9,26)
    ctx = SimpleNamespace(signup_at=None, connection=Mock(),
        user_profile=SessionUserProfile(1,'ios','normal',.82,42),rng=Random(42),game_versions=[])
    state = owner._AnalysisPeriodState()
    monkeypatch.setattr(owner,'generate_session_records_for_user',Mock(side_effect=RuntimeError('session error')))
    with pytest.raises(RuntimeError,match='session error'):
        owner._generate_daily_analysis_sessions(ctx,state,day,[])
    assert day not in state.general_session_plans
