"""Small real Stage/Timeline transactions with explicit start, middle and end boundaries."""
from copy import deepcopy
from datetime import timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generators import stage_attempt_generator as gen
from src.models.stage_attempt_models import StagePaymentGrant
from src.repositories.stage_attempt_repository import fetch_player_simulation_state
from src.repositories.user_character_repository import fetch_user_character_state
from src.services import stage_attempt_service as service, analysis_session_timeline_service as timeline
from test_analysis_session_timeline_postgres import context, payment, mission, START, END, force_battles, snapshot
from test_analysis_period_payment_postgres import canonical_state


class TracedRandom:
    def __init__(self, seed):
        self.inner, self.calls = random.Random(seed), []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, deepcopy(args), deepcopy(kwargs)))
            return getattr(self.inner, name)(*args, **kwargs)
        return call


def initialize(connection, c, payments=(), *, crash=False, seed=42):
    """Use the original state/Party functions and shared public initialization path."""
    rng = TracedRandom(seed)
    state = fetch_player_simulation_state(connection, c.user_id)
    levels, powers, owned, acquired = fetch_user_character_state(connection, c.user_id)
    adena = next(cid for cid, config in c.characters.items() if config.character_code == "ADENA")
    party, power_snapshot, bonus = gen.generate_stage_session_party(
        player_type="normal", owned_character_ids=sorted(owned), session_started_at=START,
        acquired_at_by_character_id=acquired, power_contribution_by_character_id=powers,
        adena_character_id=adena, rng=rng)
    incident = dict(starts_at=START, ends_at=END, target_platform="ios", target_version_id=1,
        target_stage_id=3, parameter_config=dict(baseline_crash_probability=.01,
        incident_crash_probability=.18, crash_code="INCREMENTAL_TEST")) if crash else None
    ctx, cursor = gen._create_stage_session_execution(
        c.session_id, "normal", START, c.end, state, c.stages, c.levels, party, power_snapshot,
        levels, bonus, None, rng, platform="ios" if crash else None,
        game_version_id=1 if crash else None, incident_rule=incident,
        payment_grants=[StagePaymentGrant(p.paid_at, p.grant_gold, p.grant_material) for p in payments])
    storage = service._create_incremental_stage_records_cursor(connection, c.user_id, ctx, cursor, owned, payments)
    tl = timeline._create_incremental_analysis_timeline_cursor(connection, storage)
    return SimpleNamespace(ctx=ctx, cursor=cursor, storage=storage, tl=tl, rng=rng, incident=incident)


def drain(connection, run):
    saved = []
    while run.tl.phase is timeline._AnalysisTimelinePhase.READY:
        value = timeline._advance_analysis_timeline_once(connection, run.storage.records, run.tl)
        if value is not None: saved.append(value)
    return saved


def publish(connection, run, at, kind="stamina", missions=()):
    timeline._publish_analysis_timeline_events(connection, run.storage, run.tl, at, kind, missions)
    return drain(connection, run)


def finish_session(connection, run, missions=()):
    result = run.cursor.result
    end = result.stage_attempt_records[result.crash_attempt_index]["ended_at"] if result.crash_attempt_index is not None else run.ctx.session_ended_at
    publish(connection, run, end, missions=missions)
    assert run.tl.phase is timeline._AnalysisTimelinePhase.WAITING
    gen._finalize_stage_session(run.ctx, run.cursor)
    records = service._close_incremental_stage_records(connection, run.storage,
        game_version_id=1 if run.incident else None, incident_rule=run.incident)
    timeline._close_analysis_timeline_input(connection, run.storage, run.tl, missions)
    drain(connection, run)
    assert run.tl.phase is timeline._AnalysisTimelinePhase.DRAINED
    returned = timeline._finalize_analysis_timeline(connection, records, run.tl)
    return returned


def configure(monkeypatch, *, count=2, outcome="win", repeat=False, crash=False):
    force_battles(monkeypatch, results=(outcome,) * count)
    monkeypatch.setattr(gen, "determine_stage_attempt_count", Mock(return_value=count))
    if repeat:
        monkeypatch.setattr(gen, "should_attempt_new_stage", Mock(side_effect=[True, False]))
    if crash:
        monkeypatch.setattr(gen, "should_generate_crash", Mock(side_effect=[False] * (count - 1) + [True]))


def ledger(connection, uid):
    return connection.execute(text("""SELECT resource_transaction_id,resource_type,amount_delta,balance_after,
        transaction_type,reference_type,reference_id,occurred_at FROM ops.resource_transactions
        WHERE user_id=:uid ORDER BY resource_transaction_id"""), dict(uid=uid)).mappings().all()


def assert_balances(connection, uid):
    assert connection.execute(text("""WITH ordered AS (
        SELECT balance_after,SUM(amount_delta) OVER(PARTITION BY resource_type
            ORDER BY occurred_at,resource_transaction_id ROWS UNBOUNDED PRECEDING) AS expected
        FROM ops.resource_transactions WHERE user_id=:uid)
        SELECT COUNT(*) FROM ordered WHERE balance_after<>expected"""), dict(uid=uid)).scalar_one() == 0
    assert connection.execute(text("""SELECT COUNT(*) FROM ops.user_resources u WHERE user_id=:uid AND balance<>(
        SELECT COALESCE(SUM(amount_delta),0) FROM ops.resource_transactions t
        WHERE t.user_id=u.user_id AND t.resource_type=u.resource_type)"""), dict(uid=uid)).scalar_one() == 0


def test_start_records_are_saved_once_without_future_rewards_and_timeline_can_wait(context, monkeypatch):
    c = context
    configure(monkeypatch, repeat=True)
    with engine.begin() as connection:
        run = initialize(connection, c)
        for i in range(2):
            step = gen._prepare_stage_attempt_step(run.ctx, run.cursor)
            rng_before = run.rng.inner.getstate()
            gen._start_stage_attempt_step(run.ctx, run.cursor)
            assert run.rng.inner.getstate() == rng_before
            before = len(ledger(connection, c.user_id))
            attempt_id = service._save_incremental_stage_attempt(connection, run.storage, i)
            assert service._save_incremental_stage_attempt(connection, run.storage, i) == attempt_id
            assert len(ledger(connection, c.user_id)) == before  # Record saving has no economic side effect.
            assert connection.execute(text("SELECT COUNT(*) FROM ops.stage_attempts WHERE session_id=:sid"), dict(sid=c.session_id)).scalar_one() == i + 1
            assert connection.execute(text("SELECT COUNT(*) FROM ops.stage_party_members WHERE stage_attempt_id=:aid"), dict(aid=attempt_id)).scalar_one() == 3
            members = connection.execute(text("SELECT slot_number,user_character_id,character_power_snapshot "
                "FROM ops.stage_party_members WHERE stage_attempt_id=:aid ORDER BY slot_number"), dict(aid=attempt_id)).all()
            assert members == [(slot, run.storage.records.prepared.user_character_id_by_character_id[cid],
                                step.party_power_snapshot[cid])
                               for slot, cid in enumerate(run.ctx.party_character_ids, 1)]
            connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            assert run.storage.records.stage_attempt_ids[i] == attempt_id
            # Start publishes earlier end effects and this start cost in the original priority order.
            publish(connection, run, step.attempt_record["attempted_at"])
            assert run.tl.phase is timeline._AnalysisTimelinePhase.WAITING and not run.tl.input_closed
            assert not [row for row in ledger(connection, c.user_id)
                        if row["transaction_type"] == "stage_reward" and row["reference_id"] == attempt_id]
            if i == 1:
                cost, = [row for row in ledger(connection, c.user_id)
                         if row["transaction_type"] == "stage_cost" and row["reference_id"] == attempt_id]
                assert cost["occurred_at"] == step.attempt_record["attempted_at"]
                assert cost["amount_delta"] == -step.attempt_record["stamina_spent"] == -20
            with pytest.raises(RuntimeError, match="input is still open"):
                timeline._finalize_analysis_timeline(connection, run.storage.records, run.tl)
            publish(connection, run, step.attempt_record["ended_at"], "payment")
            gen._finish_stage_attempt_step(run.ctx, run.cursor)
        returned = finish_session(connection, run)
        assert returned.stage_records is run.storage.records and run.cursor.phase is gen._StageSessionPhase.FINALIZED
        assert timeline._finalize_analysis_timeline(connection, run.storage.records, run.tl) is returned
        assert service._close_incremental_stage_records(connection, run.storage) is returned.stage_records
        assert_balances(connection, c.user_id)


@pytest.mark.parametrize("paid_at_end", [False, True])
def test_payment_source_sequence_is_applied_once_to_database_and_memory(context, monkeypatch, paid_at_end):
    c = context
    configure(monkeypatch, count=1, outcome="loss")
    with engine.begin() as connection:
        # Real baseline duration is determined by the same configuration before publishing.
        payments = (payment(c, 90 if paid_at_end else 0, sequence=7), payment(c, 90 if paid_at_end else 1, product=3, sequence=8))
        if paid_at_end:
            payments = payments[::-1]  # Stage grant 입력과 실제 sequence 순서가 달라도 같은 지급이다.
        run = initialize(connection, c, payments)
        step = gen._prepare_stage_attempt_step(run.ctx, run.cursor)
        if paid_at_end: assert step.attempt_record["ended_at"] == payments[0].paid_at
        gen._start_stage_attempt_step(run.ctx, run.cursor)
        service._save_incremental_stage_attempt(connection, run.storage, 0)
        publish(connection, run, step.attempt_record["attempted_at"])
        publish(connection, run, step.attempt_record["ended_at"], "payment")
        assert run.cursor.payment_grant_cursor == 2
        assert run.cursor.result.updated_player_state.current_gold == 100001
        before = deepcopy(run.cursor.result.updated_player_state)
        for saved in run.tl.payments: service._apply_incremental_stage_payment(connection, run.storage, saved)
        assert run.cursor.result.updated_player_state == before
        assert [p.prepared.payment_sequence for p in run.tl.payments] == [7, 8]
        gen._finish_stage_attempt_step(run.ctx, run.cursor)
        result = finish_session(connection, run)
        assert len(result.payments) == 2
        for saved in result.payments:
            count = connection.execute(text("SELECT COUNT(*) FROM ops.resource_transactions WHERE transaction_type='payment_grant' AND reference_type='payment' AND reference_id=:pid"), dict(pid=saved.payment_id)).scalar_one()
            assert count == (4 if saved.prepared.product_id == 2 else 1)
        assert_balances(connection, c.user_id)


@pytest.mark.parametrize("change", ["win", "grant", "revoke"])
def test_midbattle_resource_only_sync_preserves_future_win_progress_and_changes_end_growth(context, monkeypatch, change):
    c = context
    configure(monkeypatch, count=1, outcome="win" if change == "win" else "loss")
    with engine.begin() as connection:
        if change == "revoke":
            for resource, amount in (("gold", 1000), ("growth_material", 30)):
                connection.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,:resource,:amount,'admin_adjustment',:at)"),
                    dict(uid=c.user_id, resource=resource, amount=amount, at=START - timedelta(seconds=1)))
        run = initialize(connection, c)
        step = gen._prepare_stage_attempt_step(run.ctx, run.cursor)
        gen._start_stage_attempt_step(run.ctx, run.cursor)
        service._save_incremental_stage_attempt(connection, run.storage, 0)
        publish(connection, run, step.attempt_record["attempted_at"])
        state = run.cursor.result.updated_player_state
        progress = (state.current_stage_id, list(state.cleared_stage_ids), dict(state.attempt_counts_by_stage_id), state.account_exp_total, state.account_level, state.user_power)
        at = step.attempt_record["attempted_at"] + timedelta(seconds=1)
        for resource, amount in (("gold", 1000), ("growth_material", 30)):
            connection.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES (:uid,:resource,:amount,'admin_adjustment',:at)"),
                dict(uid=c.user_id, resource=resource, amount=-amount if change == "revoke" else amount, at=at))
        forbidden = Mock(side_effect=AssertionError("future Attempt results must not be loaded during sync"))
        monkeypatch.setattr(service, "fetch_player_simulation_state", forbidden)
        service._sync_incremental_stage_resources(connection, run.storage, at)
        forbidden.assert_not_called()
        assert (state.current_gold, state.current_growth_material) == ((1, 1) if change == "revoke" else (1001, 31))
        assert (state.current_stage_id, state.cleared_stage_ids, state.attempt_counts_by_stage_id,
                state.account_exp_total, state.account_level, state.user_power) == progress
        publish(connection, run, step.attempt_record["ended_at"], "payment")
        gen._finish_stage_attempt_step(run.ctx, run.cursor)
        assert len(run.cursor.result.growth_retry_records) == int(change == "grant")
        finish_session(connection, run)
        assert_balances(connection, c.user_id)


@pytest.mark.parametrize("mode", ["win", "growth", "mission", "crash"])
def test_incremental_and_existing_bulk_path_have_identical_logical_rows_result_and_rng(context, monkeypatch, mode):
    c = context
    payments = (payment(c, 90, sequence=1),) if mode in ("growth", "mission") else ()
    missions = (mission(c, 90),) if mode == "mission" else ()
    evidence = []
    for incremental in (False, True):
        configure(monkeypatch, count=2, outcome="loss" if mode == "growth" else "win", crash=mode == "crash")
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                if incremental:
                    run = initialize(connection, c, payments, crash=mode == "crash")
                    while run.cursor.phase is gen._StageSessionPhase.READY:
                        step = gen._prepare_stage_attempt_step(run.ctx, run.cursor)
                        if step is None: break
                        gen._start_stage_attempt_step(run.ctx, run.cursor)
                        service._save_incremental_stage_attempt(connection, run.storage, len(run.cursor.result.stage_attempt_records) - 1)
                        publish(connection, run, step.attempt_record["attempted_at"], missions=missions)
                        publish(connection, run, step.attempt_record["ended_at"], "payment", missions)
                        gen._finish_stage_attempt_step(run.ctx, run.cursor)
                    result = finish_session(connection, run, missions)
                    rng = run.rng
                else:
                    rng = TracedRandom(42)
                    incident = dict(starts_at=START, ends_at=END, target_platform="ios", target_version_id=1,
                        target_stage_id=3, parameter_config=dict(baseline_crash_probability=.01, incident_crash_probability=.18, crash_code="INCREMENTAL_TEST")) if mode == "crash" else None
                    prepared = service.prepare_stage_session_with_connection(connection, c.user_id, c.session_id,
                        "normal", START, c.end, c.stages, c.levels, c.characters, None, rng,
                        platform="ios" if incident else None, game_version_id=1 if incident else None,
                        incident_rule=incident, prepared_payments=payments)
                    records = service.save_stage_session_records_with_connection(connection, c.user_id, c.session_id,
                        prepared, game_version_id=1 if incident else None, incident_rule=incident)
                    result = timeline.save_analysis_session_timeline_with_connection(connection, records, payments, missions)
                connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
                assert_balances(connection, c.user_id)
                evidence.append((deepcopy(result.stage_records.prepared.result), canonical_state(connection, c.user_id),
                    tuple(p.prepared for p in result.payments), tuple(m.planned for m in result.missions),
                    result.cancelled_payments, rng.inner.getstate(), deepcopy(rng.calls)))
            finally: transaction.rollback()
    assert evidence[0] == evidence[1]


@pytest.mark.parametrize("fault", ["party", "timeline"])
def test_db_failure_fails_cursors_and_external_rollback_removes_records_and_economics(context, monkeypatch, fault):
    c = context
    configure(monkeypatch, count=1)
    with engine.connect() as connection: before = snapshot(connection, c)
    with engine.connect() as connection:
        transaction = connection.begin()
        run = initialize(connection, c)
        gen._prepare_stage_attempt_step(run.ctx, run.cursor)
        gen._start_stage_attempt_step(run.ctx, run.cursor)
        if fault == "party":
            real = service.insert_stage_party_member_records
            def fail(**kwargs):
                real(**kwargs)
                kwargs["connection"].execute(text("SELECT 1 / 0"))
            monkeypatch.setattr(service, "insert_stage_party_member_records", fail)
            with pytest.raises(DBAPIError): service._save_incremental_stage_attempt(connection, run.storage, 0)
        else:
            service._save_incremental_stage_attempt(connection, run.storage, 0)
            publish(connection, run, START)
            publish(connection, run, run.cursor.pending_attempt.attempt_record["ended_at"], "payment")
            gen._finish_stage_attempt_step(run.ctx, run.cursor)
            timeline._publish_analysis_timeline_events(connection, run.storage, run.tl, c.end)
            monkeypatch.setattr(timeline, "save_stage_reward_transactions", lambda **kw: kw["connection"].execute(text("SELECT 1 / 0")))
            with pytest.raises(DBAPIError): drain(connection, run)
        assert run.storage.failed and run.cursor.phase is gen._StageSessionPhase.FAILED
        with pytest.raises(RuntimeError): service._save_incremental_stage_attempt(connection, run.storage, 0)
        transaction.rollback()
    with engine.connect() as connection: assert snapshot(connection, c) == before


def test_rollback_invalidates_storage_even_on_same_connection_in_a_new_transaction(context, monkeypatch):
    c = context
    configure(monkeypatch, count=1)
    with engine.connect() as connection:
        transaction = connection.begin()
        run = initialize(connection, c)
        transaction.rollback()
        with connection.begin():
            with pytest.raises(RuntimeError, match="original active transaction"):
                timeline._advance_analysis_timeline_once(connection, run.storage.records, run.tl)
        assert run.storage.failed and run.tl.phase is timeline._AnalysisTimelinePhase.FAILED


def test_empty_open_input_waits_until_stage_and_input_are_explicitly_closed(context, monkeypatch):
    c = context
    configure(monkeypatch, count=1)
    c.end = START + timedelta(seconds=1)
    with engine.begin() as connection:
        connection.execute(text("UPDATE ops.sessions SET ended_at=:at WHERE session_id=:sid"),
                           dict(at=c.end, sid=c.session_id))
        run = initialize(connection, c)
        assert gen._prepare_stage_attempt_step(run.ctx, run.cursor) is None
        assert run.cursor.phase is gen._StageSessionPhase.STOPPED
        assert run.tl.phase is timeline._AnalysisTimelinePhase.WAITING
        assert timeline._advance_analysis_timeline_once(connection, run.storage.records, run.tl) is None
        with pytest.raises(RuntimeError, match="input is still open"):
            timeline._finalize_analysis_timeline(connection, run.storage.records, run.tl)
        result = finish_session(connection, run)
        assert result.stage_records.stage_attempt_ids == []
        assert run.tl.phase is timeline._AnalysisTimelinePhase.FINALIZED


@pytest.mark.parametrize("fault", ["late-mission", "future-boundary", "missing-id", "second-timeline"])
def test_open_input_rejects_late_future_unmapped_or_duplicate_streams(context, monkeypatch, fault):
    c = context
    configure(monkeypatch, count=1)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            run = initialize(connection, c)
            gen._prepare_stage_attempt_step(run.ctx, run.cursor)
            gen._start_stage_attempt_step(run.ctx, run.cursor)
            if fault != "missing-id": service._save_incremental_stage_attempt(connection, run.storage, 0)
            before = list(ledger(connection, c.user_id))
            if fault == "second-timeline":
                with pytest.raises(RuntimeError, match="already has a timeline"):
                    timeline._create_incremental_analysis_timeline_cursor(connection, run.storage)
            elif fault == "late-mission":
                publish(connection, run, START + timedelta(seconds=10))
                with pytest.raises(ValueError, match="reorder|behind"):
                    publish(connection, run, START + timedelta(seconds=20), missions=(mission(c, 5),))
            elif fault == "future-boundary":
                with pytest.raises(ValueError, match="unfinished Stage boundary"):
                    publish(connection, run, run.cursor.pending_attempt.attempt_record["ended_at"])
            else:
                with pytest.raises(ValueError, match="actual saved IDs"):
                    publish(connection, run, START)
            assert list(ledger(connection, c.user_id)) == before
        finally: transaction.rollback()
