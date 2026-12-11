"""온라인 잠정 계획의 상한/범위/취소/RNG 계약. DB와 오케스트레이터는 변경하지 않는다."""

import random
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest

from src.generation_config import GAME_TIMEZONE
from src.generators.payment_generator import (
    determine_session_payment_count,
    filter_payment_times_after_session_end,
    generate_payment_times_for_session,
)

START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
END = START + timedelta(hours=1)
DAY = START.date()
TIMING = (START, END, 101)


def policy(**overrides):
    values = dict(payer_profile="middle", remaining_payment_count=7, payment_probability=0.5,
                  payment_count_weights={1: 0.8, 3: 0.2})
    values.update(overrides)
    return values


def session(**overrides):
    values = dict(session_timing=TIMING, analysis_start_date=DAY, analysis_end_date=DAY)
    values.update(overrides)
    return values


@pytest.mark.parametrize("overrides", [
    {"payer_profile": "non_payer"}, {"payer_profile": "non_payer", "remaining_payment_count": None},
    {"remaining_payment_count": None}, {"remaining_payment_count": 0}, {"payment_probability": 0},
])
def test_no_payment_conditions_do_not_consume_rng(overrides):
    rng = Mock(spec=random.Random)
    assert determine_session_payment_count(**policy(**overrides), rng=rng) == 0
    assert generate_payment_times_for_session(**policy(**overrides), **session(), rng=rng) == []
    assert rng.mock_calls == []


def test_session_with_negative_payment_decision_consumes_only_one_random():
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0.5  # Equality is a negative decision.
    assert generate_payment_times_for_session(**policy(), **session(), rng=rng) == []
    assert rng.mock_calls == [call.random()]


@pytest.mark.parametrize("remaining,selected,expected", [(1, 7, 1), (2, 7, 2), (7, 1, 1), (7, 7, 7)])
def test_conditional_batch_is_clipped_without_redraw(remaining, selected, expected):
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0
    rng.choices.return_value = [selected]
    assert determine_session_payment_count("high", remaining, 1, {7: 3, 1: 1, 2: 0}, rng) == expected
    assert rng.mock_calls == [call.random(), call.choices(population=[1, 2, 7], weights=[1.0, 0.0, 3.0], k=1)]


def test_multiple_payments_use_existing_uniform_range_and_keep_session_id():
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0
    rng.choices.return_value = [3]
    rng.uniform.side_effect = [3600, 0, 1800]
    result = generate_payment_times_for_session(**policy(payment_probability=1), **session(), rng=rng)
    assert result == [(START, 101), (START + timedelta(minutes=30), 101), (END, 101)]
    assert rng.uniform.call_args_list == [call(0, 3600.0)] * 3
    rng.choice.assert_not_called()  # The current Session is already known.
    assert rng.random.call_count == rng.choices.call_count == 1


@pytest.mark.parametrize("timing", [
    (START, END, None),
    (START - timedelta(days=1), END - timedelta(days=1), 101),
    (START + timedelta(days=1), END + timedelta(days=1), 101),
    (datetime(2026, 9, 30, 15, 5, tzinfo=timezone.utc), datetime(2026, 9, 30, 16, tzinfo=timezone.utc), 101),
])
def test_uninserted_or_kst_outside_period_session_has_no_opportunity(timing):
    rng = Mock(spec=random.Random)
    assert generate_payment_times_for_session(**policy(), **session(session_timing=timing), rng=rng) == []
    assert rng.mock_calls == []


def test_midnight_payment_is_discarded_without_clamping_or_redrawing():
    start = START.replace(hour=23, minute=50)
    end = start + timedelta(minutes=20)
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0
    rng.choices.return_value = [3]
    rng.uniform.side_effect = [0, 600, 1200]
    result = generate_payment_times_for_session(**policy(), **session(session_timing=(start, end, 101)), rng=rng)
    assert result == [(start, 101)]
    assert rng.uniform.call_count == 3
    assert rng.choices.call_count == 1


@pytest.mark.parametrize("overrides", [
    {"payer_profile": "unknown"}, {"payer_profile": None}, {"payer_profile": []},
    {"remaining_payment_count": -1}, {"remaining_payment_count": True}, {"remaining_payment_count": 1.5},
    {"payment_probability": -0.1}, {"payment_probability": 1.1},
    {"payment_probability": float("nan")}, {"payment_probability": float("inf")},
    {"payment_probability": True}, {"payment_probability": "0.5"},
    {"payment_count_weights": {}}, {"payment_count_weights": []},
    {"payment_count_weights": {0: 1}}, {"payment_count_weights": {-1: 1}},
    {"payment_count_weights": {True: 1}}, {"payment_count_weights": {1.0: 1}},
    {"payment_count_weights": {"1": 1}}, {"payment_count_weights": {1: -1}},
    {"payment_count_weights": {1: float("nan")}}, {"payment_count_weights": {1: float("inf")}},
    {"payment_count_weights": {1: True}}, {"payment_count_weights": {1: "one"}},
    {"payment_count_weights": {1: 0, 2: 0}}, {"payment_count_weights": {1: 10 ** 1000}},
    {"payment_count_weights": {1: 1e308, 2: 1e308}},
])
def test_invalid_policy_rejected_before_rng_in_both_entry_points(overrides):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError):
        determine_session_payment_count(**policy(**overrides), rng=rng)
    with pytest.raises(ValueError):
        generate_payment_times_for_session(**policy(**overrides), **session(), rng=rng)
    assert rng.mock_calls == []


@pytest.mark.parametrize("overrides", [
    {"session_timing": (START, END)}, {"session_timing": (START.replace(tzinfo=None), END, 101)},
    {"session_timing": (START, END.replace(tzinfo=None), 101)},
    {"session_timing": (START, START, 101)}, {"session_timing": (END, START, 101)},
    {"session_timing": (START, END, 0)}, {"session_timing": (START, END, -1)},
    {"session_timing": (START, END, True)}, {"session_timing": (START, END, "101")},
    {"analysis_start_date": "2026-09-30"}, {"analysis_start_date": START},
    {"analysis_end_date": DAY - timedelta(days=1)},
])
def test_invalid_session_or_period_rejected_before_rng(overrides):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError):
        generate_payment_times_for_session(**policy(), **session(**overrides), rng=rng)
    assert rng.mock_calls == []


@pytest.mark.parametrize("include_end,expected_minutes", [(False, [0, 10]), (True, [0, 10, 30, 30])])
def test_crash_filter_uses_explicit_end_boundary_and_preserves_inputs(include_end, expected_minutes):
    plan = [(START + timedelta(minutes=minute), 101) for minute in (0, 10, 30, 30, 59, 60)]
    before = deepcopy(plan)
    rng = random.Random(1729)
    state = rng.getstate()
    kept = filter_payment_times_after_session_end(plan, TIMING, START + timedelta(minutes=30), include_end)
    assert kept == [(START + timedelta(minutes=minute), 101) for minute in expected_minutes]
    assert kept is not plan and all(item is original for item, original in zip(kept, plan))
    assert plan == before and rng.getstate() == state


@pytest.mark.parametrize("actual", [START, START - timedelta(seconds=1), END + timedelta(seconds=1), END.replace(tzinfo=None), None])
def test_crash_filter_rejects_invalid_actual_end(actual):
    with pytest.raises(ValueError):
        filter_payment_times_after_session_end([], TIMING, actual, False)


@pytest.mark.parametrize("plan", [
    None,
    [(START, 102)], [(START, True)], [(START.replace(tzinfo=None), 101)],
    [(START - timedelta(seconds=1), 101)], [(END + timedelta(seconds=1), 101)], [(START,)],
])
def test_crash_filter_rejects_mismatched_or_out_of_planned_range(plan):
    with pytest.raises(ValueError):
        filter_payment_times_after_session_end(plan, TIMING, END, False)


@pytest.mark.parametrize("include_end", [None, 0, 1, "include"])
def test_crash_filter_requires_explicit_boolean_policy(include_end):
    with pytest.raises(ValueError):
        filter_payment_times_after_session_end([], TIMING, END, include_end)


def test_reproducibility_mapping_order_and_input_immutability():
    inputs = policy(payment_count_weights={3: 0.2, 1: 0.8})
    before = deepcopy(inputs)
    left_rng = random.Random(1729)
    right_rng = random.Random(1729)
    left = [generate_payment_times_for_session(**inputs, **session(), rng=left_rng) for _ in range(30)]
    right = [generate_payment_times_for_session(**policy(), **session(), rng=right_rng) for _ in range(30)]
    assert left == right and left_rng.getstate() == right_rng.getstate()
    assert inputs == before
    assert all(START <= at <= END and sid == 101 for batch in left for at, sid in batch)


def test_successes_alone_consume_quota_and_reconnection_can_make_new_plan():
    remaining = 3
    rng = Mock(spec=random.Random)
    rng.random.return_value = 0
    rng.choices.return_value = [3]
    rng.uniform.side_effect = [600, 2400, 3000, 0, 600]
    first = generate_payment_times_for_session(**policy(remaining_payment_count=remaining), **session(), rng=rng)
    kept = filter_payment_times_after_session_end(first, TIMING, START + timedelta(minutes=20), False)
    assert len(first) == 3 and len(kept) == 1
    remaining -= len(kept)  # Two cancelled plans never count as successful payments.
    reconnect = (START + timedelta(minutes=21), END + timedelta(minutes=21), 102)
    second = generate_payment_times_for_session(**policy(remaining_payment_count=remaining),
                                               **session(session_timing=reconnect), rng=rng)
    assert len(second) == remaining == 2 and {sid for _, sid in second} == {102}
    assert len(kept) + len(second) == 3
    calls_before = list(rng.mock_calls)
    assert generate_payment_times_for_session(**policy(remaining_payment_count=0), **session(), rng=rng) == []
    assert rng.mock_calls == calls_before


def test_cancelled_plan_rng_consumption_is_never_restored():
    rng = random.Random(42)
    before = rng.getstate()
    plan = generate_payment_times_for_session(**policy(payment_probability=1, payment_count_weights={3: 1}),
                                             **session(), rng=rng)
    after_planning = rng.getstate()
    assert after_planning != before
    assert filter_payment_times_after_session_end(plan, TIMING, START + timedelta(seconds=1), False) == []
    assert rng.getstate() == after_planning


def test_normal_end_includes_original_uniform_endpoint_when_selected():
    plan = [(START, 101), (END, 101)]
    assert filter_payment_times_after_session_end(plan, TIMING, END, True) == plan
