"""Pure collection retains input order/aliases and the public SQL boundary."""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta, timezone
import inspect
import random
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection, Engine

from src.models.analysis_session_timeline_models import PlannedMissionCompletion
from src.services import analysis_session_timeline_service as service
from test_analysis_session_timeline_service import AT, END, START, context, save


def collect(context, payments=None, missions=None, started_at=START, ended_at=END, end_reason="logout"):
    return service._collect_analysis_session_timeline_events(
        context.saved, started_at, ended_at, end_reason,
        [context.payment] if payments is None else payments,
        [context.mission] if missions is None else missions,
    )


def empty_saved(context):
    result = replace(context.saved.prepared.result, stage_attempt_records=[], party_power_snapshots=[],
                     stage_reward_records=[], growth_retry_records=[], crash_attempt_index=None)
    return replace(context.saved, prepared=replace(context.saved.prepared, result=result),
                   stage_attempt_ids=[], crash_event_id=None)


def test_collects_all_five_event_kinds_original_payloads_and_validation_aggregates(context):
    before = deepcopy((context.saved, context.payment, context.mission))
    plan = collect(context)
    result = context.saved.prepared.result

    # Collection order is intentionally distinct from the caller's execution sort.
    assert [(at, priority, order, kind) for at, priority, order, kind, _ in plan.events] == [
        (AT, 4, 0, "stamina"), (AT, 1, 0, "reward"), (AT, 3, 0, "growth"),
        (AT, 0, 1, "payment"), (AT, 2, 0, "mission"),
    ]
    assert plan.events[0][4] == 0
    assert plan.events[1][4] is result.stage_reward_records[0]
    assert plan.events[2][4] is result.growth_retry_records[0]
    assert plan.events[3][4] is context.payment
    assert plan.events[4][4] is context.mission
    assert list(plan.earliest_by_resource) == ["stamina", "gold", "growth_material", "diamond", "gacha_ticket"]
    assert plan.earliest_by_resource == {resource: AT for resource in
                                        ("stamina", "gold", "growth_material", "diamond", "gacha_ticket")}
    assert plan.mission_dates == [AT.date()] and plan.cancelled_payments == []
    assert (context.saved, context.payment, context.mission) == before


def test_existing_sort_keeps_kind_priority_payment_sequence_and_source_order(context):
    result = context.saved.prepared.result
    result.stage_reward_records.append(dict(result.stage_reward_records[0], attempt_index=1))
    result.growth_retry_records.append(dict(result.growth_retry_records[0], character_id=2))
    payments = [replace(context.payment, payment_sequence=sequence, provider_reference=f"p-{sequence}")
                for sequence in (3, 1, 2)]
    plan = collect(context, payments)
    original = list(plan.events)
    ordered = sorted(plan.events, key=lambda item: item[:3])

    assert [item[3] for item in ordered] == ["payment"] * 3 + ["reward"] * 2 + ["mission"] + ["growth"] * 2 + ["stamina"]
    assert [item[4] for item in ordered[:3]] == [payments[1], payments[2], payments[0]]
    assert ordered[3][4] is result.stage_reward_records[0]
    assert ordered[4][4] is result.stage_reward_records[1]
    assert ordered[6][4] is result.growth_retry_records[0]
    assert ordered[7][4] is result.growth_retry_records[1]
    assert plan.events == original  # The helper itself never sorts.


def test_occurrence_time_precedes_priority_and_earliest_resources_use_nonzero_events(context):
    earlier = replace(context.payment, paid_at=START, grant_diamonds=0, grant_gold=0)
    later = replace(context.mission, completed_at=AT + timedelta(seconds=1))
    plan = collect(context, [earlier], [later])

    assert plan.earliest_by_resource == dict(stamina=AT, gold=AT, growth_material=START, gacha_ticket=START)
    ordered = sorted(plan.events, key=lambda item: item[:3])
    assert [item[3] for item in ordered] == ["payment", "reward", "growth", "stamina", "mission"]


def test_zero_amounts_still_collect_events_but_do_not_add_resource_query_targets(context):
    result = context.saved.prepared.result
    result.stage_attempt_records[0]["stamina_spent"] = 0
    result.stage_reward_records[0].update(reward_gold=0, reward_growth_material=0)
    result.growth_retry_records[0].update(gold_cost=0, growth_material_cost=0)
    payment = replace(context.payment, grant_diamonds=0, grant_gold=0, grant_material=0, grant_tickets=0)
    plan = collect(context, [payment], [])

    assert len(plan.events) == 4 and plan.earliest_by_resource == {}


@pytest.mark.parametrize("reason,offset,included", [
    ("logout", -1, True), ("logout", 0, True), ("logout", 1, False),
    ("crash", -1, True), ("crash", 0, False), ("crash", 1, False),
])
def test_payment_normal_and_crash_microsecond_boundaries(context, reason, offset, included):
    if reason == "crash":
        result = context.saved.prepared.result
        result.crash_attempt_index = 0
        result.stage_attempt_records[0].update(ended_at=END, result="interrupted", stamina_spent=0)
        result.stage_reward_records.clear()
        result.growth_retry_records.clear()
        context.saved = replace(context.saved, crash_event_id=801)
    payment = replace(context.payment, paid_at=END + timedelta(microseconds=offset))
    plan = collect(context, [payment], [], end_reason=reason)
    actual = [item[4] for item in plan.events if item[3] == "payment"]

    assert actual == ([payment] if included else [])
    assert plan.cancelled_payments == ([] if included else [payment])
    if included:
        assert actual[0] is payment
    else:
        assert plan.cancelled_payments[0] is payment and "diamond" not in plan.earliest_by_resource


def test_cancelled_payments_preserve_input_order_and_are_validated_before_cancellation(context):
    after = replace(context.payment, paid_at=END + timedelta(seconds=2), payment_sequence=3, provider_reference="after")
    exact = replace(context.payment, paid_at=END, payment_sequence=2, provider_reference="exact")
    plan = collect(context, [after, context.payment, exact], [], end_reason="crash")

    assert plan.cancelled_payments[0] is after and plan.cancelled_payments[1] is exact
    with pytest.raises(ValueError, match="positive integer"):
        collect(context, [replace(after, payment_sequence=False)], [], end_reason="crash")
    with pytest.raises(ValueError, match="duplicate timeline Payment"):
        collect(context, [after, after], [], end_reason="crash")


@pytest.mark.parametrize("offset", [0, 1])
def test_mission_start_is_inclusive_and_valid_before_end(context, offset):
    completed = replace(context.mission, completed_at=START if offset == 0 else END - timedelta(microseconds=1))
    plan = collect(context, [], [completed])

    assert plan.events[-1][4] is completed and plan.mission_dates == [completed.mission_date]


def test_cross_midnight_mission_date_is_checked_in_kst_not_input_timezone(context):
    context.saved = empty_saved(context)
    start = START.replace(hour=23, minute=55)
    end = start + timedelta(minutes=20)
    at = (start + timedelta(minutes=10)).astimezone(timezone.utc)
    day = (start + timedelta(minutes=10)).date()
    mission = PlannedMissionCompletion(42, day, at, 1)

    plan = collect(context, [], [mission], start, end)
    assert plan.mission_dates == [day] and plan.events[0][4] is mission
    with pytest.raises(ValueError, match="invalid timeline Mission date or reward"):
        collect(context, [], [replace(mission, mission_date=at.date())], start, end)


def test_empty_plan_has_independent_collections_without_new_defaults(context):
    context.saved = empty_saved(context)
    first, second = collect(context, [], []), collect(context, [], [])

    for field in ("events", "earliest_by_resource", "cancelled_payments", "mission_dates"):
        assert not getattr(first, field)
        assert getattr(first, field) is not getattr(second, field)


INVALID_CASES = [
    ("attempt-session", "timeline Stage attempt belongs to another session"),
    ("attempt-naive", "timeline times must be timezone-aware datetimes"),
    ("attempt-end-naive", "timeline times must be timezone-aware datetimes"),
    ("attempt-reversed", "timeline Stage attempt ends outside actual session"),
    ("attempt-after", "timeline Stage attempt ends outside actual session"),
    ("attempt-before", "timeline event falls outside actual session"),
    ("reward-after", "timeline event falls outside actual session"),
    ("growth-naive", "timeline times must be timezone-aware datetimes"),
    ("payment-user", "timeline Payment user/session does not match"),
    ("payment-session", "timeline Payment user/session does not match"),
    ("payment-before", "timeline Payment precedes session start"),
    ("payment-naive", "timeline times must be timezone-aware datetimes"),
    ("payment-not-time", "timeline times must be timezone-aware datetimes"),
    ("sequence-bool", "timeline Payment sequence must be a positive integer"),
    ("sequence-zero", "timeline Payment sequence must be a positive integer"),
    ("sequence-text", "timeline Payment sequence must be a positive integer"),
    ("duplicate-reference", "duplicate timeline Payment reference or sequence"),
    ("duplicate-sequence", "duplicate timeline Payment reference or sequence"),
    ("mission-naive", "timeline times must be timezone-aware datetimes"),
    ("mission-user", "timeline Mission user/time does not match actual session"),
    ("mission-end", "timeline Mission user/time does not match actual session"),
    ("mission-before", "timeline Mission user/time does not match actual session"),
    ("mission-date", "invalid timeline Mission date or reward"),
    ("mission-date-datetime", "invalid timeline Mission date or reward"),
    ("mission-date-text", "invalid timeline Mission date or reward"),
    ("mission-zero", "invalid timeline Mission date or reward"),
    ("mission-bool", "invalid timeline Mission date or reward"),
    ("mission-float", "invalid timeline Mission date or reward"),
    ("mission-duplicate", "duplicate timeline Mission date"),
]


@pytest.mark.parametrize("invalid,message", INVALID_CASES)
def test_original_validation_errors_and_messages_are_preserved(context, invalid, message):
    payments, missions = [context.payment], [context.mission]
    attempt = context.saved.prepared.result.stage_attempt_records[0]
    if invalid.startswith("attempt-"):
        changes = {
            "attempt-session": dict(session_id=99), "attempt-naive": dict(attempted_at=AT.replace(tzinfo=None)),
            "attempt-end-naive": dict(ended_at=AT.replace(tzinfo=None)),
            "attempt-reversed": dict(ended_at=AT - timedelta(seconds=1)),
            "attempt-after": dict(ended_at=END + timedelta(seconds=1)),
            "attempt-before": dict(attempted_at=START - timedelta(seconds=1)),
        }
        attempt.update(changes[invalid])
    elif invalid == "reward-after":
        context.saved.prepared.result.stage_reward_records[0]["occurred_at"] = END + timedelta(seconds=1)
    elif invalid == "growth-naive":
        context.saved.prepared.result.growth_retry_records[0]["occurred_at"] = AT.replace(tzinfo=None)
    elif invalid.startswith("payment-") or invalid.startswith("sequence-"):
        changes = {
            "payment-user": dict(user_id=99), "payment-session": dict(session_id=99),
            "payment-before": dict(paid_at=START - timedelta(seconds=1)),
            "payment-naive": dict(paid_at=AT.replace(tzinfo=None)), "payment-not-time": dict(paid_at="invalid"),
            "sequence-bool": dict(payment_sequence=True), "sequence-zero": dict(payment_sequence=0),
            "sequence-text": dict(payment_sequence="1"),
        }
        payments = [replace(context.payment, **changes[invalid])]
    elif invalid.startswith("duplicate-"):
        payments.append(replace(context.payment, **(
            dict(payment_sequence=2) if invalid == "duplicate-reference" else dict(provider_reference="other"))))
    elif invalid == "mission-duplicate":
        missions *= 2
    else:
        changes = {
            "mission-naive": dict(completed_at=AT.replace(tzinfo=None)), "mission-user": dict(user_id=99),
            "mission-end": dict(completed_at=END), "mission-before": dict(completed_at=START - timedelta(seconds=1)),
            "mission-date": dict(mission_date=AT.date() - timedelta(days=1)),
            "mission-date-datetime": dict(mission_date=AT), "mission-date-text": dict(mission_date="2026-09-30"),
            "mission-zero": dict(reward_ticket=0), "mission-bool": dict(reward_ticket=True),
            "mission-float": dict(reward_ticket=1.0),
        }
        missions = [replace(context.mission, **changes[invalid])]
    before = deepcopy((context.saved, payments, missions))

    with pytest.raises(ValueError) as caught:
        collect(context, payments, missions)

    assert str(caught.value) == message
    assert (context.saved, payments, missions) == before and context.pipeline.mock_calls == []


@pytest.mark.parametrize("record_name,key", [("stage_reward_records", "reward_gold"), ("growth_retry_records", "gold_cost")])
def test_missing_payload_keys_keep_keyerror_and_collection_order(context, record_name, key):
    del getattr(context.saved.prepared.result, record_name)[0][key]

    with pytest.raises(KeyError) as caught:
        collect(context, [replace(context.payment, user_id=99)])

    assert caught.value.args == (key,) and context.pipeline.mock_calls == []


def test_helper_does_not_use_db_random_or_public_execution_participants(context, monkeypatch):
    owned = random.Random(1729)
    owned_before, global_before = owned.getstate(), random.getstate()
    forbidden = Mock(side_effect=AssertionError("collection must not perform IO or consume RNG"))
    with monkeypatch.context() as patch:
        for name in context.mocks:
            patch.setattr(service, name, forbidden)
        for owner, names in ((Connection, ("execute", "begin", "begin_nested")), (Engine, ("connect", "begin")),
                             (random, ("Random", "random", "choice", "choices", "randint", "uniform",
                                       "randrange", "getrandbits", "seed", "setstate"))):
            for name in names:
                patch.setattr(owner, name, forbidden)
        plan = collect(context)

    assert len(plan.events) == 5 and forbidden.call_count == 0
    assert owned.getstate() == owned_before and random.getstate() == global_before


def test_public_path_keeps_collection_between_session_validation_and_db_preflight(context, monkeypatch):
    original = service._collect_analysis_session_timeline_events
    collector = Mock(wraps=original)
    context.pipeline.attach_mock(collector, "collect")
    monkeypatch.setattr(service, "_collect_analysis_session_timeline_events", collector)

    returned = save(context)

    assert [call[0] for call in context.pipeline.mock_calls] == [
        "fetch_analysis_session_for_timeline", "collect", "validate_timeline_storage",
        "fetch_latest_timeline_resource_times", "save_prepared_payment_with_connection",
        "save_stage_reward_transactions", "save_completed_daily_mission", "save_stage_growth_retry_records",
        "save_stage_stamina_cost_transactions", "update_player_progress_state", "fetch_timeline_stage_totals",
        "fetch_user_character_state",
    ]
    assert collector.call_count == 1 and returned.stage_records is context.saved
    assert collector.call_args.kwargs["stage_records"] is context.saved
    assert collector.call_args.kwargs["prepared_payments"][0] is context.payment


@pytest.mark.parametrize("failure", ["ids", "fetch", "session-time", "crash-link", "collection", "storage", "latest"])
def test_python_db_error_precedence_and_unsorted_preflight_boundary(context, monkeypatch, failure):
    original = service._collect_analysis_session_timeline_events
    captured = []

    def collect_and_capture(*args, **kwargs):
        plan = original(*args, **kwargs)
        captured.append(plan)
        return plan

    collector = Mock(side_effect=collect_and_capture)
    monkeypatch.setattr(service, "_collect_analysis_session_timeline_events", collector)
    payments = [replace(context.payment, user_id=99)] if failure in ("ids", "fetch", "session-time", "crash-link", "collection") else None
    expected_error = ValueError
    message = {
        "ids": "invalid timeline stage attempt ID mapping", "fetch": "fetch failed",
        "session-time": "timeline times must be timezone-aware datetimes",
        "crash-link": "timeline crash ID and index must be present together",
        "collection": "timeline Payment user/session does not match", "storage": "storage failed", "latest": "latest failed",
    }[failure]
    if failure == "ids":
        context.saved = replace(context.saved, stage_attempt_ids=[])
    elif failure == "fetch":
        context.mocks["fetch_analysis_session_for_timeline"].side_effect = RuntimeError(message)
        expected_error = RuntimeError
    elif failure == "session-time":
        context.mocks["fetch_analysis_session_for_timeline"].return_value = (START.replace(tzinfo=None), END, "logout")
    elif failure == "crash-link":
        context.saved = replace(context.saved, crash_event_id=801)
    elif failure in ("storage", "latest"):
        context.mocks["validate_timeline_storage" if failure == "storage" else "fetch_latest_timeline_resource_times"].side_effect = RuntimeError(message)
        expected_error = RuntimeError

    with pytest.raises(expected_error) as caught:
        save(context, payments)

    assert str(caught.value) == message
    expected_names = [] if failure == "ids" else ["fetch_analysis_session_for_timeline"]
    if failure in ("storage", "latest"):
        expected_names.append("validate_timeline_storage")
    if failure == "latest":
        expected_names.append("fetch_latest_timeline_resource_times")
    assert [call[0] for call in context.pipeline.mock_calls] == expected_names
    assert collector.call_count == int(failure in ("collection", "storage", "latest"))
    for plan in captured:
        assert [item[3] for item in plan.events] == ["stamina", "reward", "growth", "payment", "mission"]


def test_public_signature_retains_original_parameters_defaults_and_return_type():
    signature = inspect.signature(service.save_analysis_session_timeline_with_connection)

    assert list(signature.parameters) == ["connection", "stage_records", "prepared_payments", "mission_events"]
    assert signature.parameters["connection"].default is inspect.Parameter.empty
    assert signature.parameters["stage_records"].default is inspect.Parameter.empty
    assert signature.parameters["prepared_payments"].default == signature.parameters["mission_events"].default == ()
    assert signature.return_annotation is service.AnalysisSessionTimelineResult
