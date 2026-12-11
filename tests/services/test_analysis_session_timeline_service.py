"""실제 DB 테스트와 별개로 원장의 우선순위·원본 전달·실패 전파 계약을 검증한다."""

import random
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.models.analysis_session_timeline_models import PlannedMissionCompletion
from src.models.payment_models import PreparedPaymentRecord
from src.models.stage_attempt_models import PreparedStageSession, SavedStageSessionRecords, StageSessionGenerationResult
from src.models.user_models import PlayerSimulationState
from src.services import analysis_session_timeline_service as service

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
AT = START + timedelta(minutes=2)
END = START + timedelta(minutes=10)


@pytest.fixture
def context(monkeypatch):
    state = PlayerSimulationState(3, [], {3: 1}, 100, 920, 500, 20, 0, 1)
    result = StageSessionGenerationResult(
        stage_attempt_records=[dict(session_id=7, attempted_at=AT, ended_at=AT,
                                    result="loss", stamina_spent=20)],
        updated_player_state=state, party_power_snapshots=[{1: 300, 2: 300, 3: 300}],
        growth_retry_records=[dict(character_id=1, growth_type="character_level", power_delta=20,
                                  gold_cost=1000, growth_material_cost=30, occurred_at=AT)],
        updated_power_contribution_by_character_id={1: 320, 2: 300, 3: 300},
        updated_breakthrough_level_by_character_id={1: 0, 2: 0, 3: 0},
        stage_reward_records=[dict(attempt_index=0, reward_gold=100, reward_growth_material=10, occurred_at=AT)],
    )
    saved = SavedStageSessionRecords(PreparedStageSession(42, 7, result, [1, 2, 3], {1: 11, 2: 12, 3: 13}), [901], None)
    payment = PreparedPaymentRecord(42, 7, AT, 1, 2, 4900, "timeline-fixed-1", 100, 100000, 1200, 10)
    mission = PlannedMissionCompletion(42, AT.date(), AT, 1)
    values = {
        "fetch_analysis_session_for_timeline": (START, END, "logout"),
        "validate_timeline_storage": None, "fetch_latest_timeline_resource_times": {},
        "save_prepared_payment_with_connection": 501, "save_completed_daily_mission": (601, 701),
        "save_stage_reward_transactions": [], "save_stage_growth_retry_records": [],
        "save_stage_stamina_cost_transactions": [], "update_player_progress_state": None,
        "fetch_timeline_stage_totals": {name: getattr(state, name) for name in (
            "current_stage_id", "account_exp_total", "account_level", "user_power",
            "current_gold", "current_growth_material", "current_stamina")},
        "fetch_user_character_state": ({1: 0, 2: 0, 3: 0}, {1: 320, 2: 300, 3: 300}, {}, {}),
    }
    mocks, pipeline = {}, Mock()
    for name, value in values.items():
        mocks[name] = Mock(return_value=value)
        monkeypatch.setattr(service, name, mocks[name])
        pipeline.attach_mock(mocks[name], name)
    connection = Mock(spec=Connection)
    yield SimpleNamespace(connection=connection, saved=saved, payment=payment, mission=mission,
                          mocks=mocks, pipeline=pipeline)
    assert connection.mock_calls == []


def save(context, payments=None, missions=None):
    return service.save_analysis_session_timeline_with_connection(
        context.connection, context.saved,
        [context.payment] if payments is None else payments,
        [context.mission] if missions is None else missions,
    )


def test_same_time_priority_ids_original_models_and_no_rng(context):
    before = deepcopy((context.saved, context.payment, context.mission))
    rng = random.Random(42)
    rng_before = rng.getstate()
    result = save(context)
    order = [entry[0] for entry in context.pipeline.mock_calls]
    assert order[3:8] == ["save_prepared_payment_with_connection", "save_stage_reward_transactions",
                          "save_completed_daily_mission", "save_stage_growth_retry_records",
                          "save_stage_stamina_cost_transactions"]
    assert order.count("update_player_progress_state") == 1
    assert result.stage_records is context.saved
    assert result.payments[0].prepared is context.payment and result.payments[0].payment_id == 501
    assert result.missions[0].planned is context.mission
    assert (result.missions[0].daily_mission_event_id, result.missions[0].resource_transaction_id) == (601, 701)
    assert result.cancelled_payments == ()
    assert context.mocks["save_stage_reward_transactions"].call_args.kwargs["stage_attempt_ids"] is context.saved.stage_attempt_ids
    assert rng.getstate() == rng_before
    assert (context.saved, context.payment, context.mission) == before
    assert all(entry.kwargs.get("connection", context.connection) is context.connection
               for entry in context.pipeline.mock_calls)


def test_event_time_overrides_priority_and_payment_ties_keep_sequences(context):
    first = replace(context.payment, paid_at=AT + timedelta(seconds=1))
    second = replace(first, payment_sequence=2, provider_reference="timeline-fixed-2")
    save(context, payments=[second, first], missions=[replace(context.mission, completed_at=START)])
    writes = [entry[0] for entry in context.pipeline.mock_calls if entry[0].startswith("save_")]
    assert writes == ["save_completed_daily_mission", "save_stage_reward_transactions",
                      "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions",
                      "save_prepared_payment_with_connection", "save_prepared_payment_with_connection"]
    assert [entry.kwargs["prepared"] for entry in context.mocks["save_prepared_payment_with_connection"].call_args_list] == [first, second]


def test_crash_strict_filter_preserves_cancelled_models_and_sequences(context):
    result = context.saved.prepared.result
    result.crash_attempt_index = 0
    result.stage_attempt_records[0]["result"] = "interrupted"
    result.stage_reward_records.clear()
    result.growth_retry_records.clear()
    context.saved = replace(context.saved, crash_event_id=801)
    context.mocks["fetch_analysis_session_for_timeline"].return_value = (START, AT, "crash")
    before = replace(context.payment, paid_at=AT - timedelta(microseconds=1))
    after = replace(context.payment, paid_at=AT + timedelta(microseconds=1), payment_sequence=3, provider_reference="after")
    exact = replace(context.payment, payment_sequence=2, provider_reference="exact")
    saved = save(context, payments=[before, exact, after], missions=[])
    assert [entry.prepared for entry in saved.payments] == [before]
    assert saved.cancelled_payments == (exact, after)
    assert [entry.payment_sequence for entry in saved.cancelled_payments] == [2, 3]


@pytest.mark.parametrize("which", ["payment_user", "payment_session", "payment_before", "payment_naive",
                                   "mission_user", "mission_date", "mission_end", "mission_reward",
                                   "duplicate_payment", "duplicate_mission", "bad_ids"])
def test_invalid_context_or_plans_do_not_write_economic_events(context, which):
    payments, missions = [context.payment], [context.mission]
    if which == "payment_user": payments = [replace(context.payment, user_id=99)]
    elif which == "payment_session": payments = [replace(context.payment, session_id=99)]
    elif which == "payment_before": payments = [replace(context.payment, paid_at=START - timedelta(seconds=1))]
    elif which == "payment_naive": payments = [replace(context.payment, paid_at=AT.replace(tzinfo=None))]
    elif which == "mission_user": missions = [replace(context.mission, user_id=99)]
    elif which == "mission_date": missions = [replace(context.mission, mission_date=AT.date() - timedelta(days=1))]
    elif which == "mission_end": missions = [replace(context.mission, completed_at=END)]
    elif which == "mission_reward": missions = [replace(context.mission, reward_ticket=0)]
    elif which == "duplicate_payment": payments *= 2
    elif which == "duplicate_mission": missions *= 2
    else: context.saved = replace(context.saved, stage_attempt_ids=[])
    with pytest.raises(ValueError):
        save(context, payments, missions)
    assert not any(entry[0].startswith("save_") or entry[0] == "update_player_progress_state"
                   for entry in context.pipeline.mock_calls)


@pytest.mark.parametrize("resource", ["gold", "growth_material", "stamina", "gacha_ticket"])
def test_backdated_stage_or_mission_is_rejected_before_all_writes(context, resource):
    context.mocks["fetch_latest_timeline_resource_times"].return_value = {resource: END}
    with pytest.raises(ValueError, match="precedes an already saved"):
        save(context)
    assert not any(entry[0].startswith("save_") for entry in context.pipeline.mock_calls)


@pytest.mark.parametrize("participant", ["save_stage_reward_transactions", "save_prepared_payment_with_connection",
                                        "save_completed_daily_mission", "save_stage_growth_retry_records",
                                        "save_stage_stamina_cost_transactions", "update_player_progress_state"])
def test_save_errors_are_propagated_for_outer_rollback(context, participant):
    error = RuntimeError("timeline failed")
    context.mocks[participant].side_effect = error
    with pytest.raises(RuntimeError) as caught:
        save(context)
    assert caught.value is error


@pytest.mark.parametrize("kind", ["balance", "power", "character"])
def test_final_state_mismatch_is_not_silently_overwritten(context, kind):
    if kind == "balance": context.mocks["fetch_timeline_stage_totals"].return_value["current_gold"] += 1
    elif kind == "power": context.mocks["fetch_timeline_stage_totals"].return_value["user_power"] += 1
    else: context.mocks["fetch_user_character_state"].return_value[1][1] += 1
    with pytest.raises(ValueError, match="final"):
        save(context)
