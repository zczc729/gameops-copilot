"""The shared ledger guard preserves the old read/check/dispatch boundary."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.services import data_generation_service as owner
from test_analysis_refund_completion import completing
from test_analysis_refund_gap_completion import gap

RESOURCES = ["diamond", "gold", "growth_material", "gacha_ticket", "stamina"]


def check(g):
    return owner._check_analysis_refund_gap_ledger_safety(
        g.context.connection, g.context.user_profile.user_id,
        g.plan.prepared_request.completion_candidate_at,
        g.previous.record["ended_at"], g.next.record["started_at"], g.plan.plan_sequence,
    )


def test_safe_ledger_guard_only_reads_once_without_completion_or_memory_changes(gap):
    g = gap
    before = vars(g.state).copy(), vars(g.plan).copy()
    assert check(g) is None
    g.latest.assert_called_once_with(g.context.connection, 42, RESOURCES)
    assert [call[0] for call in g.pipeline.mock_calls] == ["latest"]
    assert (vars(g.state), vars(g.plan)) == before


@pytest.mark.parametrize("resource", RESOURCES)
@pytest.mark.parametrize("microseconds", [-1, 0, 1], ids=["strictly-before", "same-time", "future"])
def test_each_resource_is_compared_to_actual_candidate_inclusively(gap, resource, microseconds):
    g = gap
    g.latest.return_value = {resource: g.plan.prepared_request.completion_candidate_at + timedelta(microseconds=microseconds)}
    assert check(g) == (None if microseconds < 0 else "request_only_database_frontier")
    assert [call[0] for call in g.pipeline.mock_calls] == ["latest"]
    assert not g.plan.completion_attempted and g.plan.completion_succeeded is None


@pytest.mark.parametrize("case", ["no-transactions", "last-before-session-end", "last-after-session-end"])
def test_session_end_is_not_used_as_the_last_database_transaction(gap, case):
    g = gap
    candidate = g.plan.prepared_request.completion_candidate_at
    at = (g.previous.record["ended_at"] - timedelta(hours=1) if case == "last-before-session-end"
          else candidate - timedelta(microseconds=1))
    g.latest.return_value = {} if case == "no-transactions" else {"gold": at}
    assert check(g) is None
    assert [call[0] for call in g.pipeline.mock_calls] == ["latest"]


@pytest.mark.parametrize("candidate_fold,ledger_fold,expected", [
    (0, 1, "request_only_database_frontier"), (1, 0, None),
    (0, 0, "request_only_database_frontier"),
])
def test_dst_fold_and_different_offsets_use_absolute_instants(gap, candidate_fold, ledger_fold, expected):
    g = gap
    zone = ZoneInfo("America/New_York")
    candidate = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=candidate_fold)
    latest = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=ledger_fold)
    g.plan.prepared_request = replace(g.plan.prepared_request, completion_candidate_at=candidate)
    g.previous.record["ended_at"] = candidate.astimezone(timezone.utc) - timedelta(hours=1)
    g.next.record["started_at"] = candidate.astimezone(timezone.utc) + timedelta(hours=1)
    g.latest.return_value = {"gacha_ticket": latest.astimezone(timezone(timedelta(hours=5, minutes=45)))}
    assert check(g) == expected


def test_query_error_is_propagated_before_position_checks_without_recording_an_attempt(gap, monkeypatch):
    error = SQLAlchemyError("ledger query failed")
    gap.latest.side_effect = error
    validate, select = Mock(), Mock()
    monkeypatch.setattr(owner, "_validate_analysis_refund_completion_position", validate)
    monkeypatch.setattr(owner, "_select_next_analysis_economic_event", select)
    with pytest.raises(SQLAlchemyError) as caught: check(gap)
    assert caught.value is error
    validate.assert_not_called()
    select.assert_not_called()
    assert not gap.plan.completion_attempted and gap.plan.completion_succeeded is None


def test_database_frontier_still_precedes_backdating_and_selector_validation(gap, monkeypatch):
    g = gap
    candidate = g.plan.prepared_request.completion_candidate_at
    g.previous.record["ended_at"] = candidate + timedelta(microseconds=1)
    g.latest.return_value = {"gold": candidate}
    select = Mock(wraps=owner._select_next_analysis_economic_event)
    monkeypatch.setattr(owner, "_select_next_analysis_economic_event", select)
    assert check(g) == "request_only_database_frontier"
    select.assert_not_called()
    g.latest.return_value = {}
    with pytest.raises(ValueError, match="completion_candidate_at must not precede last_processed_at"):
        check(g)
    select.assert_not_called()


@pytest.mark.parametrize("offset,expected", [(-1, "request_only_unproven_position"),
                                           (0, "request_only_unproven_position"), (1, None)])
def test_existing_selector_keeps_known_before_exclusive(gap, offset, expected):
    g = gap
    g.next.record["started_at"] = g.plan.prepared_request.completion_candidate_at + timedelta(microseconds=offset)
    assert check(g) == expected


def test_query_backdating_position_key_and_selection_order_is_preserved(gap, monkeypatch):
    g = gap
    validate = Mock(wraps=owner._validate_analysis_refund_completion_position)
    position = Mock(wraps=owner._AnalysisEconomicExecutionPosition)
    key = Mock(wraps=owner._AnalysisEconomicEventKey)
    select = Mock(wraps=owner._select_next_analysis_economic_event)
    for name, mock in (("_validate_analysis_refund_completion_position", validate),
                       ("_AnalysisEconomicExecutionPosition", position),
                       ("_AnalysisEconomicEventKey", key), ("_select_next_analysis_economic_event", select)):
        monkeypatch.setattr(owner, name, mock)
        g.pipeline.attach_mock(mock, name)
    assert check(g) is None
    assert [call[0] for call in g.pipeline.mock_calls] == [
        "latest", "_validate_analysis_refund_completion_position", "_AnalysisEconomicExecutionPosition",
        "_AnalysisEconomicEventKey", "_select_next_analysis_economic_event",
        "_validate_analysis_refund_completion_position",  # Existing selector's own validation.
    ]
    assert validate.call_args_list[0].args == (g.plan.prepared_request.completion_candidate_at,
                                             g.previous.record["ended_at"])
    position.assert_called_once_with(known_before=g.next.record["started_at"])
    selected_position, timeline, completion = select.call_args.args
    assert timeline is None and selected_position.last_processed_key is None
    assert selected_position.dispatched_completion_sequences == set()
    assert completion.occurred_at is g.plan.prepared_request.completion_candidate_at
    assert completion.source_order == g.plan.plan_sequence and completion.session_scope is None


@pytest.mark.parametrize("enough,expected", [(True, "completed"), (False, "insufficient_resources")])
def test_same_day_caller_delegates_once_then_uses_existing_completion(gap, monkeypatch, enough, expected):
    g = gap
    guard = Mock(wraps=owner._check_analysis_refund_gap_ledger_safety)
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", guard)
    if not enough: g.mocks["fetch_refund_resource_balances_for_update"].return_value["gold"] = 0
    assert g.run_gap() == expected
    guard.assert_called_once_with(connection=g.context.connection, user_id=42,
        completion_candidate_at=g.plan.prepared_request.completion_candidate_at,
        previous_end=g.previous.record["ended_at"], next_start=g.next.record["started_at"],
        plan_sequence=g.plan.plan_sequence)
    assert g.plan.completion_attempted and g.plan.completion_succeeded is enough


def test_absent_candidate_never_enters_common_query_or_rng_path(gap, monkeypatch):
    guard = Mock(side_effect=AssertionError("no candidate must not perform a ledger query"))
    monkeypatch.setattr(owner, "_check_analysis_refund_gap_ledger_safety", guard)
    gap.plan.prepared_request = replace(gap.plan.prepared_request, completion_candidate_at=None)
    assert gap.run_gap() == "skipped_no_candidate"
    assert gap.pipeline.mock_calls == []
    guard.assert_not_called()
