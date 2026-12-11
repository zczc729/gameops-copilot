"""Real owner Mission prefixes survive or cancel at actual prepared Crash boundaries."""
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators import stage_attempt_generator as stage, resource_generator, refund_generator
from src.services import data_generation_service as owner
from test_analysis_period_payment_postgres import context, record, assert_ledger, canonical_state
from test_analysis_refund_gap_completion_postgres import gap_owner, rows, saved_refund
from test_analysis_session_refund_economy_postgres import inside
from test_analysis_economic_runtime_postgres import TracedRandom, logical_results, logical_rng_arguments


def positive_mission(g, monkeypatch, offset):
    """Control valid draws at the original RNG sites; subsequent replans use future ranges."""
    reward = resource_generator.determine_daily_mission_gacha_ticket_reward
    completed = resource_generator.generate_daily_mission_completed_at
    g.mission_draws, g.proofs = [], []
    def draw_reward(**kwargs): reward(**kwargs); return 1
    def draw_time(**kwargs):
        sampled = completed(**kwargs)
        ranges = kwargs["session_time_ranges"]
        desired = g.second + timedelta(seconds=offset)
        if not g.mission_draws and any(a <= desired < b for a, b in ranges):
            at = desired
        else:
            at = ranges[0][0] + timedelta(seconds=1)
            assert ranges[0][0] <= at < ranges[0][1]
        g.mission_draws.append((tuple(ranges), at))
        return at
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", draw_reward)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", draw_time)
    complete = owner._complete_analysis_refund_if_due
    def completing(c, state, plan, at):
        runtime = state.economic_runtime
        daily = state.event_plans[at.date()]
        assert at < min(runtime.source_boundaries.values())
        g.proofs.append((daily.mission_saved, daily.mission_revision,
                         dict(runtime.source_boundaries), runtime.stage_cursor.pending_attempt.crash_occurred))
        return complete(c, state, plan, at)
    monkeypatch.setattr(owner, "_complete_analysis_refund_if_due", completing)


def crash_once(monkeypatch, occurrence, behavior="reconnect_within_10_minutes"):
    crash, post = stage.should_generate_crash, owner.select_post_crash_behavior
    count = 0
    def draw_crash(**kwargs):
        nonlocal count
        crash(**kwargs)
        count += 1
        return count == occurrence
    def draw_behavior(**kwargs): post(**kwargs); return behavior
    monkeypatch.setattr(stage, "should_generate_crash", draw_crash)
    monkeypatch.setattr(owner, "select_post_crash_behavior", draw_behavior)


@pytest.mark.parametrize("offset", [10, 50], ids=["Mission-before-refund", "Mission-after-refund"])
def test_planned_positive_mission_is_released_only_by_fixed_battle_prefix_and_owner_refunds(inside, monkeypatch, offset):
    g = inside
    positive_mission(g, monkeypatch, offset)
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1 and len(g.syncs) == 1
    assert len(g.mission_draws) == 1
    assert g.proofs[0][0] is (offset < 40)
    with engine.connect() as connection:
        mission, = connection.execute(text("SELECT completed_at,reward_ticket FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).all()
        assert mission == (g.second+timedelta(seconds=offset), 1)
        transactions = rows(connection, g.context.user_id)
        mission_row, = [r for r in transactions if r["transaction_type"] == "daily_mission_reward"]
        refund_rows = [r for r in transactions if r["transaction_type"] == "refund_revoke"]
        assert (mission_row["resource_transaction_id"] < min(r["resource_transaction_id"] for r in refund_rows)) is (offset < 40)
        assert_ledger(connection, g.context.user_id)
    if g.mode == "additional":
        assert g.syncs[0][1].current_gold == g.syncs[0][1].current_growth_material == 0
        assert not g.seen.results[1].stage_records.prepared.result.growth_retry_records


@pytest.mark.parametrize("offset", [10, 40, 600], ids=["survives", "same-time", "cancelled"])
def test_crash_battle_prefix_refund_and_post_crash_mission_replan_are_strictly_forward(inside, monkeypatch, offset):
    g = inside
    positive_mission(g, monkeypatch, offset)
    crash_once(monkeypatch, 1)
    g.run()
    assert g.outcomes == ["completed"] and len(g.syncs) == 1 and g.proofs[0][3] is True
    if offset == 40:
        assert g.proofs[0][0] is True  # Approved D2: Mission is saved before equal-time completion.
    state = g.seen.states[0]
    assert state.pending_crash_effects is None and state.last_resolved_crash_at is not None
    assert len(g.mission_draws) == (2 if offset == 600 else 1)
    with engine.connect() as connection:
        crash_at, reconnect_at = connection.execute(text("SELECT occurred_at,reconnected_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).one()
        assert g.candidate < crash_at < reconnect_at
        mission_at = connection.execute(text("SELECT completed_at FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one()
        assert mission_at == g.mission_draws[-1][1]
        if offset == 600:
            assert mission_at >= reconnect_at > crash_at > g.candidate
        else:
            assert mission_at < crash_at
        assert_ledger(connection, g.context.user_id)


def test_refund_changes_growth_then_later_crash_cancels_and_replans_only_future_mission(inside, monkeypatch):
    g = inside
    positive_mission(g, monkeypatch, 600)
    crash_once(monkeypatch, 2)
    g.run()
    assert g.outcomes == ["completed"] and len(g.mission_draws) == 2
    crash_session = g.seen.results[1].stage_records.prepared.result
    assert len(crash_session.stage_attempt_records) == 2
    assert crash_session.stage_attempt_records[0]["result"] == "loss"
    assert crash_session.stage_attempt_records[1]["result"] == "interrupted"
    if g.mode == "additional": assert not crash_session.growth_retry_records
    with engine.connect() as connection:
        crash_at = connection.execute(text("SELECT occurred_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one()
        assert g.candidate < crash_session.stage_attempt_records[0]["ended_at"] < crash_at < g.mission_draws[-1][1]
        assert_ledger(connection, g.context.user_id)


def test_resolved_old_crash_and_cancelled_mission_do_not_ban_next_normal_session_refund(inside, monkeypatch):
    g = inside
    g.candidate += timedelta(days=1)
    g.second = g.candidate-timedelta(seconds=40)
    g.rows[:] = [record(g.context, g.start, 20), record(g.context, g.second, 20)]
    # Additional fixture must use the actual later candidate as its generation cap.
    prepare = refund_generator.prepare_refund_request
    def preparing(**kwargs):
        return prepare(**{**kwargs, "completion_limit": max(kwargs["completion_limit"], g.candidate)})
    monkeypatch.setattr(refund_generator, "prepare_refund_request", preparing)
    reward = resource_generator.determine_daily_mission_gacha_ticket_reward
    completed = resource_generator.generate_daily_mission_completed_at
    def draw_reward(**kwargs): reward(**kwargs); return 1
    def draw_time(**kwargs):
        completed(**kwargs)
        a, b = kwargs["session_time_ranges"][0]
        desired = g.start+timedelta(minutes=10) if a.date() == g.start.date() else g.second+timedelta(seconds=10)
        assert a <= desired < b
        return desired
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", draw_reward)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", draw_time)
    crash_once(monkeypatch, 1, "stop_playing_same_day")
    g.run()
    state = g.seen.states[0]
    assert state.crash_cs_ticket_checked and state.stopped_dates
    assert state.last_resolved_crash_at < g.second and state.pending_crash_effects is None
    assert g.outcomes == ["completed"] and len(g.syncs) == 1
    previous = state.event_plans[g.start.date()]
    assert previous.mission_reward_ticket == 1 and not previous.mission_saved
    assert previous.mission_session is None and previous.mission_revision >= 2
    assert previous.mission_known_before.date() == g.second.date()
    with engine.connect() as connection:
        mission, = connection.execute(text("SELECT mission_date,completed_at FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).all()
        assert mission == (g.second.date(), g.second+timedelta(seconds=10))
        assert_ledger(connection, g.context.user_id)


def test_refund_mission_same_time_uses_approved_d2_order(inside, monkeypatch, caplog):
    g = inside
    positive_mission(g, monkeypatch, 40)
    g.run()
    assert g.outcomes == ["completed"] and len(g.syncs) == 1 and g.proofs[0][0] is True
    batch = g.seen.states[0].economic_runtime.same_time_batch
    assert batch.finished and [key.event_kind for key, ids in batch.receipts] == ["mission", "refund_completion"]
    with engine.connect() as connection:
        assert saved_refund(connection, g.context.user_id)["status"] == "completed"
        assert connection.execute(text("SELECT COUNT(*) FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one() == 1
        assert_ledger(connection, g.context.user_id)


def test_a2_midnight_entry_plans_mission_before_refund_not_after_future_crash(inside, monkeypatch, caplog):
    g = inside
    g.second = g.start.replace(hour=23, minute=59, second=20)
    g.candidate = g.second+timedelta(seconds=50)
    g.rows[:] = [record(g.context, g.start, 1), record(g.context, g.second, 20)]
    reward, completed = resource_generator.determine_daily_mission_gacha_ticket_reward, resource_generator.generate_daily_mission_completed_at
    draws = []
    def draw_reward(**kwargs):
        reward(**kwargs)
        result = int(bool(draws))
        draws.append(result)
        return result
    def draw_time(**kwargs):
        completed(**kwargs)
        a, b = kwargs["session_time_ranges"][0]
        assert a+timedelta(seconds=1) < b
        return a+timedelta(seconds=1)
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", draw_reward)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", draw_time)
    crash_once(monkeypatch, 1, "stop_playing_same_day")
    g.run()
    assert g.outcomes == ["completed"] and len(g.complete_calls) == 1 and g.runtimes
    day = g.candidate.date()
    assert g.seen.states[0].event_plans[day].mission_planned_at == g.candidate.replace(hour=0, minute=0, second=0)
    with engine.connect() as connection:
        mission_at = connection.execute(text("SELECT completed_at FROM ops.daily_mission_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one()
        crash_at = connection.execute(text("SELECT occurred_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).scalar_one()
        assert mission_at < g.candidate < crash_at
        assert saved_refund(connection, g.context.user_id)["status"] == "completed"
        assert_ledger(connection, g.context.user_id)


@pytest.mark.parametrize("survives", [False, True], ids=["cancel-and-replan", "survives-crash"])
def test_no_refund_mission_rng_replan_and_crash_sql_match_original_algorithm(gap_owner, monkeypatch, survives):
    g = gap_owner
    reward, completed = resource_generator.determine_daily_mission_gacha_ticket_reward, resource_generator.generate_daily_mission_completed_at
    observations, draws, rngs = [], [], []
    def rng_factory(seed):
        value = TracedRandom(seed); rngs.append(value); return value
    monkeypatch.setattr(owner.random, "Random", rng_factory)
    def draw_reward(**kwargs): reward(**kwargs); return 1
    def draw_time(**kwargs):
        completed(**kwargs)
        at = (g.start+timedelta(seconds=1 if survives else 600) if not draws
              else kwargs["session_time_ranges"][0][0]+timedelta(seconds=1))
        assert any(a <= at < b for a, b in kwargs["session_time_ranges"])
        draws.append(at)
        return at
    monkeypatch.setattr(owner, "determine_daily_mission_gacha_ticket_reward", draw_reward)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", draw_time)
    monkeypatch.setattr(stage, "determine_stage_attempt_count", Mock(return_value=4))
    @contextmanager
    def rollback_owner():
        with engine.connect() as connection:
            transaction, sql = connection.begin(), []
            def capture(conn, cursor, statement, params, execution_context, many): sql.append((" ".join(statement.split()), many))
            event.listen(connection, "before_cursor_execute", capture)
            try:
                yield connection
                event.remove(connection, "before_cursor_execute", capture)
                crash_ids = dict(connection.execute(text("SELECT crash_event_id,occurred_at FROM ops.crash_events WHERE user_id=:uid"), dict(uid=g.context.user_id)).all())
                def links(value):
                    if isinstance(value, dict):
                        return {key: (crash_ids[item] if key == "reconnect_crash_event_id" and item is not None else links(item))
                                for key, item in value.items()}
                    if isinstance(value, (tuple, list)): return [links(item) for item in value]
                    return value
                observations.append((sql, canonical_state(connection, g.context.user_id), logical_results(g.seen.results),
                    [(r.getstate(), links(logical_rng_arguments(r.calls))) for r in rngs], list(draws)))
                assert g.seen.states[0].economic_runtime is None
            finally:
                if event.contains(connection, "before_cursor_execute", capture): event.remove(connection, "before_cursor_execute", capture)
                transaction.rollback()
    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_owner))
    wrapped = owner._refresh_daily_mission_plan
    for algorithm in (owner._replan_daily_analysis_mission, wrapped):
        draws.clear(); rngs.clear()
        for value in vars(g.seen).values(): value.clear()
        with monkeypatch.context() as patch:
            crash_once(patch, 1)
            patch.setattr(owner, "_refresh_daily_mission_plan", algorithm)
            owner.generate_and_save_user_analysis_period(**g.context.arguments)
    assert observations[0] == observations[1]
    assert len(observations[0][-1]) == (1 if survives else 2)


@pytest.mark.parametrize("failure", ["mission", "post-crash"])
def test_mission_or_crash_effect_error_rolls_back_refund_and_entire_owner(inside, monkeypatch, failure):
    g = inside
    positive_mission(g, monkeypatch, 10 if failure == "mission" else 600)
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    if failure == "mission":
        from src.services import analysis_session_timeline_service as timeline
        save = timeline.save_completed_daily_mission
        def fail(**kwargs):
            save(**kwargs)
            kwargs["connection"].execute(text("SELECT 1/0"))
        monkeypatch.setattr(timeline, "save_completed_daily_mission", fail)
    else:
        crash_once(monkeypatch, 1)
        apply = owner._apply_post_crash_behavior
        def fail(c, *args):
            apply(c, *args)
            c.connection.execute(text("SELECT 1/0"))
        monkeypatch.setattr(owner, "_apply_post_crash_behavior", fail)
    with pytest.raises(DBAPIError): g.run()
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
    state = g.seen.states[0]
    if failure == "mission": assert not state.event_plans[g.start.date()].mission_saved
    else: assert state.pending_crash_effects is not None


@pytest.mark.parametrize("change", ["revision", "published-payload"])
def test_coordinator_rejects_stale_mission_proof_before_completion_and_rolls_back(inside, monkeypatch, change):
    g = inside
    positive_mission(g, monkeypatch, 50 if change == "revision" else 10)
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    advance = owner._advance_analysis_economy
    changed = False
    def advancing(c, state, runtime):
        nonlocal changed
        tl = runtime.timeline_cursor
        if (not changed and runtime.active_session is not None and tl is not None
                and tl.next_event_index < len(tl.plan.events) and tl.plan.events[tl.next_event_index][0] > g.candidate):
            daily = state.event_plans[g.second.date()]
            if change == "revision": daily.mission_revision += 1
            else: daily.mission_completed_at += timedelta(microseconds=1)
            changed = True
        return advance(c, state, runtime)
    monkeypatch.setattr(owner, "_advance_analysis_economy", advancing)
    with pytest.raises(RuntimeError, match="mission_source_revision_changed"): g.run()
    assert changed and not g.complete_calls
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before


def test_bad_post_crash_replan_is_not_time_adjusted_and_cannot_survive_owner_rollback(inside, monkeypatch):
    g = inside
    positive_mission(g, monkeypatch, 600)
    crash_once(monkeypatch, 1)
    completed = owner.generate_daily_mission_completed_at
    calls = 0
    def bad(**kwargs):
        nonlocal calls
        sampled = completed(**kwargs)
        calls += 1
        return sampled if calls == 1 else g.second+timedelta(seconds=10)
    monkeypatch.setattr(owner, "generate_daily_mission_completed_at", bad)
    with engine.connect() as connection: before = canonical_state(connection, g.context.user_id)
    with pytest.raises(RuntimeError, match="no matching session"): g.run()
    assert calls == 2 and g.seen.states[0].pending_crash_effects is not None
    with engine.connect() as connection: assert canonical_state(connection, g.context.user_id) == before
