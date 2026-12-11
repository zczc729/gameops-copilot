"""A real caller-owned pause between one combat draw and exactly one settlement."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from unittest.mock import Mock

import pytest

from src.generation_config import GROWTH_RESOURCE_COSTS
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from test_stage_post_loss_refactor import CASES, REFERENCE, fingerprint, run_case
from test_stage_session_advance import START, PHASE, controlled, execution
from test_stage_session_resume import _capture_initialized_session, _rng_evidence, _stable_references


def prepare(run):
    return generator._prepare_stage_attempt_step(run.context, run.cursor)


def resume(run):
    return generator._resume_stage_attempt_step(run.context, run.cursor)


class PausedAttempts:
    def __init__(self):
        self.steps = []
        self.cursor = None

    def __call__(self, **arguments):
        context, cursor = _capture_initialized_session(arguments)
        self.context, self.cursor = context, cursor
        aliases = _stable_references(cursor)

        def paused():
            while cursor.phase is PHASE.READY:
                step = generator._prepare_stage_attempt_step(context, cursor)
                if step is None: return
                yield step  # Actually return control to a caller outside preparation/resumption.
                generator._resume_stage_attempt_step(context, cursor)

        for step in paused():
            self.steps.append(step)
            assert cursor.phase is PHASE.PREPARED and cursor.pending_attempt is step
            assert len(cursor.result.stage_attempt_records) == len(self.steps) - 1
            assert all(current is original for current, original in zip(_stable_references(cursor), aliases))
            before, rng_before = deepcopy(cursor), _rng_evidence(context.rng)
            retained = context, cursor, context.rng, step.attempt_record, step.party_power_snapshot
            assert generator._prepare_stage_attempt_step(context, cursor) is step
            assert generator._prepare_stage_attempt_step(context, cursor) is step
            assert cursor == before and _rng_evidence(context.rng) == rng_before
            assert retained[0] is context and retained[1] is cursor and retained[2] is arguments["rng"]
            assert retained[3] is cursor.pending_attempt.attempt_record
            assert retained[4] is cursor.pending_attempt.party_power_snapshot

        assert cursor.phase is PHASE.STOPPED and cursor.pending_attempt is None
        for index, step in enumerate(self.steps):
            assert cursor.result.stage_attempt_records[index] is step.attempt_record
            assert cursor.result.party_power_snapshots[index] is step.party_power_snapshot
        before, rng_before = deepcopy(cursor), _rng_evidence(context.rng)
        assert generator._resume_stage_attempt_step(context, cursor) is None
        assert cursor == before and _rng_evidence(context.rng) == rng_before
        result = generator._finalize_stage_session(context, cursor)
        assert cursor.phase is PHASE.FINALIZED and cursor.pending_attempt is None
        after, rng_after = deepcopy(cursor), _rng_evidence(context.rng)
        assert generator._resume_stage_attempt_step(context, cursor) is None
        assert generator._finalize_stage_session(context, cursor) is result
        assert cursor == after and _rng_evidence(context.rng) == rng_after
        return result


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_each_prepared_attempt_can_pause_and_resume_with_original_result_rng_and_fixture(case):
    driver = PausedAttempts()
    continuous = run_case(case)
    split = run_case(case, generate=driver)
    assert split == continuous
    reference = json.loads(REFERENCE.read_text())
    assert {name: fingerprint(value) for name, value in split.items()} == reference["cases"][case[0]]
    assert driver.cursor.pending_attempt is None
    if split["exception"] is not None:
        assert driver.cursor.phase is PHASE.FAILED


def test_pending_attempt_is_single_and_resume_uses_the_same_objects_without_another_battle_draw(controlled, monkeypatch):
    run = controlled
    before = deepcopy(run.cursor.result)
    step = prepare(run)
    assert run.cursor.phase is PHASE.PREPARED and run.cursor.pending_attempt is step
    assert run.cursor.result == before
    drawn, rng_before = run.battle.call_count, run.inner.getstate()
    assert prepare(run) is step and prepare(run) is step
    assert run.battle.call_count == drawn == 1 and run.inner.getstate() == rng_before
    forbidden = Mock(side_effect=AssertionError("resumption must not redraw the battle"))
    monkeypatch.setattr(generator, "generate_stage_attempt_record", forbidden)
    assert resume(run) is None
    assert run.cursor.phase is PHASE.READY and run.cursor.pending_attempt is None
    assert run.cursor.result.stage_attempt_records[0] is step.attempt_record
    assert run.cursor.result.party_power_snapshots[0] is step.party_power_snapshot
    after, rng_after = deepcopy(run.cursor), run.inner.getstate()
    assert resume(run) is None
    assert run.cursor == after and run.inner.getstate() == rng_after
    forbidden.assert_not_called()


def test_advance_resumes_an_already_prepared_attempt_and_then_allows_the_next_one(controlled, monkeypatch):
    run = controlled
    run.cursor.target_attempt_count = 2
    first = prepare(run)
    prepare_spy = Mock(wraps=generator._prepare_stage_attempt_step)
    monkeypatch.setattr(generator, "_prepare_stage_attempt_step", prepare_spy)
    generator._advance_stage_session_once(run.context, run.cursor)
    prepare_spy.assert_not_called()
    assert run.cursor.result.stage_attempt_records == [first.attempt_record]
    assert run.cursor.phase is PHASE.READY and run.battle.call_count == 1
    second = prepare(run)
    assert second is not first and second.attempt_record is not first.attempt_record
    resume(run)
    assert run.cursor.phase is PHASE.STOPPED and run.cursor.pending_attempt is None
    assert run.cursor.result.stage_attempt_records == [first.attempt_record, second.attempt_record]
    assert run.battle.call_count == 2


@pytest.mark.parametrize("stage", ["preparing", "resuming"])
@pytest.mark.parametrize("entry", ["prepare", "resume", "advance"])
def test_reentrant_calls_are_rejected_without_touching_the_active_step(controlled, monkeypatch, stage, entry):
    run = controlled
    entrypoint = {"prepare": prepare, "resume": resume,
        "advance": lambda r: generator._advance_stage_session_once(r.context, r.cursor)}[entry]
    reached = []
    def reenter():
        before, rng_before = deepcopy(run.cursor), run.inner.getstate()
        reached.append(run.cursor.phase)
        with pytest.raises(RuntimeError, match="already in progress"):
            entrypoint(run)
        assert run.cursor == before and run.inner.getstate() == rng_before
    if stage == "preparing":
        draw = generator.generate_stage_attempt_record
        def wrapped(**kwargs):
            reenter()
            return draw(**kwargs)
        monkeypatch.setattr(generator, "generate_stage_attempt_record", wrapped)
    else:
        grants = generator._apply_stage_payment_grants_until
        def wrapped(**kwargs):
            reenter()
            return grants(**kwargs)
        monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", wrapped)
    step = prepare(run)
    resume(run)
    assert reached == [PHASE.PREPARING if stage == "preparing" else PHASE.RESUMING]
    assert run.cursor.phase is PHASE.READY and run.cursor.pending_attempt is None
    assert run.cursor.result.stage_attempt_records == [step.attempt_record]


@pytest.mark.parametrize("stage", ["preparing", "resuming"])
def test_uncaught_reentry_failure_leaves_failed_state_without_repeating_effects(controlled, monkeypatch, stage):
    run = controlled
    if stage == "preparing":
        monkeypatch.setattr(generator, "generate_stage_attempt_record", lambda **kw: prepare(run))
        action = prepare
    else:
        prepare(run)
        monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", lambda **kw: resume(run))
        action = resume
    with pytest.raises(RuntimeError, match="already in progress"):
        action(run)
    assert run.cursor.phase is PHASE.FAILED and run.cursor.pending_attempt is None
    assert len(run.cursor.result.stage_attempt_records) == int(stage == "resuming")
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    for entry in (prepare, resume):
        with pytest.raises(RuntimeError, match="failed stage session"): entry(run)
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor == before and run.inner.getstate() == rng_before


@pytest.mark.parametrize("use_advance", [False, True])
def test_preparation_failure_preserves_consumed_rng_override_and_cannot_retry(controlled, monkeypatch, use_advance):
    run = controlled
    failure = ValueError("combat preparation failed")
    def draw(**kw):
        kw["rng"].random()
        raise failure
    mocked = Mock(side_effect=draw)
    monkeypatch.setattr(generator, "generate_stage_attempt_record", mocked)
    before, rng_before = deepcopy(run.cursor.result), run.inner.getstate()
    with pytest.raises(ValueError) as caught:
        if use_advance: generator._advance_stage_session_once(run.context, run.cursor)
        else: prepare(run)
    assert caught.value is failure and run.cursor.result == before
    assert run.cursor.next_stage_id_override is None and run.cursor.phase is PHASE.FAILED
    assert run.cursor.pending_attempt is None and run.inner.getstate() != rng_before
    failed_rng = run.inner.getstate()
    with pytest.raises(RuntimeError, match="failed stage session"): resume(run)
    with pytest.raises(RuntimeError, match="failed stage session"): prepare(run)
    assert mocked.call_count == 1 and run.inner.getstate() == failed_rng


@pytest.mark.parametrize("boundary", ["stamina", "grant", "growth"])
def test_resume_failure_retains_partial_state_clears_pending_and_refuses_retry(controlled, monkeypatch, boundary):
    run = controlled
    if boundary == "growth": run.outcome, run.action = "loss", "growth_retry"
    step = prepare(run)
    failure = ValueError("settlement failed")
    if boundary == "stamina":
        class BadStamina:
            def __int__(self): raise failure
        step.attempt_record["stamina_spent"] = BadStamina()
    elif boundary == "grant":
        def grant(**kw):
            kw["player_state"].current_gold += 7
            raise failure
        monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", grant)
    else:
        monkeypatch.setattr(generator, "select_growth_type", Mock(return_value="character_level"))
        def growth(growth_type, rng):
            rng.random()
            raise failure
        monkeypatch.setattr(generator, "determine_growth_power_gain", growth)
    with pytest.raises(ValueError) as caught: resume(run)
    assert caught.value is failure and run.cursor.phase is PHASE.FAILED
    assert run.cursor.pending_attempt is None
    result = run.cursor.result
    assert result.party_power_snapshots[0] is step.party_power_snapshot
    assert len(result.stage_attempt_records) == int(boundary != "stamina")
    expected_gold = 10000 - GROWTH_RESOURCE_COSTS["character_level"]["gold"] if boundary == "growth" else 10000 + 7 * int(boundary == "grant")
    assert result.updated_player_state.current_gold == expected_gold
    assert result.growth_retry_records == []
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    with pytest.raises(RuntimeError, match="failed stage session"): resume(run)
    assert run.cursor == before and run.inner.getstate() == rng_before


@pytest.mark.parametrize("reason", ["time", "stamina", "target"])
def test_unavailable_attempt_stops_once_without_pending_or_later_rng(execution, reason):
    run = execution
    if reason == "time": run.context = replace(run.context, session_ended_at=START + timedelta(seconds=1))
    elif reason == "stamina":
        run.cursor.result.updated_player_state.cleared_stage_ids.append(2)
        run.cursor.result.updated_player_state.current_stamina = 0
    else: run.cursor.target_attempt_count = 0
    before = deepcopy(run.cursor.result)
    assert prepare(run) is None and run.cursor.phase is PHASE.STOPPED
    assert run.cursor.pending_attempt is None and run.cursor.result == before
    stopped, rng_before = deepcopy(run.cursor), run.inner.getstate()
    assert prepare(run) is None and resume(run) is None
    generator._advance_stage_session_once(run.context, run.cursor)
    assert run.cursor == stopped and run.inner.getstate() == rng_before


@pytest.mark.parametrize("manual", [False, True])
def test_prepared_crash_or_manual_interruption_settles_once_with_original_payment_boundary(controlled, monkeypatch, manual):
    run = controlled
    end = START + timedelta(minutes=1)
    run.context = replace(run.context, incident_rule={}, platform="ios", game_version_id=1,
        interrupted_attempt_number=1 if manual else None,
        ordered_payment_grants=[StagePaymentGrant(end, 100, 10)])
    monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=1.0))
    step = prepare(run)
    assert step.crash_occurred is (not manual) and step.attempt_record["result"] == "interrupted"
    assert run.cursor.result.crash_attempt_index is None and run.cursor.result.stage_attempt_records == []
    resume(run)
    assert run.cursor.phase is PHASE.STOPPED and run.cursor.pending_attempt is None
    assert run.cursor.result.crash_attempt_index == (None if manual else 0)
    assert run.cursor.payment_grant_cursor == int(manual)
    assert run.cursor.result.updated_player_state.current_gold == 10000 + 100 * int(manual)
    assert run.battle.call_count == int(manual)
    stopped, rng_before = deepcopy(run.cursor), run.inner.getstate()
    resume(run)
    assert run.cursor == stopped and run.inner.getstate() == rng_before


@pytest.mark.parametrize("mode,grows", [("retained", True), ("revoked", False), ("grant-after-revocation", True)])
def test_growth_availability_uses_resume_balances_after_original_payment_application(controlled, monkeypatch, mode, grows):
    run = controlled
    run.outcome = "loss"
    costs = GROWTH_RESOURCE_COSTS["character_level"]
    if mode == "grant-after-revocation":
        run.context = replace(run.context, ordered_payment_grants=[
            StagePaymentGrant(START + timedelta(minutes=1), costs["gold"], costs["growth_material"])])
    def choose(action_probabilities, rng):
        rng.random()
        return "growth_retry" if action_probabilities["growth_retry"] else "immediate_retry"
    decision = Mock(side_effect=choose)
    monkeypatch.setattr(generator, "determine_post_loss_action", decision)
    monkeypatch.setattr(generator, "select_growth_type", Mock(return_value="character_level"))
    growth = Mock(wraps=generator._execute_stage_growth_retry)
    monkeypatch.setattr(generator, "_execute_stage_growth_retry", growth)
    step = prepare(run)
    frozen_record, frozen_party = deepcopy(step.attempt_record), deepcopy(step.party_power_snapshot)
    if mode != "retained":
        run.cursor.result.updated_player_state.current_gold = 0
        run.cursor.result.updated_player_state.current_growth_material = 0
    assert prepare(run) is step
    resume(run)
    assert step.attempt_record == frozen_record and step.party_power_snapshot == frozen_party
    assert run.battle.call_count == 1 and growth.call_count == int(grows)
    assert (decision.call_args.kwargs["action_probabilities"]["growth_retry"] > 0) is grows
    assert len(run.cursor.result.growth_retry_records) == int(grows)
    assert run.cursor.payment_grant_cursor == int(mode == "grant-after-revocation")


@pytest.mark.parametrize("phase", [PHASE.PREPARED, PHASE.STOPPED, PHASE.FINALIZED])
def test_finalization_cannot_discard_a_prepared_attempt(controlled, phase):
    run = controlled
    step = prepare(run)
    run.cursor.phase = phase
    before, rng_before = deepcopy(run.cursor), run.inner.getstate()
    with pytest.raises(RuntimeError, match="cannot discard a pending attempt"):
        generator._finalize_stage_session(run.context, run.cursor)
    assert run.cursor == before and run.cursor.pending_attempt is step and run.inner.getstate() == rng_before


@pytest.mark.parametrize("case", ["missing-step", "idle-with-step", "stopped-with-step"])
def test_inconsistent_pending_state_is_failed_instead_of_redrawn_or_settled(controlled, case):
    run = controlled
    prepare(run)
    if case == "missing-step": run.cursor.pending_attempt = None
    else: run.cursor.phase = PHASE.READY if case == "idle-with-step" else PHASE.STOPPED
    before, rng_before = deepcopy(run.cursor.result), run.inner.getstate()
    with pytest.raises(RuntimeError): resume(run)
    assert run.cursor.phase is PHASE.FAILED and run.cursor.result == before
    assert run.cursor.pending_attempt is None
    assert run.inner.getstate() == rng_before
