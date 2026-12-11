"""Fixed Stage inputs retain borrowed references without advancing execution."""
from dataclasses import FrozenInstanceError, MISSING, fields
from copy import deepcopy
from datetime import datetime, timedelta
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.models.stage_attempt_models import StagePaymentGrant
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
FIELD_TYPES = {
    "session_id": int,
    "player_type": str,
    "session_started_at": datetime,
    "session_ended_at": datetime,
    "stage_configs_by_id": dict[int, StageConfig],
    "required_exp_by_level": dict[int, int],
    "party_character_ids": list[int],
    "has_adena_bonus": bool,
    "interrupted_attempt_number": Optional[int],
    "platform": Optional[str],
    "game_version_id": Optional[int],
    "incident_rule": Optional[dict[str, object]],
    "difficulty_incident_rule": Optional[dict[str, object]],
    "ordered_payment_grants": list[StagePaymentGrant],
    "final_stage_id": int,
    "rng": random.Random,
}


@pytest.fixture
def context_inputs():
    return dict(
        session_id=7,
        player_type="normal",
        session_started_at=START,
        session_ended_at=START + timedelta(minutes=10),
        stage_configs_by_id={
            30: StageConfig(30, 1, 900, 5, 100, 20, 10, 2, 40),
            10: StageConfig(10, 2, 950, 5, 120, 25, 12, 3, 50),
        },
        required_exp_by_level={1: 0, 2: 100, 3: 160},
        party_character_ids=[101, 102, 103],
        has_adena_bonus=True,
        interrupted_attempt_number=3,
        platform="ios",
        game_version_id=1,
        incident_rule={"parameter_config": {"crash_code": "stage_crash"}},
        difficulty_incident_rule={"parameter_config": {"recommended_power_multiplier": 1.2}},
        ordered_payment_grants=[
            StagePaymentGrant(START + timedelta(minutes=1), 100, 10),
            StagePaymentGrant(START + timedelta(minutes=1), 200, 20),
            StagePaymentGrant(START + timedelta(minutes=3), 300, 30),
        ],
        final_stage_id=10,
        rng=random.Random(42),
    )


def test_context_has_only_fixed_input_fields_with_python39_types_and_explicit_arguments():
    model = generator._StageSessionExecutionContext

    assert model.__dataclass_params__.frozen is True
    assert get_type_hints(model) == FIELD_TYPES
    assert [field.name for field in fields(model)] == list(FIELD_TYPES)
    assert all(field.default is MISSING and field.default_factory is MISSING
               for field in fields(model))


def test_context_stores_every_input_and_preserves_all_references(context_inputs):
    context = generator._StageSessionExecutionContext(**context_inputs)

    assert vars(context) == context_inputs
    for name, value in context_inputs.items():
        assert getattr(context, name) is value
    assert context.incident_rule["parameter_config"] is context_inputs["incident_rule"]["parameter_config"]
    assert context.difficulty_incident_rule["parameter_config"] is context_inputs["difficulty_incident_rule"]["parameter_config"]
    for stage_id, config in context_inputs["stage_configs_by_id"].items():
        assert context.stage_configs_by_id[stage_id] is config
    # The existing final-stage rule uses stage_order, not the largest stage ID.
    assert context.final_stage_id == 10


@pytest.mark.parametrize("name", FIELD_TYPES)
def test_frozen_context_rejects_reassignment_of_each_field(context_inputs, name):
    context = generator._StageSessionExecutionContext(**context_inputs)
    original = getattr(context, name)

    with pytest.raises(FrozenInstanceError):
        setattr(context, name, object())

    assert getattr(context, name) is original


@pytest.mark.parametrize("empty", [False, True])
def test_context_keeps_the_prepared_payment_list_and_stable_equal_time_order(context_inputs, empty):
    if empty:
        context_inputs["ordered_payment_grants"] = []
    payments = context_inputs["ordered_payment_grants"]
    before = list(payments)

    context = generator._StageSessionExecutionContext(**context_inputs)

    assert context.ordered_payment_grants is payments
    assert context.ordered_payment_grants == before
    for actual, original in zip(context.ordered_payment_grants, before):
        assert actual is original
    if not empty:
        assert payments[0].paid_at == payments[1].paid_at
        assert [grant.gold for grant in context.ordered_payment_grants] == [100, 200, 300]


def test_context_preserves_explicit_optional_none_inputs(context_inputs):
    for name in ("interrupted_attempt_number", "platform", "game_version_id",
                 "incident_rule", "difficulty_incident_rule"):
        context_inputs[name] = None

    context = generator._StageSessionExecutionContext(**context_inputs)

    for name in ("interrupted_attempt_number", "platform", "game_version_id",
                 "incident_rule", "difficulty_incident_rule"):
        assert getattr(context, name) is None


def test_context_creation_keeps_rng_identity_and_state_without_rng_or_sql_calls(context_inputs, monkeypatch):
    rng = context_inputs["rng"]
    owned_before, global_before = rng.getstate(), random.getstate()
    rng_access = Mock(spec=random)
    execute = Mock(side_effect=AssertionError("Context construction must not query PostgreSQL"))
    monkeypatch.setattr(generator, "random", rng_access)
    monkeypatch.setattr(Connection, "execute", execute)

    context = generator._StageSessionExecutionContext(**context_inputs)

    assert context.rng is rng
    assert context.rng.getstate() == owned_before
    assert random.getstate() == global_before
    assert rng_access.mock_calls == []
    execute.assert_not_called()


def test_contexts_with_separately_owned_user_inputs_are_independent(context_inputs):
    first = generator._StageSessionExecutionContext(**context_inputs)
    second_inputs = dict(
        context_inputs, session_id=8, party_character_ids=[201, 202, 203],
        ordered_payment_grants=[], rng=random.Random(7),
    )
    second = generator._StageSessionExecutionContext(**second_inputs)
    second_rng_before = second.rng.getstate()

    assert first is not second and (first.session_id, second.session_id) == (7, 8)
    assert first.party_character_ids is not second.party_character_ids
    assert first.ordered_payment_grants is not second.ordered_payment_grants
    assert first.rng is not second.rng
    # Masters may be intentionally shared; user-specific inputs are caller-owned.
    assert first.stage_configs_by_id is second.stage_configs_by_id
    assert first.required_exp_by_level is second.required_exp_by_level
    context_inputs["party_character_ids"].append(104)
    context_inputs["ordered_payment_grants"].clear()
    first.rng.random()

    assert second.party_character_ids == [201, 202, 203]
    assert second.ordered_payment_grants == []
    assert second.rng.getstate() == second_rng_before


def test_frozen_is_shallow_and_does_not_replace_or_deep_freeze_borrowed_inputs(context_inputs):
    first = generator._StageSessionExecutionContext(**context_inputs)
    second = generator._StageSessionExecutionContext(**context_inputs)
    party = context_inputs["party_character_ids"]
    payments = context_inputs["ordered_payment_grants"]

    party.append(104)
    context_inputs["required_exp_by_level"][4] = 300

    assert first is not second
    assert first.party_character_ids is second.party_character_ids is party
    assert first.ordered_payment_grants is second.ordered_payment_grants is payments
    assert first.required_exp_by_level is second.required_exp_by_level is context_inputs["required_exp_by_level"]
    assert first.party_character_ids[-1] == second.party_character_ids[-1] == 104
    assert first.required_exp_by_level[4] == second.required_exp_by_level[4] == 300


@pytest.fixture
def public_inputs(context_inputs):
    values = {name: value for name, value in context_inputs.items()
              if name not in {"final_stage_id", "ordered_payment_grants", "rng"}}
    values.update(
        player_state=PlayerSimulationState(30, [], {}, 120, 900, 10000, 1000, 80, 1),
        power_contribution_by_character_id={101: 300, 102: 300, 103: 300},
        breakthrough_level_by_character_id={101: 0, 102: 1, 103: 5},
        payment_grants=context_inputs["ordered_payment_grants"],
        incident_rule=None, difficulty_incident_rule=None,
    )
    return values


@pytest.mark.parametrize("payment_input", ["none", "empty", "unsorted", "tuple"])
def test_public_generation_builds_context_once_before_cursor_with_original_references(
    public_inputs, monkeypatch, payment_input,
):
    grants = public_inputs["payment_grants"]
    if payment_input == "none":
        source, expected = None, []
    elif payment_input == "empty":
        source, expected = [], []
    else:
        source = [grants[2], grants[1], grants[0]]
        if payment_input == "tuple":
            source = tuple(source)
        expected = [grants[1], grants[0], grants[2]]
    public_inputs["payment_grants"] = source
    inputs_before = deepcopy(public_inputs)
    rng = random.Random(42)
    rng_before = rng.getstate()
    model, initialize = generator._StageSessionExecutionContext, generator._create_stage_session_cursor
    contexts, cursors, events = [], [], []

    def create_context(**values):
        events.append("context")
        assert rng.getstate() == rng_before
        context = model(**values)
        assert rng.getstate() == rng_before
        contexts.append(context)
        return context

    def create_cursor(**values):
        events.append("cursor")
        context = contexts[0]
        assert values["player_type"] is context.player_type
        assert values["session_started_at"] is context.session_started_at
        assert values["rng"] is context.rng is rng
        assert rng.getstate() == rng_before
        cursor = initialize(**values)
        cursors.append(cursor)
        return cursor

    construct = Mock(side_effect=create_context)
    create = Mock(side_effect=create_cursor)
    apply_grants = Mock(wraps=generator._apply_stage_payment_grants_until)
    execute = Mock(side_effect=AssertionError("Stage Context binding must not query PostgreSQL"))
    monkeypatch.setattr(generator, "_StageSessionExecutionContext", construct)
    monkeypatch.setattr(generator, "_create_stage_session_cursor", create)
    monkeypatch.setattr(generator, "_apply_stage_payment_grants_until", apply_grants)
    monkeypatch.setattr(Connection, "execute", execute)

    result = generator.generate_stage_attempts_for_session(**public_inputs, rng=rng)

    assert construct.call_count == create.call_count == 1
    assert events == ["context", "cursor"]
    context = contexts[0]
    assert context.rng is rng
    for name in FIELD_TYPES.keys() - {"ordered_payment_grants", "final_stage_id", "rng"}:
        assert getattr(context, name) is public_inputs[name]
    assert context.final_stage_id == 10
    assert context.ordered_payment_grants is not source
    assert context.ordered_payment_grants == expected
    for actual, original in zip(context.ordered_payment_grants, expected):
        assert actual is original
    assert result is cursors[0].result
    assert result.updated_player_state is not public_inputs["player_state"]
    assert apply_grants.call_count == len(result.stage_attempt_records) + 1
    assert all(call.kwargs["payment_grants"] is context.ordered_payment_grants
               for call in apply_grants.call_args_list)
    assert apply_grants.call_args.kwargs["cutoff"] is context.session_ended_at
    assert apply_grants.call_args.kwargs["player_state"] is result.updated_player_state
    assert public_inputs == inputs_before
    execute.assert_not_called()


@pytest.mark.parametrize("invalid,message", [
    ("session", "session_ended_at must not be earlier"),
    ("payment", "payment grant falls outside session time"),
    ("party", "party_character_ids must contain exactly 3 unique characters"),
    ("level", "account_level does not match account_exp_total"),
])
def test_invalid_public_inputs_fail_before_context_and_cursor_creation(
    public_inputs, monkeypatch, invalid, message,
):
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
    construct = Mock(wraps=generator._StageSessionExecutionContext)
    create = Mock(wraps=generator._create_stage_session_cursor)
    monkeypatch.setattr(generator, "_StageSessionExecutionContext", construct)
    monkeypatch.setattr(generator, "_create_stage_session_cursor", create)

    with pytest.raises(ValueError, match=message):
        generator.generate_stage_attempts_for_session(**public_inputs, rng=rng)

    construct.assert_not_called()
    create.assert_not_called()
    assert rng.getstate() == rng_before
    assert public_inputs == before


def test_public_execution_reads_context_fields_for_initialization_and_remaining_grants(public_inputs, monkeypatch):
    reads = []
    model = generator._StageSessionExecutionContext

    class ReadTrackingContext(model):
        def __getattribute__(self, name):
            if name in FIELD_TYPES:
                reads.append(name)
            return super().__getattribute__(name)

    monkeypatch.setattr(generator, "_StageSessionExecutionContext", ReadTrackingContext)
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(return_value="win"))

    generator.generate_stage_attempts_for_session(**public_inputs, rng=random.Random(42))

    assert reads[:3] == ["player_type", "session_started_at", "rng"]
    assert reads[-2:] == ["session_ended_at", "ordered_payment_grants"]
    assert set(reads) == set(FIELD_TYPES)


def test_each_public_call_owns_a_context_and_payment_copy_with_the_same_owner_rng(public_inputs, monkeypatch):
    model = generator._StageSessionExecutionContext
    contexts = []
    rng = random.Random(42)
    source_payments = public_inputs["payment_grants"]
    before = deepcopy(public_inputs)

    def capture_context(**values):
        context = model(**values)
        contexts.append(context)
        return context

    monkeypatch.setattr(generator, "_StageSessionExecutionContext", capture_context)

    first_result = generator.generate_stage_attempts_for_session(**public_inputs, rng=rng)
    second_result = generator.generate_stage_attempts_for_session(
        **dict(public_inputs, session_id=8), rng=rng,
    )

    first, second = contexts
    assert first is not second
    assert (first.session_id, second.session_id) == (7, 8)
    assert first.rng is second.rng is rng
    assert first.stage_configs_by_id is second.stage_configs_by_id is public_inputs["stage_configs_by_id"]
    assert first.required_exp_by_level is second.required_exp_by_level is public_inputs["required_exp_by_level"]
    assert first.party_character_ids is second.party_character_ids is public_inputs["party_character_ids"]
    assert first.ordered_payment_grants is not second.ordered_payment_grants
    assert first.ordered_payment_grants is not source_payments
    assert second.ordered_payment_grants is not source_payments
    for context in contexts:
        for actual, original in zip(context.ordered_payment_grants, source_payments):
            assert actual is original
    assert first_result is not second_result
    assert first_result.updated_player_state is not second_result.updated_player_state
    assert first_result.stage_attempt_records is not second_result.stage_attempt_records
    assert public_inputs == before
