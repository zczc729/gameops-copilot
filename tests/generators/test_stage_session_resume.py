"""Battle-boundary pauses preserve the original whole-session result and RNG.

Initialization is deliberately NOT reproduced here. The real public function
validates inputs, sorts grants and creates its Context/Cursor. A test-only
sentinel at its first advance call hands those exact objects to the split
driver, before any battle or advance error handler has run. No production
checkpoint API, state restoration or RNG reseeding is involved.
"""
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import timedelta
import json
from typing import Optional

import pytest

from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from test_stage_post_loss_refactor import CASES, REFERENCE, START, fingerprint, run_case


PHASE = generator._StageSessionPhase
CASE_BY_NAME = {case[0]: case for case in CASES}
RECORD_LISTS = (
    "stage_attempt_records", "party_power_snapshots",
    "stage_reward_records", "growth_retry_records",
)


class _BeforeFirstAdvance(Exception):
    """Test interception only; never raised from the real advance function."""


def _rng_evidence(rng):
    # Reading the wrapped Random directly does not add a getstate trace entry.
    return rng.inner.getstate(), deepcopy(rng.calls)


def _capture_initialized_session(arguments):
    captured = []

    def intercept(*, context, cursor):
        captured.append((context, cursor))
        raise _BeforeFirstAdvance

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(generator, "_advance_stage_session_once", intercept)
        try:
            generator.generate_stage_attempts_for_session(**arguments)
        except _BeforeFirstAdvance:
            pass
        else:
            pytest.fail("the public driver did not reach its first advance call")

    assert len(captured) == 1
    context, cursor = captured[0]
    assert cursor.phase is PHASE.READY
    assert context.rng is arguments["rng"]
    return context, cursor


def _stable_references(cursor):
    result = cursor.result
    player = result.updated_player_state
    return (
        result, player, player.cleared_stage_ids, player.attempt_counts_by_stage_id,
        result.updated_breakthrough_level_by_character_id,
        *(getattr(result, name) for name in RECORD_LISTS),
    )


@dataclass
class _Boundary:
    # Copies are assertion evidence only, never substituted into execution.
    cursor_value: generator._StageSessionCursor
    power_mapping: dict[int, int]
    rng_evidence: tuple


class _SplitRun:
    def __init__(self, arguments):
        self.context, self.cursor = _capture_initialized_session(arguments)
        self.original_rng = arguments["rng"]
        self.aliases = _stable_references(self.cursor)
        self.record_aliases = {name: [] for name in RECORD_LISTS}
        self.initial = self.snapshot()
        self.steps = []
        self.pauses = []
        self.failure = None
        self.before_finalize = None

        # These are the objects produced by public validation/initialization,
        # including its one sorted copy and its mutable-state copies.
        for name in ("stage_configs_by_id", "required_exp_by_level", "party_character_ids"):
            assert getattr(self.context, name) is arguments[name]
        grants = arguments.get("payment_grants") or ()
        assert self.context.ordered_payment_grants is not grants
        expected_grants = sorted(grants, key=lambda grant: grant.paid_at)
        assert len(expected_grants) == len(self.context.ordered_payment_grants)
        assert all(actual is expected for actual, expected in
                   zip(self.context.ordered_payment_grants, expected_grants))
        assert self.cursor.result.updated_player_state is not arguments["player_state"]
        assert self.initial.power_mapping is not arguments["power_contribution_by_character_id"]

    def snapshot(self):
        return _Boundary(
            deepcopy(self.cursor),
            self.cursor.result.updated_power_contribution_by_character_id,
            _rng_evidence(self.context.rng),
        )

    def assert_references(self):
        assert self.context.rng is self.original_rng
        assert all(actual is original for actual, original in
                   zip(_stable_references(self.cursor), self.aliases))
        for name, existing in self.record_aliases.items():
            records = getattr(self.cursor.result, name)
            assert all(records[index] is record for index, record in enumerate(existing))
            self.record_aliases[name] = list(records)

    def pause(self):
        assert self.cursor.phase is PHASE.READY
        before = self.snapshot()
        records = tuple(record for name in RECORD_LISTS
                        for record in getattr(self.cursor.result, name))
        # Retain these exact objects between chunks, with no clone/restore.
        retained = self.context, self.cursor, self.context.rng
        self.pauses.append(before)
        assert retained[0] is self.context and retained[1] is self.cursor
        assert retained[2] is self.original_rng
        self.assert_references()
        assert self.cursor == before.cursor_value
        assert self.cursor.result.updated_power_contribution_by_character_id is before.power_mapping
        assert all(actual is original for actual, original in zip(
            (record for name in RECORD_LISTS for record in getattr(self.cursor.result, name)), records))
        assert _rng_evidence(self.context.rng) == before.rng_evidence
        return retained

    def advance(self, count: Optional[int] = None):
        calls = 0
        while self.cursor.phase is PHASE.READY and (count is None or calls < count):
            attempt_count = len(self.cursor.result.stage_attempt_records)
            try:
                generator._advance_stage_session_once(self.context, self.cursor)
            except Exception:
                self.failure = self.snapshot()
                assert self.cursor.phase is PHASE.FAILED
                raise
            calls += 1
            assert len(self.cursor.result.stage_attempt_records) - attempt_count in (0, 1)
            self.assert_references()
            self.steps.append(self.snapshot())
        return calls

    def assert_advance_is_inactive(self):
        assert self.cursor.phase is not PHASE.READY
        before = self.snapshot()
        generator._advance_stage_session_once(self.context, self.cursor)
        assert self.cursor == before.cursor_value
        assert _rng_evidence(self.context.rng) == before.rng_evidence
        assert self.cursor.result.updated_power_contribution_by_character_id is before.power_mapping
        self.assert_references()

    def finalize(self):
        assert self.cursor.phase is PHASE.STOPPED
        self.before_finalize = self.snapshot()
        self.assert_advance_is_inactive()
        result = generator._finalize_stage_session(self.context, self.cursor)
        assert result is self.cursor.result is self.aliases[0]
        assert self.cursor.phase is PHASE.FINALIZED
        assert _rng_evidence(self.context.rng) == self.before_finalize.rng_evidence
        self.assert_references()
        after = self.snapshot()
        assert generator._finalize_stage_session(self.context, self.cursor) is result
        assert self.cursor == after.cursor_value
        assert _rng_evidence(self.context.rng) == after.rng_evidence
        self.assert_advance_is_inactive()
        return result


class _SplitGenerator:
    def __init__(self, pause_after):
        self.pause_after = pause_after
        self.run = None
        self.initial_rng_evidence = None

    def __call__(self, **arguments):
        self.initial_rng_evidence = _rng_evidence(arguments["rng"])
        self.run = run = _SplitRun(arguments)
        if self.pause_after is None:
            while run.cursor.phase is PHASE.READY:
                run.advance(1)
                if run.cursor.phase is PHASE.READY:
                    run.pause()
        else:
            run.advance(self.pause_after)
            if run.cursor.phase is PHASE.READY:
                run.pause()
            run.advance()
        return run.finalize()


def _compare(case_name, pause_after=None, configure=None):
    split = _SplitGenerator(pause_after)
    continuous_rng = []
    initial_rng = []

    def continuous(**arguments):
        if configure is not None:
            configure(arguments)
        continuous_rng.append(arguments["rng"])
        initial_rng.append(_rng_evidence(arguments["rng"]))
        return generator.generate_stage_attempts_for_session(**arguments)

    def divided(**arguments):
        if configure is not None:
            configure(arguments)
        return split(**arguments)

    continuous_output = run_case(CASE_BY_NAME[case_name], generate=continuous)
    divided_output = run_case(CASE_BY_NAME[case_name], generate=divided)
    assert divided_output == continuous_output
    assert split.initial_rng_evidence == initial_rng[0]
    if split.run is not None:
        assert split.run.context.rng is not continuous_rng[0]
        assert split.run.context.rng.inner is not continuous_rng[0].inner
    return split, divided_output


@pytest.fixture(scope="module")
def original_reference():
    return json.loads(REFERENCE.read_text())


@pytest.mark.parametrize("pause_after", [0, 1, 3, None],
                         ids=["before-first", "after-one", "after-three", "every-battle"])
@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_split_execution_matches_continuous_and_original_38_cases(case, pause_after, original_reference):
    split, output = _compare(case[0], pause_after)

    assert {name: fingerprint(value) for name, value in output.items()} == original_reference["cases"][case[0]]
    if output["exception"] is None:
        assert split.run.cursor.phase is PHASE.FINALIZED
        assert output["result"] is split.run.cursor.result
    else:
        assert split.run.cursor.phase is PHASE.FAILED


@pytest.mark.parametrize("pause_after,expected", [(0, [0]), (1, [1]), (3, [3]), (None, [1, 2, 3])])
def test_requested_ready_boundaries_are_actually_reached(pause_after, expected):
    split, output = _compare("win", pause_after)
    run = split.run

    assert output["exception"] is None and len(output["result"].stage_attempt_records) == 4
    assert [len(boundary.cursor_value.result.stage_attempt_records) for boundary in run.pauses] == expected
    assert all(boundary.cursor_value.phase is PHASE.READY for boundary in run.pauses)
    assert run.steps[-1].cursor_value.phase is PHASE.STOPPED


@pytest.mark.parametrize("case_name,pause_after", [
    ("win", 1), ("growth", 1), ("losses", 2), ("previous_repeat", 1), ("mixed", 3),
])
def test_resume_preserves_win_growth_consecutive_loss_and_override_state(case_name, pause_after):
    split, output = _compare(case_name, pause_after)
    run = split.run
    paused = run.pauses[0].cursor_value
    result = paused.result

    assert output["exception"] is None and paused.phase is PHASE.READY
    assert len(result.stage_attempt_records) == pause_after
    if case_name == "win":
        assert len(result.stage_reward_records) == 1 and paused.consecutive_loss_count == 0
        assert result.updated_player_state.account_exp_total == 120
        assert result.updated_player_state.account_level == 2
        assert paused.next_stage_id_override is None
    elif case_name == "growth":
        assert len(result.growth_retry_records) == paused.consecutive_loss_count == 1
        assert paused.next_stage_id_override == result.stage_attempt_records[-1]["stage_id"]
        assert run.pauses[0].power_mapping is not run.initial.power_mapping
        assert result.updated_player_state.user_power > run.initial.cursor_value.result.updated_player_state.user_power
    elif case_name == "previous_repeat":
        assert paused.next_stage_id_override in result.updated_player_state.cleared_stage_ids
        assert paused.next_stage_id_override != result.stage_attempt_records[-1]["stage_id"]
    else:
        assert paused.consecutive_loss_count == 2
        assert paused.next_stage_id_override == result.stage_attempt_records[-1]["stage_id"]
    next_attempt = output["result"].stage_attempt_records[pause_after]
    if paused.next_stage_id_override is not None:
        assert next_attempt["stage_id"] == paused.next_stage_id_override


def test_partial_payment_cursor_and_stable_same_time_sort_survive_pause():
    split, output = _compare("payments_unsorted", 1)
    run = split.run
    paused = run.pauses[0].cursor_value

    assert paused.payment_grant_cursor == 2 < len(run.context.ordered_payment_grants) == 3
    assert [(grant.gold, grant.growth_material) for grant in run.context.ordered_payment_grants] == [
        (400, 20), (600, 10), (1000, 30),
    ]
    assert len(paused.result.growth_retry_records) == 1
    assert run.cursor.payment_grant_cursor == 3 and output["exception"] is None
    cursors = [step.cursor_value.payment_grant_cursor for step in run.steps]
    assert cursors == [2, 2, 3, 3]


@pytest.mark.parametrize("case_name,crash_index", [
    ("crash_first", 0), ("crash_after_growth", 2), ("payment_crash_exact", 0),
])
def test_actual_crash_stops_permanently_and_preserves_payment_exclusion(case_name, crash_index):
    split, output = _compare(case_name)
    run, result = split.run, output["result"]

    assert result.crash_attempt_index == crash_index
    assert len(result.stage_attempt_records) == crash_index + 1
    assert result.stage_attempt_records[-1]["result"] == "interrupted"
    assert run.steps[-1].cursor_value.phase is PHASE.STOPPED
    assert len(run.pauses) == crash_index
    assert all(boundary.cursor_value.result.crash_attempt_index is None for boundary in run.pauses)
    if case_name == "payment_crash_exact":
        assert run.cursor.payment_grant_cursor == 0
        assert result.updated_player_state.current_gold == result.updated_player_state.current_growth_material == 0


@pytest.mark.parametrize("case_name", ["no_time", "no_stamina", "session_end", "manual_interrupted"])
def test_existing_termination_is_not_treated_as_a_ready_pause(case_name):
    split, output = _compare(case_name)
    run = split.run

    assert output["exception"] is None and run.steps[-1].cursor_value.phase is PHASE.STOPPED
    if case_name in ("no_time", "no_stamina"):
        assert run.pauses == [] and output["result"].stage_attempt_records == []
    elif case_name == "session_end":
        assert run.pauses == [] and len(output["result"].stage_attempt_records) == 1
    else:
        assert len(run.pauses) == 1 and len(output["result"].stage_attempt_records) == 2
        assert output["result"].crash_attempt_index is None


@pytest.mark.parametrize("variant", ["no-time", "no-stamina"])
def test_real_generation_failure_consumes_rng_only_once_without_retry(variant):
    def configure(arguments):
        if variant == "no-time":
            arguments["session_ended_at"] = START + timedelta(seconds=1)
        else:
            # Every selectable Stage is already cleared, so zero stamina makes
            # the real can_start_stage_attempt reject it before duration RNG.
            arguments["player_state"] = replace(
                arguments["player_state"], current_stamina=0, cleared_stage_ids=list(range(1, 7)))

    split, output = _compare("natural-hardcore-42", configure=configure)
    run = split.run
    assert output["exception"] is None and output["result"].stage_attempt_records == []
    assert len(run.steps) == 1 and run.steps[0].cursor_value.phase is PHASE.STOPPED
    battle_calls = output["rng_calls"][len(run.initial.rng_evidence[1]):]
    if variant == "no-time":
        assert any(name == "randint" for name, _, _ in battle_calls)
        assert output["rng_state"] != run.initial.rng_evidence[0]
    else:
        assert not any(name == "randint" for name, _, _ in battle_calls)
    assert run.pauses == []


def test_final_payment_is_applied_once_after_all_battles_and_finalize_is_idempotent():
    split, output = _compare("payment_after_last")
    run = split.run
    before = run.before_finalize.cursor_value
    result = output["result"]

    assert before.phase is PHASE.STOPPED and before.payment_grant_cursor == 0
    assert len(before.result.stage_attempt_records) == 4
    assert before.earliest_attempted_at < run.context.ordered_payment_grants[0].paid_at
    assert run.cursor.payment_grant_cursor == 1 and run.cursor.phase is PHASE.FINALIZED
    assert result.updated_player_state.current_gold == before.result.updated_player_state.current_gold + 1000
    assert result.updated_player_state.current_growth_material == before.result.updated_player_state.current_growth_material + 30


def test_real_session_end_payment_includes_end_boundary_without_battle_or_rng_retry():
    def configure(arguments):
        end = START + timedelta(seconds=1)
        arguments.update(session_ended_at=end, payment_grants=[StagePaymentGrant(end, 1000, 30)])

    split, output = _compare("natural-normal-42", 0, configure)
    run = split.run
    before = run.before_finalize.cursor_value

    assert output["result"].stage_attempt_records == [] and before.payment_grant_cursor == 0
    assert run.cursor.payment_grant_cursor == 1
    assert output["result"].updated_player_state.current_gold == before.result.updated_player_state.current_gold + 1000
    assert output["result"].updated_player_state.current_growth_material == before.result.updated_player_state.current_growth_material + 30


@pytest.mark.parametrize("case_name", ["invalid_growth_cost", "invalid_previous_repeat", "invalid_growth_retry"])
def test_failed_execution_keeps_partial_state_and_rng_and_cannot_resume_or_finalize(case_name):
    split, output = _compare(case_name)
    run = split.run
    assert output["result"] is None and output["exception"] is not None
    assert run.failure is not None and run.cursor.phase is PHASE.FAILED
    assert len(run.cursor.result.stage_attempt_records) == 1
    assert len(run.cursor.result.party_power_snapshots) == 1
    assert output["rng_state"] != run.initial.rng_evidence[0]
    before = run.snapshot()

    run.assert_advance_is_inactive()
    with pytest.raises(RuntimeError, match="requires a STOPPED cursor"):
        generator._finalize_stage_session(run.context, run.cursor)

    assert run.cursor == before.cursor_value == run.failure.cursor_value
    assert _rng_evidence(run.context.rng) == before.rng_evidence == run.failure.rng_evidence
    assert run.cursor.result.updated_power_contribution_by_character_id is before.power_mapping


def test_ready_cursor_cannot_finalize_and_remains_resumable_without_rng_consumption():
    runs = []

    def split(**arguments):
        run = _SplitRun(arguments)
        runs.append(run)
        run.advance(1)
        run.pause()
        before = run.snapshot()
        with pytest.raises(RuntimeError, match="requires a STOPPED cursor"):
            generator._finalize_stage_session(run.context, run.cursor)
        assert run.cursor == before.cursor_value and run.cursor.phase is PHASE.READY
        assert _rng_evidence(run.context.rng) == before.rng_evidence
        run.advance()
        return run.finalize()

    continuous = run_case(CASE_BY_NAME["growth"])
    divided = run_case(CASE_BY_NAME["growth"], generate=split)
    assert divided == continuous
    assert runs[0].cursor.phase is PHASE.FINALIZED


@pytest.mark.parametrize("case_name", ["win", "growth", "mixed", "payments_unsorted"])
def test_result_lists_and_mapping_ownership_survive_every_pause(case_name):
    split, output = _compare(case_name)
    run = split.run
    assert output["result"] is run.aliases[0] is run.cursor.result
    assert len(run.pauses) == 3
    previous_mapping = run.initial.power_mapping
    previous_growth_count = 0
    for step in run.steps:
        growth_count = len(step.cursor_value.result.growth_retry_records)
        if growth_count > previous_growth_count:
            assert step.power_mapping is not previous_mapping
        else:
            assert step.power_mapping is previous_mapping
        previous_mapping, previous_growth_count = step.power_mapping, growth_count
    run.assert_references()
    assert run.cursor.result.updated_power_contribution_by_character_id is previous_mapping


@pytest.mark.parametrize("invalid", ["session-order", "party", "level", "payment-amount", "payment-time"])
def test_split_path_uses_the_same_public_input_validation_before_initialization(invalid):
    def configure(arguments):
        if invalid == "session-order":
            arguments["session_ended_at"] = START - timedelta(seconds=1)
        elif invalid == "party":
            arguments["party_character_ids"] = [101, 101, 103]
        elif invalid == "level":
            arguments["player_state"] = replace(arguments["player_state"], account_level=2)
        elif invalid == "payment-amount":
            arguments["payment_grants"] = [StagePaymentGrant(START, -1, 0)]
        else:
            arguments["payment_grants"] = [StagePaymentGrant(START - timedelta(seconds=1), 1, 0)]

    split, output = _compare("natural-normal-42", configure=configure)

    assert output["result"] is None and output["exception"][0] == "ValueError"
    assert output["rng_calls"] == []
    assert split.run is None
