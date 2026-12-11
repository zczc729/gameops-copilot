"""초기 캐릭터 획득의 출시 하한과 기존 RNG 계약을 검증한다."""

import hashlib
import random
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call
from zoneinfo import ZoneInfo

import pytest

from src.generators.initial_user_generator import determine_initial_character_acquired_at


START = datetime(2026, 3, 1, 10, tzinfo=ZoneInfo("Asia/Seoul"))
REFERENCE = START + timedelta(seconds=10)


# 변경 전 실제 함수에서 확보한 결과와 전체 Random.getstate()의 SHA-256이다.
@pytest.mark.parametrize("before_seconds,seed,offset,state_digest", [
    (None, 0, 6, "1e0f3cff0f8d7eb273b006fb899c120c943cab5343db1b44c1eb403bb1df0ece"),
    (None, 42, 10, "7bcc0026314efb4e5085a9d233dd8503bf5581ed3d30f8b2bdf280bc6392c8bd"),
    (None, 1729, 10, "1b93f3ce45c917d84f306b5ceee66487cf7ace236362cf4949b98da9344393a4"),
    (4, 0, 3, "1e0f3cff0f8d7eb273b006fb899c120c943cab5343db1b44c1eb403bb1df0ece"),
    (4, 42, 0, "a7f2d45690c305d3490361a875a47b5812b7a2d1bfff9c6df326162921c6cf06"),
    (4, 1729, 0, "ae9196e2290eb1c5630fb8a13b056a766cd0e2f6bfb1914dab9d689b2cbe0255"),
    (10, 0, 6, "1e0f3cff0f8d7eb273b006fb899c120c943cab5343db1b44c1eb403bb1df0ece"),
    (10, 42, 1, "a7f2d45690c305d3490361a875a47b5812b7a2d1bfff9c6df326162921c6cf06"),
    (10, 1729, 0, "ae9196e2290eb1c5630fb8a13b056a766cd0e2f6bfb1914dab9d689b2cbe0255"),
    (20, 0, 6, "1e0f3cff0f8d7eb273b006fb899c120c943cab5343db1b44c1eb403bb1df0ece"),
    (20, 42, 10, "7bcc0026314efb4e5085a9d233dd8503bf5581ed3d30f8b2bdf280bc6392c8bd"),
    (20, 1729, 10, "1b93f3ce45c917d84f306b5ceee66487cf7ace236362cf4949b98da9344393a4"),
])
@pytest.mark.parametrize("explicit_none", [False, True])
def test_unconstrained_calls_keep_captured_results_and_exact_rng_state(
    before_seconds, seed, offset, state_digest, explicit_none,
):
    actual_rng = random.Random(seed)
    rng = Mock(spec=random.Random, wraps=actual_rng)
    before = None if before_seconds is None else START + timedelta(seconds=before_seconds)
    result = determine_initial_character_acquired_at(
        START, REFERENCE, before, rng, **({"released_at": None} if explicit_none else {}),
    )
    assert result == START + timedelta(seconds=offset)
    assert hashlib.sha256(repr(actual_rng.getstate()).encode()).hexdigest() == state_digest
    upper_offset = {None: 10, 4: 3, 10: 9, 20: 10}[before_seconds]
    assert rng.mock_calls == [call.randint(0, upper_offset)]


@pytest.mark.parametrize("release_seconds", [-10, 0])
@pytest.mark.parametrize("before_seconds", [None, 4, 10, 20])
@pytest.mark.parametrize("seed", [0, 42, 1729])
def test_release_no_later_than_signup_keeps_integer_window_results_and_rng(
    release_seconds, before_seconds, seed,
):
    before = None if before_seconds is None else START + timedelta(seconds=before_seconds)
    old_rng, new_rng = random.Random(seed), random.Random(seed)
    expected = determine_initial_character_acquired_at(START, REFERENCE, before, old_rng)
    actual = determine_initial_character_acquired_at(
        START, REFERENCE, before, new_rng, released_at=START + timedelta(seconds=release_seconds),
    )
    assert actual == expected
    assert new_rng.getstate() == old_rng.getstate()


@pytest.mark.parametrize("release_seconds,before_seconds,max_offset", [
    (3, None, 7),
    (3, 6, 2),
    (3, 10, 6),
    (3, 20, 7),
    (10, None, 0),
    (10, 20, 0),
    (3, 4, 0),
    (3.25, 3.75, 0),
    (3.25, 4.75, 1),
    (3.25, None, 6),
])
@pytest.mark.parametrize("choose_maximum", [False, True])
def test_release_window_includes_lower_and_reference_but_excludes_battle(
    release_seconds, before_seconds, max_offset, choose_maximum,
):
    released_at = START + timedelta(seconds=release_seconds)
    before = None if before_seconds is None else START + timedelta(seconds=before_seconds)
    rng = Mock(spec=random.Random)
    rng.randint.return_value = max_offset if choose_maximum else 0
    result = determine_initial_character_acquired_at(START, REFERENCE, before, rng, released_at)
    assert result == released_at + timedelta(seconds=max_offset if choose_maximum else 0)
    assert START <= released_at <= result <= REFERENCE
    if before is not None:
        assert result < before
    assert rng.mock_calls == [call.randint(0, max_offset)]


@pytest.mark.parametrize("release_seconds,before_seconds", [
    (11, None), (11, 20), (4, 4), (5, 4), (10, 10),
])
def test_empty_release_window_fails_before_consuming_rng(release_seconds, before_seconds):
    actual_rng = random.Random(42)
    rng = Mock(spec=random.Random, wraps=actual_rng)
    before_state = actual_rng.getstate()
    before = None if before_seconds is None else START + timedelta(seconds=before_seconds)
    with pytest.raises(ValueError, match="no valid acquisition time"):
        determine_initial_character_acquired_at(
            START, REFERENCE, before, rng, released_at=START + timedelta(seconds=release_seconds),
        )
    assert actual_rng.getstate() == before_state
    assert rng.mock_calls == []


@pytest.mark.parametrize("released_at", [None, START + timedelta(seconds=3)])
@pytest.mark.parametrize("reference,before,message", [
    (START - timedelta(seconds=1), None, "reference_time cannot be earlier than signup_at"),
    (REFERENCE, START, "must_exist_before must be later than signup_at"),
    (REFERENCE, START - timedelta(seconds=1), "must_exist_before must be later than signup_at"),
])
def test_original_invalid_input_errors_are_preserved_without_rng(released_at, reference, before, message):
    rng = Mock(spec=random.Random)
    with pytest.raises(ValueError, match=message):
        determine_initial_character_acquired_at(START, reference, before, rng, released_at)
    assert rng.mock_calls == []


@pytest.mark.parametrize("explicit_none", [False, True])
def test_legacy_subsecond_exception_and_rng_call_are_unchanged(explicit_none):
    actual_rng = random.Random(42)
    rng = Mock(spec=random.Random, wraps=actual_rng)
    before_state = actual_rng.getstate()
    with pytest.raises(ValueError, match="empty range"):
        determine_initial_character_acquired_at(
            START, REFERENCE, START + timedelta(microseconds=500000), rng,
            **({"released_at": None} if explicit_none else {}),
        )
    assert actual_rng.getstate() == before_state
    assert rng.mock_calls == [call.randint(0, -1)]


@pytest.mark.parametrize("seed", [7, 42, 420024])
@pytest.mark.parametrize("before", [None, datetime(2026, 2, 20, 18, 15, 41, tzinfo=START.tzinfo)])
def test_released_character_reproduces_sequence_and_rng_state(seed, before):
    signup = datetime(2026, 1, 28, 3, 9, 19, tzinfo=START.tzinfo)
    released = datetime(2026, 2, 12, 10, tzinfo=START.tzinfo)
    reference = datetime(2026, 9, 25, tzinfo=START.tzinfo)
    original_global_state = random.getstate()
    results = []
    for _ in range(2):
        rng = random.Random(seed)
        dates = [determine_initial_character_acquired_at(signup, reference, before, rng, released)
                 for _ in range(20)]
        assert all(released <= at <= reference and (before is None or at < before) for at in dates)
        results.append((dates, rng.getstate()))
    assert results[0] == results[1]
    assert random.getstate() == original_global_state


def test_release_comparison_supports_different_aware_timezones():
    released = (START + timedelta(seconds=3)).astimezone(timezone.utc)
    before = (START + timedelta(seconds=4)).astimezone(timezone.utc)
    result = determine_initial_character_acquired_at(START, REFERENCE, before, random.Random(42), released)
    assert result == released
    assert result < before


def test_release_window_keeps_naive_datetime_support():
    signup = START.replace(tzinfo=None)
    released = signup + timedelta(seconds=3)
    result = determine_initial_character_acquired_at(
        signup, signup + timedelta(seconds=4), None, random.Random(42), released,
    )
    assert released <= result <= signup + timedelta(seconds=4)
    assert result.tzinfo is None
