"""EOF evidence is control-flow evidence, not an alias for the last ledger time."""
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.services import data_generation_service as owner
from test_analysis_cross_day_refund_sources import sources


@pytest.fixture
def closed_period(sources):
    g=sources
    g.context=replace(g.context,required_refund_source=None,required_refund_available_from=None)
    g.state.last_completed_session=g.previous
    g.state.event_plans={day:owner._DailyAnalysisEventPlan() for day in
        (g.context.start_date+timedelta(days=n) for n in range((g.context.end_date-g.context.start_date).days+1))}
    g.state.event_plans[g.context.start_date]=g.past
    g.barrier=owner._AnalysisPeriodBarrier(g.context.connection,g.context.connection.get_transaction(),
        generated_through=g.context.end_date,drained_through=g.context.end_date,
        extra_session_closed=True,final_runner_returned=True)
    g.state.period_barrier=g.barrier
    g.context.connection.reset_mock()
    yield g
    g.context.connection.execute.assert_not_called()
    g.context.connection.reset_mock()


def test_closed_quiet_calendar_has_no_implicit_known_before_or_database_access(closed_period):
    g=closed_period
    assert owner._check_analysis_period_end_sources(g.context,g.state) is None
    g.context.connection.execute.assert_not_called()
    g.context.rng.assert_not_called()
    assert g.state.economic_runtime is None
    q,h=owner._analysis_period_bounds(g.context)
    assert h-q==timedelta(microseconds=1) and q.date()==g.context.end_date


@pytest.mark.parametrize('field,value,reason',[
    ('generated_through',None,'e1_generation_not_closed'),
    ('extra_session_closed',False,'e1_additional_session_unresolved'),
    ('drained_through',None,'e1_runner_not_closed'),
    ('final_runner_returned',False,'e1_runner_not_closed'),
])
def test_eof_requires_real_generation_and_drain_sites(closed_period,field,value,reason):
    g=closed_period;setattr(g.barrier,field,value)
    assert owner._check_analysis_period_end_sources(g.context,g.state)==reason


@pytest.mark.parametrize('issue,reason',[
    ('pending-crash','e1_crash_followups_unresolved'),
    ('missing-date','e1_calendar_input_unconfirmed'),
    ('positive-mission','e1_mission_source_unresolved'),
    ('cancelled-replan','e1_mission_source_unresolved'),
    ('growth','e1_daily_source_unresolved'),
    ('gacha','e1_daily_source_unresolved'),
    ('in-period-reconnect','e1_pending_in_period_reconnection'),
])
def test_unclosed_source_is_not_inferred_from_empty_queue(closed_period,issue,reason):
    g=closed_period
    daily=g.state.event_plans[g.context.end_date]
    q,h=owner._analysis_period_bounds(g.context)
    if issue=='pending-crash':g.state.pending_crash_effects=(1,g.previous.record['ended_at'])
    elif issue=='missing-date':g.state.event_plans.pop(g.context.end_date)
    elif issue=='positive-mission':daily.mission_reward_ticket=1;daily.mission_completed_at=q;daily.mission_session=g.previous
    elif issue=='cancelled-replan':daily.mission_reward_ticket=1
    elif issue=='growth':daily.growth_session=g.previous
    elif issue=='gacha':daily.gacha_session=g.previous
    else:
        reconnect=owner._PlannedAnalysisSession(dict(user_id=42,started_at=q-timedelta(hours=1),ended_at=q,end_reason='logout'),reconnect_crash_event_id=10)
        g.state.last_resolved_crash_at=g.previous.record['ended_at']
        g.state.resolved_reconnection=reconnect
        g.state.pending_reconnections[q.date()]=[reconnect]
    assert owner._check_analysis_period_end_sources(g.context,g.state)==reason


def test_passed_barrier_is_bound_to_original_transaction_and_mission_versions(closed_period):
    g=closed_period
    g.context.connection.in_transaction.return_value=True
    g.barrier.phase='passed'
    g.barrier.mission_versions={day:p.mission_revision for day,p in g.state.event_plans.items()}
    assert owner._assert_analysis_period_barrier(g.context,g.state) is g.barrier
    g.state.event_plans[g.context.end_date].mission_revision+=1
    with pytest.raises(RuntimeError,match='Mission inputs changed'):
        owner._assert_analysis_period_barrier(g.context,g.state)
    assert g.barrier.phase=='failed'


@pytest.mark.parametrize('issue',['connection','transaction','ended','failed'])
def test_barrier_cannot_be_reused_after_rollback_or_with_another_owner(closed_period,issue):
    g=closed_period;g.context.connection.in_transaction.return_value=True
    if issue=='connection':g.barrier.connection=Mock(spec=Connection)
    elif issue=='transaction':g.barrier.transaction=object()
    elif issue=='ended':g.context.connection.in_transaction.return_value=False
    else:g.barrier.phase='failed'
    with pytest.raises(RuntimeError):owner._assert_analysis_period_barrier(g.context,g.state)


@pytest.mark.parametrize('issue,reason',[
    ('snapshot','e1_economy_snapshot_mismatch'),
    ('reference','e1_economy_snapshot_mismatch'),
    ('unexecuted-final-queue','e1_session_queue_open'),
])
def test_generation_end_cannot_replace_actual_session_completion_evidence(closed_period,issue,reason):
    g=closed_period
    if issue=='snapshot':g.state.last_completed_session_economy=None
    elif issue=='reference':g.state.last_completed_session=None
    else:g.barrier.final_initial_queue=(g.queue[0],)
    assert owner._check_analysis_period_end_sources(g.context,g.state)==reason
