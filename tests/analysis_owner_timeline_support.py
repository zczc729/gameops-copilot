"""Keep existing owner unit fixtures' opaque Timeline stubs at the new boundary.

These fixtures already mock the whole Timeline rather than its validation/SQL.
Expose their exact saved DTOs one by one; real Timeline behavior is covered by
the Timeline suites and the owner PostgreSQL/observer integration tests.
"""
from types import SimpleNamespace
from datetime import datetime, time, timedelta


def stub_owner_timeline(monkeypatch, owner, save):
    # This fixture replaces all economic SQL with opaque DTOs. Actual diamond
    # context/ledger validation is covered by the dedicated PostgreSQL owner tests.
    monkeypatch.setattr(owner, '_try_analysis_diamond_gacha', lambda *args: None)
    monkeypatch.setattr(owner, '_try_analysis_free_gacha', lambda *args: None)
    # These fixtures replace Stage as well as Timeline. Mirror the prepared-step
    # calendar callback using the fixture's fixed Attempt time before the owner
    # shortens its Session record; never query a real DB through their Mock.
    original_arm = owner._arm_analysis_causal_session
    active = []
    def arm(context, state, session, queue):
        active[:] = [context, state, session]
        return original_arm(context, state, session, queue)
    def prepare_incremental(**kwargs):
        prepared = owner.prepare_stage_session_with_connection(**kwargs)
        context, state, session = active
        result = prepared.result
        guaranteed = (result.stage_attempt_records[result.crash_attempt_index]["ended_at"]
                      if result.crash_attempt_index is not None else kwargs["session_ended_at"])
        boundary = datetime.combine(kwargs["session_started_at"].date()+timedelta(days=1), time.min,
                                    tzinfo=owner.GAME_TIMEZONE)
        while boundary < guaranteed:
            if context.start_date <= boundary.date() <= context.end_date:
                plan = state.event_plans.setdefault(boundary.date(), owner._DailyAnalysisEventPlan())
                owner._refresh_daily_mission_plan(context, plan, boundary.date(), [session], True, not_before=boundary)
            boundary += timedelta(days=1)
        return prepared  # The opaque fixture retains its existing deferred result contract.
    monkeypatch.setattr(owner, "_arm_analysis_causal_session", arm)
    monkeypatch.setattr(owner, "_prepare_incremental_stage_session_with_connection", prepare_incremental)

    def create(**kwargs):
        returned = save(**kwargs)
        return SimpleNamespace(phase=owner._AnalysisTimelinePhase.READY, payments=[],
                               next_event_index=0, returned=returned)

    def advance(*, connection, stage_records, cursor):
        payments = cursor.returned.payments
        if cursor.next_event_index == len(payments):
            cursor.phase = owner._AnalysisTimelinePhase.DRAINED
            return None
        payment = payments[cursor.next_event_index]
        cursor.payments.append(payment)
        cursor.next_event_index += 1
        if cursor.next_event_index == len(payments):
            cursor.phase = owner._AnalysisTimelinePhase.DRAINED
        return payment

    def finalize(*, connection, stage_records, cursor):
        assert cursor.phase is owner._AnalysisTimelinePhase.DRAINED
        cursor.phase = owner._AnalysisTimelinePhase.FINALIZED
        return cursor.returned

    monkeypatch.setattr(owner, "_create_analysis_timeline_cursor", create)
    monkeypatch.setattr(owner, "_advance_analysis_timeline_once", advance)
    monkeypatch.setattr(owner, "_finalize_analysis_timeline", finalize)


def prepare_empty_general_login(connection, user_id, day, player_type, base, crash, incident):
    """Opaque owner unit fixtures have no SQL Stage rows; isolate that participant."""
    from src.generators.general_login_generator import GeneralLoginDecision, calculate_general_login_probability
    facts = dict(attempts=0, losses=0, max_loss_streak=0, long_stay=False,
                 three_loss_experiences=[], long_stay_experiences=[])
    probability, general, combined = calculate_general_login_probability(player_type,base,crash,facts,incident)
    return GeneralLoginDecision(user_id,day,player_type,base,crash,probability,general,dict(incident),combined,facts)


