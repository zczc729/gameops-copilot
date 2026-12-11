"""Execution position stores mutable state without deciding event eligibility."""
from dataclasses import MISSING, fields
from datetime import datetime, timedelta, timezone
import inspect
import random
from typing import Optional, get_type_hints
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection, Engine

from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.services import data_generation_service as owner
from test_analysis_payment_observation_flow import configure, flow
from test_analysis_session_timeline_service import AT, END, START, context


POSITION = owner._AnalysisEconomicExecutionPosition
KEY = owner._AnalysisEconomicEventKey


@pytest.fixture
def key():
    session = owner._PlannedAnalysisSession(record=dict(started_at=START, ended_at=END, end_reason="logout"))
    return KEY(AT, "payment", 11, session)


def test_exact_python39_fields_defaults_and_mutable_unordered_contract():
    expected = dict(last_processed_key=Optional[KEY], known_before=Optional[datetime],
                    dispatched_completion_sequences=set[int])
    assert get_type_hints(POSITION) == expected
    assert [field.name for field in fields(POSITION)] == list(expected)
    previous, boundary, dispatched = fields(POSITION)
    assert previous.default is boundary.default is None
    assert previous.default_factory is boundary.default_factory is MISSING
    assert dispatched.default is MISSING and dispatched.default_factory is set
    assert list(inspect.signature(POSITION).parameters) == list(expected)
    assert POSITION.__dataclass_params__.frozen is False and POSITION.__dataclass_params__.order is False
    assert "__post_init__" not in POSITION.__dict__


def test_default_position_has_no_last_event_or_known_boundary_and_empty_dispatch_history():
    position = POSITION()
    assert position.last_processed_key is None and position.known_before is None
    assert position.dispatched_completion_sequences == set()


def test_explicit_initialization_keeps_original_key_datetime_and_set_references(key):
    boundary, sequences = AT + timedelta(seconds=1), {3, 7}
    position = POSITION(last_processed_key=key, known_before=boundary,
                        dispatched_completion_sequences=sequences)
    assert position.last_processed_key is key and position.last_processed_key.session_scope is key.session_scope
    assert position.known_before is boundary and position.dispatched_completion_sequences is sequences
    assert position.dispatched_completion_sequences == {3, 7}


@pytest.mark.parametrize("offset", [None, -1, 1], ids=["clear-key", "earlier-key", "later-key"])
def test_last_key_can_be_manually_replaced_without_validation_or_other_state_changes(key, offset):
    boundary, sequences = AT + timedelta(minutes=5), {7}
    position = POSITION(key, boundary, sequences)
    replacement = None if offset is None else KEY(AT + timedelta(microseconds=offset), "reward", 0, key.session_scope)
    position.last_processed_key = replacement
    assert position.last_processed_key is replacement
    assert position.known_before is boundary and position.dispatched_completion_sequences is sequences
    assert sequences == {7} and key.occurred_at is AT and key.event_kind == "payment"


@pytest.mark.parametrize("offset", [None, -1, 0, 1], ids=["unknown", "before-last", "same-time", "after-last"])
def test_known_before_and_last_processed_time_remain_independent_in_both_directions(key, offset):
    position = POSITION(last_processed_key=key)
    boundary = None if offset is None else AT + timedelta(microseconds=offset)
    position.known_before = boundary
    assert position.last_processed_key is key and position.known_before is boundary
    replacement = KEY(AT + timedelta(days=1), "stamina", 0, key.session_scope)
    position.last_processed_key = replacement
    assert position.known_before is boundary and position.dispatched_completion_sequences == set()
    position.known_before = None
    assert position.last_processed_key is replacement and position.known_before is None


@pytest.mark.parametrize("zone", [timezone.utc, START.tzinfo, timezone(timedelta(hours=-3, minutes=-30))],
                         ids=["utc", "kst", "negative-fractional-offset"])
def test_aware_boundary_preserves_exact_datetime_reference_and_timezone(key, zone):
    boundary = AT.astimezone(zone)
    before = boundary.isoformat(), boundary.fold, boundary.utcoffset()
    position = POSITION(key, boundary)
    assert position.last_processed_key is key and position.last_processed_key.occurred_at is AT
    assert position.known_before is boundary and position.known_before.tzinfo is zone
    assert (boundary.isoformat(), boundary.fold, boundary.utcoffset()) == before


def test_default_user_positions_never_share_sets_or_manual_execution_state(key):
    first, second = POSITION(), POSITION()
    assert first.dispatched_completion_sequences is not second.dispatched_completion_sequences
    first.last_processed_key, first.known_before = key, AT
    first.dispatched_completion_sequences.add(7)
    assert second.last_processed_key is None and second.known_before is None
    assert second.dispatched_completion_sequences == set()
    second.dispatched_completion_sequences.add(8)
    assert first.dispatched_completion_sequences == {7}


def test_positions_can_share_a_frozen_key_without_sharing_mutable_execution_state(key):
    first, second = POSITION(last_processed_key=key), POSITION(last_processed_key=key)
    assert first.last_processed_key is second.last_processed_key is key
    first.last_processed_key = None
    first.known_before = AT
    first.dispatched_completion_sequences.add(7)
    assert second.last_processed_key is key and second.known_before is None
    assert second.dispatched_completion_sequences == set()
    assert KEY.__dataclass_params__.frozen is True and KEY.__dataclass_params__.order is False


def test_plan_sequence_set_represents_only_manual_addition_lookup_duplicates_and_removal(key):
    request = PreparedRefundRequest(42, 501, "payment_error", "payment_error", 1200, AT, "approved", AT + timedelta(hours=1))
    plan = PlannedAnalysisRefund(request, plan_sequence=7, refund_id=601)
    position = POSITION()
    history = position.dispatched_completion_sequences
    position.last_processed_key = KEY(request.completion_candidate_at, "refund_completion", plan.plan_sequence, key.session_scope)
    position.known_before = request.completion_candidate_at
    assert history == set()  # Updating the key or boundary does not consume a candidate.
    history.add(plan.plan_sequence)
    history.add(plan.plan_sequence)
    assert position.dispatched_completion_sequences == {7} and 7 in history
    assert request.payment_id not in history and plan.refund_id not in history
    history.update({7, 8})
    assert history == {7, 8}
    history.remove(8)
    assert position.dispatched_completion_sequences is history and history == {7}
    assert plan.completion_attempted is False and plan.completion_succeeded is None


def test_user_position_survives_next_session_and_date_without_automatic_reset(key):
    boundary = END
    position = POSITION(key, boundary, {7})
    history = position.dispatched_completion_sequences
    next_start = START + timedelta(days=1)
    next_session = owner._PlannedAnalysisSession(record=dict(started_at=next_start,
        ended_at=next_start + timedelta(minutes=30), end_reason="logout"))
    next_key = KEY(next_start, "payment", 12, next_session)
    position.last_processed_key = next_key
    assert position.last_processed_key is next_key and next_key.session_scope is next_session
    assert next_session is not key.session_scope and key.session_scope.record["started_at"] is START
    assert position.known_before is boundary and position.dispatched_completion_sequences is history
    assert history == {7}  # A user position spans Sessions; Session change is not a reset policy.


@pytest.mark.parametrize("populated", [False, True], ids=["defaults", "explicit-values"])
def test_construction_has_no_key_comparison_validation_db_rng_or_execution(key, monkeypatch, populated):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    boundary, sequences = AT + timedelta(seconds=1), {7}
    forbidden = Mock(side_effect=AssertionError("execution position creation must only store state"))
    with monkeypatch.context() as patch:
        patch.setattr(owner, "engine", forbidden)
        for name in ("__lt__", "__le__", "__gt__", "__ge__", "__eq__"):
            patch.setattr(KEY, name, forbidden)
        for target, names in (
            (Connection, ("execute", "begin", "begin_nested")), (Engine, ("connect", "begin")),
            (random, ("Random", "random", "choice", "choices", "randint", "uniform", "randrange", "getrandbits", "seed", "getstate", "setstate")),
            (owner, ("_AnalysisEconomicEventKey", "_validate_analysis_refund_completion_position",
                     "_save_analysis_session_events", "_run_daily_analysis_sessions", "_observe_saved_analysis_payment",
                     "_complete_analysis_refund_if_due", "complete_refund_with_connection", "_run_due_analysis_refund_requests",
                     "_create_analysis_timeline_cursor", "_advance_analysis_timeline_once", "_finalize_analysis_timeline")),
        ):
            for name in names: patch.setattr(target, name, forbidden)
        position = POSITION(key, boundary, sequences) if populated else POSITION()
    assert forbidden.mock_calls == []
    assert position.last_processed_key is (key if populated else None)
    assert position.known_before is (boundary if populated else None)
    assert position.dispatched_completion_sequences == ({7} if populated else set())
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_owner_execution_keeps_original_flow_without_constructing_or_using_positions(flow, monkeypatch):
    setup = flow
    configure(setup, "payment_error", "required")
    key = KEY(AT, "payment", 11, setup.session)
    boundary = AT + timedelta(seconds=1)
    position = POSITION(key, boundary, {7})
    history = position.dispatched_completion_sequences
    forbidden = Mock(side_effect=AssertionError("position model must not be connected to owner execution"))
    monkeypatch.setattr(owner, "_AnalysisEconomicExecutionPosition", forbidden)
    owner._save_analysis_session_events(setup.context, setup.state, setup.session, setup.records.prepared.result)
    forbidden.assert_not_called()
    assert position.last_processed_key is key and position.known_before is boundary
    assert position.dispatched_completion_sequences is history and history == {7}
    assert setup.state.actual_payment_count == 1 and len(setup.state.refund_plans) == 1
    assert setup.state.required_refund_id is None
    assert setup.session.stage_records is None and setup.session.prepared_payments == ()
    writes = [entry[0] for entry in setup.base.pipeline.mock_calls if entry[0].startswith("save_")]
    assert writes == ["save_prepared_payment_with_connection", "save_stage_reward_transactions",
                      "save_completed_daily_mission", "save_stage_growth_retry_records", "save_stage_stamina_cost_transactions"]
