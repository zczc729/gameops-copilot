"""Finalization preserves payment boundaries, aliases, RNG and failure state."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(minutes=10)
CRASH = START + timedelta(minutes=2)
PHASE = generator._StageSessionPhase


@pytest.fixture
def stopped():
    inner = random.Random(42)
    rng = Mock(wraps=inner, spec=random.Random)
    context = generator._StageSessionExecutionContext(
        session_id=7, player_type="normal", session_started_at=START,
        session_ended_at=END,
        stage_configs_by_id={sid: StageConfig(sid, sid, 900, 5, 100, 20, 10, 2, 40)
                             for sid in (1, 2, 3)},
        required_exp_by_level={1: 0, 2: 100, 3: 160},
        party_character_ids=[101, 102, 103], has_adena_bonus=False,
        interrupted_attempt_number=None, platform=None, game_version_id=None,
        incident_rule=None, difficulty_incident_rule=None,
        ordered_payment_grants=[], final_stage_id=3, rng=rng,
    )
    source = PlayerSimulationState(2, [1], {1: 2, 2: 4}, 120, 900, 10000, 1000, 90, 1)
    powers, levels = {101: 300, 102: 300, 103: 300}, {101: 0, 102: 1, 103: 5}
    cursor = generator._create_stage_session_cursor("normal", START, source, powers, levels, rng)
    cursor.phase = PHASE.STOPPED
    run = SimpleNamespace(context=context, cursor=cursor, inner=inner, rng=rng,
                          source=source, powers=powers, levels=levels)
    owned_before, global_before = inner.getstate(), random.getstate()
    calls_before = list(rng.mock_calls)
    yield run
    assert inner.getstate() == owned_before
    assert rng.mock_calls == calls_before
    assert random.getstate() == global_before


def record(ended_at, result="loss"):
    return dict(session_id=7, stage_id=2, attempted_at=START, ended_at=ended_at,
                result=result, stamina_spent=0, attempt_number=5, is_first_attempt=False,
                user_power_snapshot=900, recommended_power_snapshot=900)


def finalize(run):
    return generator._finalize_stage_session(run.context, run.cursor)


def test_remaining_grants_use_existing_cursor_and_preserve_result_records_and_progress(stopped):
    run = stopped
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(START + timedelta(minutes=1), 100, 10),
        StagePaymentGrant(END - timedelta(microseconds=1), 200, 20),
        StagePaymentGrant(END, 300, 30),
    ])
    cursor, result = run.cursor, run.cursor.result
    result.stage_attempt_records.append(record(CRASH))
    result.party_power_snapshots.append(run.powers.copy())
    result.updated_player_state.attempt_counts_by_stage_id[2] = 5
    result.updated_player_state.current_gold += 100
    result.updated_player_state.current_growth_material += 10
    cursor.payment_grant_cursor = 1
    cursor.earliest_attempted_at = CRASH
    cursor.consecutive_loss_count = 1
    before = deepcopy(cursor)
    aliases = {name: value for name, value in vars(result).items() if isinstance(value, (list, dict))}
    state_alias = result.updated_player_state

    returned = finalize(run)

    assert returned is result is cursor.result
    assert result.updated_player_state is state_alias
    assert cursor.phase is PHASE.FINALIZED and cursor.payment_grant_cursor == 3
    expected = before.result.updated_player_state
    expected.current_gold += 500
    expected.current_growth_material += 50
    assert state_alias == expected
    for name, original in aliases.items():
        assert getattr(result, name) is original
        assert getattr(result, name) == getattr(before.result, name)
    assert cursor.earliest_attempted_at == before.earliest_attempted_at
    assert cursor.consecutive_loss_count == before.consecutive_loss_count
    assert cursor.next_stage_id_override == before.next_stage_id_override
    assert cursor.target_attempt_count == before.target_attempt_count
    assert (run.source.current_gold, run.source.current_growth_material) == (10000, 1000)


@pytest.mark.parametrize("offset", [-1, 0])
def test_normal_session_includes_grants_before_and_exactly_at_end(stopped, offset):
    run = stopped
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(END + timedelta(microseconds=offset), 100, 10),
    ])

    result = finalize(run)

    assert result.updated_player_state.current_gold == 10100
    assert result.updated_player_state.current_growth_material == 1010
    assert run.cursor.payment_grant_cursor == 1 and run.cursor.phase is PHASE.FINALIZED


@pytest.mark.parametrize("offset,applied", [(-1, 1), (0, 0), (1, 0)])
def test_actual_crash_excludes_equal_time_and_later_grants(stopped, offset, applied):
    run = stopped
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(CRASH + timedelta(microseconds=offset), 100, 10),
    ])
    run.cursor.result.stage_attempt_records.append(record(CRASH, "interrupted"))
    run.cursor.result.crash_attempt_index = 0
    run.cursor.earliest_attempted_at = CRASH

    result = finalize(run)

    assert result is run.cursor.result and result.crash_attempt_index == 0
    assert (result.updated_player_state.current_gold,
            result.updated_player_state.current_growth_material) == (10000 + 100 * applied, 1000 + 10 * applied)
    assert run.cursor.payment_grant_cursor == applied and run.cursor.phase is PHASE.FINALIZED


@pytest.mark.parametrize("ending", ["interrupted", "loss", "no_attempt"])
def test_manual_interruption_and_early_stage_stop_keep_original_session_end(stopped, ending):
    run = stopped
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(CRASH + timedelta(seconds=1), 100, 10),
        StagePaymentGrant(END, 200, 20),
    ])
    if ending != "no_attempt":
        run.cursor.result.stage_attempt_records.append(record(CRASH, ending))
        run.cursor.earliest_attempted_at = CRASH
    before_records = deepcopy(run.cursor.result.stage_attempt_records)

    result = finalize(run)

    assert result.crash_attempt_index is None
    assert result.stage_attempt_records == before_records
    assert (result.updated_player_state.current_gold, result.updated_player_state.current_growth_material) == (10300, 1030)
    assert run.cursor.payment_grant_cursor == 2 and run.cursor.phase is PHASE.FINALIZED


@pytest.mark.parametrize("already_applied", [False, True])
def test_no_pending_grants_preserves_result_and_cursor_position(stopped, monkeypatch, already_applied):
    run = stopped
    if already_applied:
        run.context = replace(run.context, ordered_payment_grants=[StagePaymentGrant(START, 100, 10)])
        run.cursor.payment_grant_cursor = 1
        run.cursor.result.updated_player_state.current_gold += 100
        run.cursor.result.updated_player_state.current_growth_material += 10
    before = deepcopy(run.cursor)
    apply_grants = Mock(wraps=generator._apply_stage_payment_grants_until)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)

    result = finalize(run)

    assert result is run.cursor.result and result == before.result
    assert run.cursor.payment_grant_cursor == before.payment_grant_cursor
    assert run.cursor.phase is PHASE.FINALIZED and apply_grants.call_count == 1


@pytest.mark.parametrize("crashed", [False, True])
def test_duplicate_finalization_returns_same_result_without_reapplying_grants(stopped, monkeypatch, crashed):
    run = stopped
    cutoff = CRASH if crashed else END
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(cutoff - timedelta(microseconds=1), 100, 10),
        StagePaymentGrant(cutoff, 200, 20),
    ])
    if crashed:
        run.cursor.result.stage_attempt_records.append(record(CRASH, "interrupted"))
        run.cursor.result.crash_attempt_index = 0
    apply_grants = Mock(wraps=generator._apply_stage_payment_grants_until)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)
    first = finalize(run)
    before = deepcopy(run.cursor)

    second = finalize(run)

    assert second is first is run.cursor.result
    assert run.cursor == before and apply_grants.call_count == 1
    assert run.cursor.payment_grant_cursor == (1 if crashed else 2)


def test_finalized_phase_returns_existing_result_without_context_or_payment_access(stopped, monkeypatch):
    run = stopped
    run.cursor.phase = PHASE.FINALIZED
    before = deepcopy(run.cursor)
    apply_grants = Mock(side_effect=AssertionError("A finalized result must not receive payments again"))
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)

    result = generator._finalize_stage_session(Mock(spec=[]), run.cursor)

    assert result is run.cursor.result and run.cursor == before
    apply_grants.assert_not_called()


@pytest.mark.parametrize("phase", [PHASE.READY, PHASE.FAILED, None, "stopped"])
def test_invalid_phase_is_rejected_before_payments_without_mutating_state(stopped, monkeypatch, phase):
    run = stopped
    run.cursor.phase = phase
    before = deepcopy(run.cursor)
    apply_grants = Mock(side_effect=AssertionError("An invalid phase must not apply payments"))
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)

    with pytest.raises(RuntimeError, match="requires a STOPPED cursor"):
        finalize(run)

    assert run.cursor == before
    apply_grants.assert_not_called()


def test_payment_error_preserves_partial_credit_and_original_cursor_then_blocks_retry(stopped, monkeypatch):
    run = stopped
    run.context = replace(run.context, ordered_payment_grants=[
        StagePaymentGrant(START, 100, 10), StagePaymentGrant(END, 200, 20),
    ])
    run.cursor.payment_grant_cursor = 1
    failure = ValueError("remaining grant unavailable")
    result = run.cursor.result
    result.updated_player_state.current_gold += 100
    result.updated_player_state.current_growth_material += 10

    def fail_grants(**values):
        assert run.cursor.phase is PHASE.STOPPED
        values["player_state"].current_gold += 7
        raise failure

    apply_grants = Mock(side_effect=fail_grants)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)
    with pytest.raises(ValueError) as caught:
        finalize(run)

    assert caught.value is failure and run.cursor.result is result
    assert run.cursor.phase is PHASE.FAILED and run.cursor.payment_grant_cursor == 1
    assert result.updated_player_state.current_gold == 10107
    assert result.updated_player_state.current_growth_material == 1010
    before = deepcopy(run.cursor)
    with pytest.raises(RuntimeError, match="requires a STOPPED cursor"):
        finalize(run)
    assert run.cursor == before and apply_grants.call_count == 1


@pytest.mark.parametrize("problem,error", [("index", IndexError), ("ended_at", KeyError)])
def test_existing_crash_metadata_errors_propagate_before_payment_and_mark_failed(stopped, monkeypatch, problem, error):
    run = stopped
    run.cursor.result.crash_attempt_index = 0
    if problem == "ended_at":
        run.cursor.result.stage_attempt_records.append({"result": "interrupted"})
    before = deepcopy(run.cursor.result)
    apply_grants = Mock(side_effect=AssertionError("Invalid Crash metadata must fail before payments"))
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)

    with pytest.raises(error):
        finalize(run)

    assert run.cursor.phase is PHASE.FAILED and run.cursor.result == before
    assert run.cursor.payment_grant_cursor == 0
    apply_grants.assert_not_called()


def test_finalization_uses_original_payment_and_state_refs_and_marks_success_after_apply(stopped, monkeypatch):
    run = stopped
    payments = [StagePaymentGrant(END, 100, 10)]
    run.context = replace(run.context, ordered_payment_grants=payments)
    original = generator._apply_stage_payment_grants_until

    def observe(**values):
        assert run.cursor.phase is PHASE.STOPPED
        assert run.cursor.payment_grant_cursor == 0
        assert values == dict(payment_grants=payments, cursor=0,
                              player_state=run.cursor.result.updated_player_state,
                              cutoff=END, include_end=True)
        assert values["payment_grants"] is payments
        assert values["player_state"] is run.cursor.result.updated_player_state
        position = original(**values)
        assert run.cursor.phase is PHASE.STOPPED and run.cursor.payment_grant_cursor == 0
        return position

    apply_grants = Mock(side_effect=observe)
    rng_access = Mock(spec=random)
    execute = Mock(side_effect=AssertionError("Stage finalization must not query PostgreSQL"))
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)
    monkeypatch.setattr(generator, "random", rng_access)
    monkeypatch.setattr(Connection, "execute", execute)

    result = finalize(run)

    assert result is run.cursor.result and run.cursor.phase is PHASE.FINALIZED
    assert run.cursor.payment_grant_cursor == 1 and apply_grants.call_count == 1
    assert rng_access.mock_calls == []
    execute.assert_not_called()


def test_public_driver_calls_finalization_after_advance_with_same_context_and_cursor(stopped, monkeypatch):
    run = stopped
    events, contexts = [], []
    original_finalize = generator._finalize_stage_session

    def create(**values):
        events.append("create")
        assert values["rng"] is run.rng
        run.cursor.phase = PHASE.READY
        return run.cursor

    def advance(context, cursor):
        events.append("advance")
        assert cursor is run.cursor and cursor.phase is PHASE.READY
        contexts.append(context)
        cursor.phase = PHASE.STOPPED

    def finish(context, cursor):
        events.append("finalize")
        assert context is contexts[0] and cursor is run.cursor
        assert cursor.phase is PHASE.STOPPED
        return original_finalize(context, cursor)

    create_mock, advance_mock, finish_mock = Mock(side_effect=create), Mock(side_effect=advance), Mock(side_effect=finish)
    monkeypatch.setattr(generator, "_create_stage_session_cursor", create_mock)
    monkeypatch.setattr(generator, "_advance_stage_session_once", advance_mock)
    monkeypatch.setattr(generator, "_finalize_stage_session", finish_mock)
    arguments = dict(vars(run.context))
    arguments.pop("final_stage_id")
    arguments["payment_grants"] = arguments.pop("ordered_payment_grants")
    arguments.update(player_state=run.source, power_contribution_by_character_id=run.powers,
                     breakthrough_level_by_character_id=run.levels)

    result = generator.generate_stage_attempts_for_session(**arguments)

    assert events == ["create", "advance", "finalize"]
    assert create_mock.call_count == advance_mock.call_count == finish_mock.call_count == 1
    assert result is run.cursor.result and run.cursor.phase is PHASE.FINALIZED
