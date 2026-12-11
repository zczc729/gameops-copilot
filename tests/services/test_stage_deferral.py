"""캐릭터 부족 시 선택적 Stage 보류의 준비·RNG·원장 저장 계약."""

import random
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

from src.database import engine
from src.generators import stage_attempt_generator
from src.generation_config import GAME_TIMEZONE
from src.models.character_models import CharacterConfig
from src.models.payment_models import PreparedPaymentRecord
from src.models.stage_models import StageConfig
from src.models.user_models import PlayerSimulationState
from src.services import stage_attempt_service as service


START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(minutes=30)


@pytest.fixture
def stage(monkeypatch):
    state = PlayerSimulationState(1, [], {}, 100, 900, 500, 20, 0, 1)
    setup = SimpleNamespace(state=state)
    setup.fetch_state = Mock(return_value=state)
    setup.fetch_characters = Mock()
    setup.party = Mock(wraps=service.generate_stage_session_party)
    setup.generate = Mock(wraps=service.generate_stage_attempts_for_session)
    monkeypatch.setattr(service, "fetch_player_simulation_state", setup.fetch_state)
    monkeypatch.setattr(service, "fetch_user_character_state", setup.fetch_characters)
    monkeypatch.setattr(service, "generate_stage_session_party", setup.party)
    monkeypatch.setattr(service, "generate_stage_attempts_for_session", setup.generate)
    setup.connection = Mock(spec=Connection)
    setup.rng = Mock(spec=random.Random, wraps=random.Random(42))
    setup.arguments = dict(
        connection=setup.connection, user_id=42, session_id=7, player_type="light",
        session_started_at=START, session_ended_at=END,
        stage_configs_by_id={1: StageConfig(1, 1, 700, 20, 100, 50, 5, 2, 20)},
        required_exp_by_level={1: 0, 2: 10000},
        characters_by_id={cid: CharacterConfig(
            cid, "ADENA" if cid == 8 else f"CHAR_{cid}", str(cid), 5 if cid == 8 else 4,
            "attack", START - timedelta(days=10), cid == 8, True,
        ) for cid in (1, 2, 3, 4, 8)},
        interrupted_attempt_number=None, rng=setup.rng,
    )
    def own(count):
        setup.character_state = (
            {cid: 0 for cid in range(1, count + 1)},
            {cid: 900 // min(3, count) for cid in range(1, count + 1)},
            {cid: 100 + cid for cid in range(1, count + 1)},
            {cid: START - timedelta(days=1) for cid in range(1, count + 1)},
        )
        setup.fetch_characters.return_value = setup.character_state
    setup.own = own
    own(1)
    setup.prepare = lambda **kwargs: service.prepare_stage_session_with_connection(**{**setup.arguments, **kwargs})
    yield setup
    assert setup.connection.mock_calls == []


@pytest.mark.parametrize("count", [1, 2])
def test_deferral_returns_independent_empty_stage_without_rng_or_writes(stage, count):
    stage.own(count)
    original = deepcopy((stage.state, stage.character_state))
    prepared = stage.prepare(allow_stage_deferral=True)
    result = prepared.result
    assert (prepared.user_id, prepared.session_id) == (42, 7)
    assert prepared.party_character_ids == result.party_power_snapshots == []
    assert result.stage_attempt_records == result.stage_reward_records == result.growth_retry_records == []
    assert result.crash_attempt_index is None
    assert result.updated_player_state == stage.state
    assert result.updated_player_state is not stage.state
    assert result.updated_power_contribution_by_character_id == stage.character_state[1]
    assert result.updated_breakthrough_level_by_character_id == stage.character_state[0]
    assert prepared.user_character_id_by_character_id == stage.character_state[2]
    stage.party.assert_not_called()
    stage.generate.assert_not_called()
    stage.rng.assert_not_called()
    assert stage.rng.mock_calls == []
    stage.fetch_state.assert_called_once_with(connection=stage.connection, user_id=42)
    stage.fetch_characters.assert_called_once_with(connection=stage.connection, user_id=42)
    result.updated_player_state.cleared_stage_ids.append(99)
    result.updated_player_state.attempt_counts_by_stage_id[99] = 1
    result.updated_power_contribution_by_character_id[1] += 1
    prepared.user_character_id_by_character_id.clear()
    assert (stage.state, stage.character_state) == original


@pytest.mark.parametrize('count', [1, 2])
def test_deferral_skips_active_difficulty_and_attack_calculations(stage, monkeypatch, count):
    stage.own(count)
    stage.state.current_stage_id = 4
    stage.arguments['stage_configs_by_id'][4] = replace(
        stage.arguments['stage_configs_by_id'][1], stage_id=4,
        stage_order=4, base_recommended_power=1200)
    modifier = Mock(wraps=stage_attempt_generator.apply_enemy_attack_win_probability_modifier)
    monkeypatch.setattr(stage_attempt_generator, 'apply_enemy_attack_win_probability_modifier', modifier)
    rule = dict(starts_at=datetime(2026, 9, 27, tzinfo=GAME_TIMEZONE), ends_at=None,
                target_stage_id=4, target_platform=None, target_version_id=None,
                parameter_config=dict(recommended_power_multiplier=1.2, enemy_attack_multiplier=1.25))
    prepared = stage.prepare(allow_stage_deferral=True, difficulty_incident_rule=rule)
    assert prepared.result.stage_attempt_records == prepared.result.stage_reward_records == []
    assert prepared.party_character_ids == []
    assert prepared.result.crash_attempt_index is None
    stage.generate.assert_not_called()
    modifier.assert_not_called()
    assert stage.rng.mock_calls == []


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("explicit_false", [False, True])
def test_default_and_false_keep_original_insufficient_party_error(stage, count, explicit_false):
    stage.own(count)
    with pytest.raises(ValueError, match="at least 3 eligible characters"):
        stage.prepare(**({"allow_stage_deferral": False} if explicit_false else {}))
    stage.party.assert_called_once()
    stage.generate.assert_not_called()
    assert stage.rng.mock_calls == []


@pytest.mark.parametrize("count", [3, 4])
@pytest.mark.parametrize("with_payment", [False, True])
def test_ready_party_retains_result_and_exact_rng_consumption(stage, count, with_payment):
    stage.own(count)
    payments = [PreparedPaymentRecord(42, 7, START + timedelta(minutes=1), 1, 2, 4900,
                                      "fixed", 100, 5000, 200, 1)] if with_payment else []
    snapshots = []
    original = deepcopy((stage.state, stage.character_state, payments))
    for mode in [None, False, True]:
        rng = Mock(spec=random.Random, wraps=random.Random(42))
        result = stage.prepare(rng=rng, prepared_payments=payments,
                               **({} if mode is None else {"allow_stage_deferral": mode}))
        snapshots.append((deepcopy(result), rng._mock_wraps.getstate(), list(rng.mock_calls)))
    assert snapshots[0] == snapshots[1] == snapshots[2]
    assert snapshots[0][0].result.stage_attempt_records
    assert (stage.state, stage.character_state, payments) == original


def test_future_acquisitions_are_excluded_and_equality_is_eligible(stage):
    stage.own(3)
    acquired = stage.character_state[3]
    acquired[2] = START
    acquired[3] = START + timedelta(microseconds=1)
    assert stage.prepare(allow_stage_deferral=True).party_character_ids == []
    acquired[3] = START
    stage.party.reset_mock()
    prepared = stage.prepare(allow_stage_deferral=True)
    assert set(prepared.party_character_ids) == {1, 2, 3}
    stage.party.assert_called_once()


def test_three_ready_characters_use_original_path_without_selecting_future_fourth(stage):
    stage.own(4)
    stage.character_state[3][4] = START + timedelta(seconds=1)
    prepared = stage.prepare(allow_stage_deferral=True)
    assert set(prepared.party_character_ids) == {1, 2, 3}
    assert prepared.result.stage_attempt_records


@pytest.mark.parametrize("empty", [False, True])
def test_zero_eligible_characters_still_raise(stage, empty):
    if empty:
        stage.own(0)
    else:
        stage.character_state[3][1] = START + timedelta(seconds=1)
    with pytest.raises(ValueError, match="at least 3 eligible characters"):
        stage.prepare(allow_stage_deferral=True)
    assert stage.rng.mock_calls == []


def test_deferred_payments_only_change_copied_end_forecast_and_preserve_input(stage):
    payments = [PreparedPaymentRecord(42, 7, at, index, 2, 4900, f"fixed-{index}", 100, gold, material, 10)
                for index, (at, gold, material) in enumerate([
                    (END, 1000, 30), (START, 2000, 40), (START + timedelta(minutes=5), 3000, 50),
                ], 1)]
    original = deepcopy((payments, stage.state))
    prepared = stage.prepare(allow_stage_deferral=True, prepared_payments=payments)
    expected = replace(stage.state, current_gold=6500, current_growth_material=140)
    assert prepared.result.updated_player_state == expected
    assert (payments, stage.state) == original
    assert prepared.result.stage_attempt_records == prepared.result.growth_retry_records == []
    assert stage.rng.mock_calls == []


@pytest.mark.parametrize("problem", [
    "missing_acquired", "mismatched_mapping", "duplicate_owned_id", "invalid_owned_id",
    "missing_character_master", "mismatched_character_master", "missing_adena", "missing_stage_master",
    "acquired_none", "acquired_naive", "acquired_before_release", "release_naive",
    "negative_power", "invalid_level", "unknown_player", "bad_exp", "bad_account_level",
    "negative_balance", "reversed_session", "naive_session",
])
def test_invalid_state_or_master_is_not_hidden_as_deferral(stage, problem):
    levels, power, ids, acquired = stage.character_state
    args = stage.arguments
    if problem == "missing_acquired":
        acquired.clear()
    elif problem == "mismatched_mapping":
        power[2] = 100
    elif problem == "duplicate_owned_id":
        stage.own(2)
        stage.character_state[2][2] = stage.character_state[2][1]
    elif problem == "invalid_owned_id":
        ids[1] = True
    elif problem == "missing_character_master":
        args["characters_by_id"].pop(1)
    elif problem == "mismatched_character_master":
        args["characters_by_id"][1] = replace(args["characters_by_id"][1], character_id=99)
    elif problem == "missing_adena":
        args["characters_by_id"].pop(8)
    elif problem == "missing_stage_master":
        args["stage_configs_by_id"].clear()
    elif problem == "acquired_none":
        acquired[1] = None
    elif problem == "acquired_naive":
        acquired[1] = START.replace(tzinfo=None)
    elif problem == "acquired_before_release":
        acquired[1] = START - timedelta(days=11)
    elif problem == "release_naive":
        args["characters_by_id"][1] = replace(args["characters_by_id"][1], released_at=START.replace(tzinfo=None))
    elif problem == "negative_power":
        power[1] = -1
    elif problem == "invalid_level":
        levels[1] = 7
    elif problem == "unknown_player":
        args["player_type"] = "unknown"
    elif problem == "bad_exp":
        args["required_exp_by_level"].clear()
    elif problem == "bad_account_level":
        stage.state.account_level = 2
    elif problem == "negative_balance":
        stage.state.current_gold = -1
    elif problem == "reversed_session":
        args["session_ended_at"] = START - timedelta(seconds=1)
    else:
        args["session_ended_at"] = END.replace(tzinfo=None)
    with pytest.raises(ValueError):
        stage.prepare(allow_stage_deferral=True)
    stage.party.assert_not_called()
    stage.generate.assert_not_called()
    assert stage.rng.mock_calls == []


@pytest.mark.parametrize("changes", [
    dict(user_id=99), dict(session_id=99),
    dict(paid_at=START - timedelta(microseconds=1)), dict(paid_at=END + timedelta(microseconds=1)),
    dict(paid_at=START.replace(tzinfo=None)), dict(grant_gold=-1), dict(grant_material=True),
    dict(grant_gold=1.5), dict(grant_diamonds=-1), dict(grant_tickets=-1),
])
def test_deferred_payment_still_validates_context_time_and_grants(stage, changes):
    payment = PreparedPaymentRecord(42, 7, START, 1, 2, 4900, "fixed", 100, 500, 20, 1)
    with pytest.raises(ValueError):
        stage.prepare(allow_stage_deferral=True, prepared_payments=[replace(payment, **changes)])
    assert stage.state.current_gold == 500
    stage.party.assert_not_called()
    stage.generate.assert_not_called()
    assert stage.rng.mock_calls == []


@pytest.mark.parametrize("count", [1, 2])
def test_deferred_preparation_is_readonly_and_real_timeline_persists_original_payment(postgres_sample, count):
    from src.repositories.master_data_repository import (
        fetch_character_configs_by_id, fetch_required_exp_by_level, fetch_stage_configs_by_id,
    )
    from src.services.payment_service import prepare_payment_records_with_connection
    from src.services.analysis_session_timeline_service import save_analysis_session_timeline_with_connection

    uid = postgres_sample[0]
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id>:count"),
                           dict(uid=uid, count=count))
    stages, exp, characters = fetch_stage_configs_by_id(), fetch_required_exp_by_level(), fetch_character_configs_by_id()
    rng = random.Random(42)
    with engine.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        session = connection.execute(text("SELECT session_id,started_at,ended_at FROM ops.sessions WHERE user_id=:uid"),
                                     dict(uid=uid)).mappings().one()
        before = dict(connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),
                                         dict(uid=uid)).all())
        payments = prepare_payment_records_with_connection(
            connection, uid, "middle", [(session["started_at"] + timedelta(minutes=5), session["session_id"])],
            1, rng, required_first_product_code="STARTER_PACK",
        )
        rng_before = rng.getstate()
        prepared = service.prepare_stage_session_with_connection(
            connection, uid, session["session_id"], "normal", session["started_at"], session["ended_at"],
            stages, exp, characters, None, rng, prepared_payments=payments, allow_stage_deferral=True,
        )
        assert rng.getstate() == rng_before
        assert prepared.result.updated_player_state.current_gold == before["gold"] + payments[0].grant_gold
        assert prepared.result.updated_player_state.current_growth_material == before["growth_material"] + payments[0].grant_material
        assert dict(connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"),
                                       dict(uid=uid)).all()) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=uid)).scalar_one() == 0
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            saved = service.save_stage_session_records_with_connection(connection, uid, session["session_id"], prepared)
            assert saved.stage_attempt_ids == [] and saved.crash_event_id is None
            timeline = save_analysis_session_timeline_with_connection(connection, saved, payments)
            assert len(timeline.payments) == 1 and timeline.payments[0].prepared is payments[0]
            assert timeline.cancelled_payments == ()
            connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            for table in ("stage_attempts", "stage_party_members"):
                condition = "session_id=:sid" if table == "stage_attempts" else "stage_attempt_id IN (SELECT stage_attempt_id FROM ops.stage_attempts WHERE session_id=:sid)"
                assert connection.execute(text(f"SELECT COUNT(*) FROM ops.{table} WHERE {condition}"),
                                          dict(sid=session["session_id"])).scalar_one() == 0
            actual = dict(connection.execute(text("SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid"), dict(uid=uid)).all())
            assert actual["gold"] == prepared.result.updated_player_state.current_gold
            assert actual["growth_material"] == prepared.result.updated_player_state.current_growth_material
        finally:
            transaction.rollback()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"), dict(uid=uid)).scalar_one() == 0
