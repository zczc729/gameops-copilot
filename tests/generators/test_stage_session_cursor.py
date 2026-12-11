"""Cursor storage and initialization preserve Stage state ownership and RNG order."""
from copy import deepcopy
from dataclasses import MISSING, fields
from datetime import datetime, timedelta
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant, StageSessionGenerationResult
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
RECORD_LIST_FIELDS = (
    "stage_attempt_records", "party_power_snapshots",
    "stage_reward_records", "growth_retry_records",
)


def _make_result():
    return StageSessionGenerationResult(
        stage_attempt_records=[
            dict(session_id=7, stage_id=3, result="win", attempted_at=START,
                 ended_at=START + timedelta(minutes=1)),
            dict(session_id=7, stage_id=4, result="loss",
                 attempted_at=START + timedelta(minutes=1),
                 ended_at=START + timedelta(minutes=2)),
        ],
        updated_player_state=PlayerSimulationState(
            4, [1, 2, 3], {3: 1, 4: 1}, 120, 925, 9000, 970, 80, 1,
        ),
        party_power_snapshots=[{101: 300, 102: 300, 103: 300} for _ in range(2)],
        growth_retry_records=[dict(
            character_id=101, growth_type="character_level", power_delta=25,
            gold_cost=1000, growth_material_cost=30,
            occurred_at=START + timedelta(minutes=2),
        )],
        updated_power_contribution_by_character_id={101: 325, 102: 300, 103: 300},
        updated_breakthrough_level_by_character_id={101: 0, 102: 1, 103: 5},
        stage_reward_records=[dict(
            attempt_index=0, reward_gold=100, reward_growth_material=10,
            occurred_at=START + timedelta(minutes=1),
        )],
    )


@pytest.fixture
def result():
    return _make_result()


@pytest.fixture
def cursor(result):
    return generator._StageSessionCursor(
        result=result,
        target_attempt_count=4,
        earliest_attempted_at=START + timedelta(minutes=2),
        consecutive_loss_count=1,
        next_stage_id_override=4,
        payment_grant_cursor=2,
        phase=generator._StageSessionPhase.READY,
    )


@pytest.fixture
def public_inputs():
    return dict(
        session_id=7, player_type="normal", session_started_at=START,
        session_ended_at=START + timedelta(minutes=10),
        player_state=PlayerSimulationState(3, [1, 2], {1: 1, 2: 1}, 120, 900, 10000, 1000, 80, 1),
        stage_configs_by_id={sid: StageConfig(sid, sid, 900 + sid * 50, 5, 100, 20, 10, 2, 40)
                             for sid in range(1, 7)},
        required_exp_by_level={1: 0, 2: 100, 3: 160, 4: 300},
        party_character_ids=[101, 102, 103],
        power_contribution_by_character_id={101: 300, 102: 300, 103: 300},
        breakthrough_level_by_character_id={101: 0, 102: 1, 103: 5},
        has_adena_bonus=False, interrupted_attempt_number=None,
    )


def test_cursor_preserves_required_fields_and_default_control_values():
    expected = {
        "result": StageSessionGenerationResult,
        "target_attempt_count": int,
        "earliest_attempted_at": datetime,
        "consecutive_loss_count": int,
        "next_stage_id_override": Optional[int],
        "payment_grant_cursor": int,
        "phase": generator._StageSessionPhase,
        "pending_attempt": Optional[generator._PreparedStageAttemptStep],
        "payments_from_timeline": bool,
        "last_post_loss_action": Optional[str],
    }
    assert get_type_hints(generator._StageSessionCursor) == expected
    assert [field.name for field in fields(generator._StageSessionCursor)] == list(expected)
    required = fields(generator._StageSessionCursor)[:-3]
    assert all(field.default is MISSING and field.default_factory is MISSING for field in required)
    pending = fields(generator._StageSessionCursor)[-3]
    assert pending.default is None and pending.default_factory is MISSING
    mode = fields(generator._StageSessionCursor)[-2]
    assert mode.default is False and mode.default_factory is MISSING
    selected_action = fields(generator._StageSessionCursor)[-1]
    assert selected_action.default is None and selected_action.default_factory is MISSING


def test_cursor_stores_all_explicit_values(cursor, result):
    assert vars(cursor) == dict(
        result=result, target_attempt_count=4,
        earliest_attempted_at=START + timedelta(minutes=2),
        consecutive_loss_count=1, next_stage_id_override=4,
        payment_grant_cursor=2, phase=generator._StageSessionPhase.READY,
        pending_attempt=None,
        payments_from_timeline=False,
        last_post_loss_action=None,
    )


def test_cursor_keeps_result_player_and_nested_state_references(cursor, result):
    state = result.updated_player_state
    assert cursor.result is result
    assert cursor.result.updated_player_state is state
    assert cursor.result.updated_player_state.cleared_stage_ids is state.cleared_stage_ids
    assert cursor.result.updated_player_state.attempt_counts_by_stage_id is state.attempt_counts_by_stage_id
    assert cursor.result.updated_power_contribution_by_character_id is result.updated_power_contribution_by_character_id
    assert cursor.result.updated_breakthrough_level_by_character_id is result.updated_breakthrough_level_by_character_id


@pytest.mark.parametrize("name", RECORD_LIST_FIELDS)
def test_accumulated_record_lists_keep_their_references(cursor, result, name):
    records = getattr(result, name)
    previous_records = list(records)

    assert getattr(cursor.result, name) is records
    for actual, previous in zip(getattr(cursor.result, name), previous_records):
        assert actual is previous

    appended = {}
    records.append(appended)
    assert getattr(cursor.result, name)[-1] is appended
    through_cursor = {}
    getattr(cursor.result, name).append(through_cursor)
    assert records[-1] is through_cursor


def test_replacing_result_power_mapping_is_visible_without_mutating_old_mapping(cursor, result):
    original = result.updated_power_contribution_by_character_id
    original_before = original.copy()
    replacement = {101: 350, 102: 300, 103: 300}

    result.updated_power_contribution_by_character_id = replacement

    assert cursor.result.updated_power_contribution_by_character_id is replacement
    cursor.result.updated_power_contribution_by_character_id[101] += 25
    assert replacement[101] == 375
    assert original == original_before
    assert cursor.result is result


def test_separately_owned_cursors_and_results_do_not_share_mutable_state(cursor):
    other_result = _make_result()
    other = generator._StageSessionCursor(
        result=other_result, target_attempt_count=4,
        earliest_attempted_at=START + timedelta(minutes=2),
        consecutive_loss_count=1, next_stage_id_override=4,
        payment_grant_cursor=2, phase=generator._StageSessionPhase.READY,
    )
    other_before = deepcopy(other)

    assert cursor is not other and cursor.result is not other.result
    assert cursor.result.updated_player_state is not other.result.updated_player_state
    for name in RECORD_LIST_FIELDS:
        assert getattr(cursor.result, name) is not getattr(other.result, name)
        assert getattr(cursor.result, name)[0] is not getattr(other.result, name)[0]
        getattr(cursor.result, name).append({})
    for name in ("updated_power_contribution_by_character_id",
                 "updated_breakthrough_level_by_character_id"):
        assert getattr(cursor.result, name) is not getattr(other.result, name)
        getattr(cursor.result, name)[101] += 1
    cursor.result.updated_player_state.current_gold -= 100
    cursor.result.updated_player_state.cleared_stage_ids.append(99)
    cursor.result.updated_player_state.attempt_counts_by_stage_id[99] = 1
    cursor.result.crash_attempt_index = 1
    cursor.target_attempt_count = 3
    cursor.earliest_attempted_at += timedelta(minutes=1)
    cursor.consecutive_loss_count += 1
    cursor.next_stage_id_override = None
    cursor.payment_grant_cursor += 1
    cursor.phase = generator._StageSessionPhase.FAILED

    assert other == other_before
    assert other.result is other_result


def test_phase_enum_distinguishes_preparation_wait_and_resumption_from_session_termination():
    assert {phase.name: phase.value for phase in generator._StageSessionPhase} == {
        "READY": "ready", "PREPARING": "preparing", "PREPARED": "prepared",
        "STARTING": "starting", "STARTED": "started",
        "RESUMING": "resuming", "STOPPED": "stopped",
        "FINALIZED": "finalized", "FAILED": "failed",
    }


@pytest.mark.parametrize("names", [
    ("READY", "STOPPED", "FINALIZED"),
    ("READY", "FAILED"),
])
def test_phase_can_record_caller_changes_without_executing_or_mutating_result(cursor, names):
    before = deepcopy(cursor.result)
    controls_before = {name: value for name, value in vars(cursor).items()
                       if name not in {"result", "phase"}}
    result_alias = cursor.result

    for name in names:
        phase = generator._StageSessionPhase[name]
        cursor.phase = phase
        assert cursor.phase is phase
        assert cursor.result is result_alias and cursor.result == before
        assert {key: value for key, value in vars(cursor).items()
                if key not in {"result", "phase"}} == controls_before


def test_next_session_attempt_number_can_be_derived_from_the_existing_records(cursor):
    assert len(cursor.result.stage_attempt_records) + 1 == 3
    cursor.result.stage_attempt_records.append({})
    assert len(cursor.result.stage_attempt_records) + 1 == 4


def test_construction_preserves_result_and_does_not_use_rng_or_query_db(result, monkeypatch):
    before = deepcopy(result)
    owned_rng = random.Random(42)
    owned_before, global_before = owned_rng.getstate(), random.getstate()
    rng_access = Mock(spec=random)
    execute = Mock(side_effect=AssertionError("Cursor construction must not query PostgreSQL"))
    monkeypatch.setattr(generator, "random", rng_access)
    monkeypatch.setattr(Connection, "execute", execute)

    cursor = generator._StageSessionCursor(
        result=result, target_attempt_count=4,
        earliest_attempted_at=START + timedelta(minutes=2),
        consecutive_loss_count=1, next_stage_id_override=None,
        payment_grant_cursor=0, phase=generator._StageSessionPhase.STOPPED,
    )

    assert cursor.result is result and result == before
    assert cursor.phase is generator._StageSessionPhase.STOPPED
    assert rng_access.mock_calls == []
    execute.assert_not_called()
    assert owned_rng.getstate() == owned_before
    assert random.getstate() == global_before


def test_existing_generator_initializes_cursor_once_and_keeps_result_and_rng(public_inputs, monkeypatch):
    kwargs = public_inputs
    inputs_before = deepcopy(kwargs)
    reference_inner, actual_inner = random.Random(42), random.Random(42)
    reference_rng = Mock(wraps=reference_inner, spec=random.Random)
    actual_rng = Mock(wraps=actual_inner, spec=random.Random)
    reference = generator.generate_stage_attempts_for_session(**kwargs, rng=reference_rng)
    reference_before = deepcopy(reference)
    stored = generator._StageSessionCursor(
        result=reference, target_attempt_count=len(reference.stage_attempt_records),
        earliest_attempted_at=START + timedelta(minutes=10),
        consecutive_loss_count=0, next_stage_id_override=None,
        payment_grant_cursor=0, phase=generator._StageSessionPhase.FINALIZED,
    )
    created = []
    original_constructor = generator._StageSessionCursor

    def capture_cursor(**values):
        cursor = original_constructor(**values)
        assert cursor.result.stage_attempt_records == []
        assert cursor.result.party_power_snapshots == []
        assert cursor.result.growth_retry_records == []
        assert cursor.result.stage_reward_records == []
        assert cursor.phase is generator._StageSessionPhase.READY
        assert cursor.earliest_attempted_at is START
        assert cursor.consecutive_loss_count == cursor.payment_grant_cursor == 0
        assert cursor.next_stage_id_override is None
        created.append(cursor)
        return cursor

    constructor = Mock(side_effect=capture_cursor)
    monkeypatch.setattr(generator, "_StageSessionCursor", constructor)

    actual = generator.generate_stage_attempts_for_session(**kwargs, rng=actual_rng)

    assert constructor.call_count == 1
    assert actual is created[0].result
    assert created[0].phase is generator._StageSessionPhase.FINALIZED
    assert created[0].earliest_attempted_at == actual.stage_attempt_records[-1]["ended_at"]
    assert created[0].payment_grant_cursor == 0
    assert stored.result is reference and reference == reference_before
    assert actual == reference
    assert actual_rng.mock_calls == reference_rng.mock_calls
    assert actual_inner.getstate() == reference_inner.getstate()
    assert kwargs == inputs_before


@pytest.mark.parametrize("player_type", ["light", "normal", "hardcore", "churn_risk"])
def test_initialization_preserves_count_draw_copies_and_initial_values(public_inputs, player_type):
    state = public_inputs["player_state"]
    powers = public_inputs["power_contribution_by_character_id"]
    levels = public_inputs["breakthrough_level_by_character_id"]
    before = deepcopy((state, powers, levels))
    expected_inner, actual_inner = random.Random(42), random.Random(42)
    expected_rng = Mock(wraps=expected_inner, spec=random.Random)
    actual_rng = Mock(wraps=actual_inner, spec=random.Random)
    expected_count = generator.determine_stage_attempt_count(player_type, expected_rng)
    global_before = random.getstate()

    cursor = generator._create_stage_session_cursor(
        player_type, START, state, powers, levels, actual_rng,
    )

    assert cursor.target_attempt_count == expected_count
    assert cursor.earliest_attempted_at is START
    assert cursor.consecutive_loss_count == cursor.payment_grant_cursor == 0
    assert cursor.next_stage_id_override is None
    assert cursor.phase is generator._StageSessionPhase.READY
    result = cursor.result
    assert result.crash_attempt_index is None
    assert all(getattr(result, name) == [] for name in RECORD_LIST_FIELDS)
    assert len({id(getattr(result, name)) for name in RECORD_LIST_FIELDS}) == len(RECORD_LIST_FIELDS)
    assert result.updated_player_state == state and result.updated_player_state is not state
    assert result.updated_player_state.cleared_stage_ids is not state.cleared_stage_ids
    assert result.updated_player_state.attempt_counts_by_stage_id is not state.attempt_counts_by_stage_id
    assert result.updated_power_contribution_by_character_id == powers
    assert result.updated_power_contribution_by_character_id is not powers
    assert result.updated_breakthrough_level_by_character_id == levels
    assert result.updated_breakthrough_level_by_character_id is not levels
    assert actual_rng.mock_calls == expected_rng.mock_calls
    assert actual_inner.getstate() == expected_inner.getstate()
    assert random.getstate() == global_before
    assert (state, powers, levels) == before


def test_initialization_keeps_copy_order_and_working_references_without_sql(public_inputs, monkeypatch):
    events, copied = [], {}
    original_count = generator.determine_stage_attempt_count
    original_copy = generator.copy_player_simulation_state
    original_result = generator.StageSessionGenerationResult
    original_cursor = generator._StageSessionCursor
    owned_rng = random.Random(42)

    class TrackedMapping(dict):
        def __init__(self, name, values):
            super().__init__(values)
            self.name = name

        def copy(self):
            events.append(self.name)
            copied[self.name] = super().copy()
            return copied[self.name]

    def count(**values):
        events.append("count")
        assert values["rng"] is owned_rng
        return original_count(**values)

    def copy_state(**values):
        events.append("player")
        copied["player"] = original_copy(**values)
        return copied["player"]

    def make_result(**values):
        events.append("result")
        assert values["updated_player_state"] is copied["player"]
        assert values["updated_power_contribution_by_character_id"] is copied["power"]
        assert values["updated_breakthrough_level_by_character_id"] is copied["breakthrough"]
        copied["result_arguments"] = values
        copied["result"] = original_result(**values)
        return copied["result"]

    def make_cursor(**values):
        events.append("cursor")
        assert values["result"] is copied["result"]
        return original_cursor(**values)

    monkeypatch.setattr(generator, "determine_stage_attempt_count", count)
    monkeypatch.setattr(generator, "copy_player_simulation_state", copy_state)
    monkeypatch.setattr(generator, "StageSessionGenerationResult", make_result)
    monkeypatch.setattr(generator, "_StageSessionCursor", make_cursor)
    execute = Mock(side_effect=AssertionError("Cursor initialization must not query PostgreSQL"))
    monkeypatch.setattr(Connection, "execute", execute)

    cursor = generator._create_stage_session_cursor(
        "normal", START, public_inputs["player_state"],
        TrackedMapping("power", public_inputs["power_contribution_by_character_id"]),
        TrackedMapping("breakthrough", public_inputs["breakthrough_level_by_character_id"]),
        owned_rng,
    )

    assert events == ["count", "power", "breakthrough", "player", "result", "cursor"]
    assert cursor.result is copied["result"]
    for name in RECORD_LIST_FIELDS:
        assert getattr(cursor.result, name) is copied["result_arguments"][name]
    execute.assert_not_called()


def test_initialized_users_do_not_share_results_or_mutate_source_state(public_inputs):
    state = public_inputs["player_state"]
    powers = public_inputs["power_contribution_by_character_id"]
    levels = public_inputs["breakthrough_level_by_character_id"]
    source_before = deepcopy((state, powers, levels))
    first = generator._create_stage_session_cursor("normal", START, state, powers, levels, random.Random(42))
    second = generator._create_stage_session_cursor("normal", START, state, powers, levels, random.Random(42))
    second_before = deepcopy(second)

    assert first.result is not second.result
    assert first.result.updated_player_state is not second.result.updated_player_state
    for name in RECORD_LIST_FIELDS:
        assert getattr(first.result, name) is not getattr(second.result, name)
        getattr(first.result, name).append({})
    first.result.updated_player_state.current_gold -= 100
    first.result.updated_player_state.cleared_stage_ids.append(99)
    first.result.updated_player_state.attempt_counts_by_stage_id[99] = 1
    first.result.updated_power_contribution_by_character_id[101] += 25
    first.result.updated_breakthrough_level_by_character_id[101] += 1
    first.payment_grant_cursor = 1
    first.phase = generator._StageSessionPhase.FAILED

    assert second == second_before
    assert (state, powers, levels) == source_before


@pytest.mark.parametrize("invalid,message", [
    ("session", "session_ended_at must not be earlier"),
    ("payment", "payment grant falls outside session time"),
    ("party", "party_character_ids must contain exactly 3 unique characters"),
    ("level", "account_level does not match account_exp_total"),
])
def test_public_input_validation_still_precedes_initialization(public_inputs, monkeypatch, invalid, message):
    if invalid == "session":
        public_inputs["session_ended_at"] = START - timedelta(seconds=1)
    elif invalid == "payment":
        public_inputs["payment_grants"] = [StagePaymentGrant(START - timedelta(seconds=1), 100, 10)]
    elif invalid == "party":
        public_inputs["party_character_ids"] = [101, 102]
    else:
        public_inputs["player_state"].account_level = 2
    before = deepcopy(public_inputs)
    rng = random.Random(42)
    rng_before = rng.getstate()
    initialize = Mock(wraps=generator._create_stage_session_cursor)
    monkeypatch.setattr(generator, "_create_stage_session_cursor", initialize)

    with pytest.raises(ValueError, match=message):
        generator.generate_stage_attempts_for_session(**public_inputs, rng=rng)

    initialize.assert_not_called()
    assert rng.getstate() == rng_before
    assert public_inputs == before


@pytest.mark.parametrize("crash", [False, True])
def test_generated_result_keeps_initial_references_and_final_growth_mapping_and_crash(
    public_inputs, monkeypatch, crash,
):
    initialize = generator._create_stage_session_cursor
    grow = generator._execute_stage_growth_retry
    captured, growth_maps = {}, []

    def capture_initial(**values):
        cursor = initialize(**values)
        captured["cursor"] = cursor
        captured["initial_power"] = cursor.result.updated_power_contribution_by_character_id
        captured["state"] = cursor.result.updated_player_state
        captured["lists"] = {name: getattr(cursor.result, name) for name in RECORD_LIST_FIELDS}
        return cursor

    def capture_growth(**values):
        powers, record = grow(**values)
        growth_maps.append(powers)
        return powers, record

    monkeypatch.setattr(generator, "_create_stage_session_cursor", capture_initial)
    monkeypatch.setattr(generator, "_execute_stage_growth_retry", capture_growth)
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=2))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(return_value="loss"))
    monkeypatch.setattr(generator, "determine_post_loss_action", Mock(return_value="growth_retry"))
    if crash:
        public_inputs.update(platform="ios", game_version_id=1, incident_rule={})
        monkeypatch.setattr(generator, "determine_crash_probability", Mock(return_value=1.0))
        monkeypatch.setattr(generator, "should_generate_crash", Mock(side_effect=[False, True]))

    result = generator.generate_stage_attempts_for_session(**public_inputs, rng=random.Random(42))

    assert result is captured["cursor"].result
    assert result.updated_player_state is captured["state"]
    for name, records in captured["lists"].items():
        assert getattr(result, name) is records
    assert len(result.stage_attempt_records) == len(result.party_power_snapshots) == 2
    assert len(growth_maps) == len(result.growth_retry_records) == (1 if crash else 2)
    assert result.updated_power_contribution_by_character_id is growth_maps[-1]
    assert result.updated_power_contribution_by_character_id is not captured["initial_power"]
    assert captured["initial_power"] == public_inputs["power_contribution_by_character_id"]
    assert result.crash_attempt_index == (1 if crash else None)
