"""출시 정보를 사용한 초기 획득 시각과 조기 3인 확보 계약."""

import hashlib
import random
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call
from zoneinfo import ZoneInfo

import pytest

from src.generators import initial_user_generator as service


SIGNUP = datetime(2026, 2, 9, 1, 47, 8, tzinfo=ZoneInfo("Asia/Seoul"))
FIRST = SIGNUP + timedelta(seconds=10)
REFERENCE = SIGNUP + timedelta(seconds=30)
OWNED = [1, 4, 2, 3, 5, 7]


@pytest.fixture
def setup(monkeypatch):
    helper = Mock(wraps=service.determine_initial_character_acquired_at)
    monkeypatch.setattr(service, "determine_initial_character_acquired_at", helper)
    arguments = dict(
        owned_character_ids=OWNED.copy(), signup_at=SIGNUP, reference_time=REFERENCE,
        first_historical_attempt_at=FIRST,
        released_at_by_id={cid: SIGNUP - timedelta(days=1) for cid in OWNED},
    )
    return arguments, helper


def test_early_selection_uses_owned_order_without_extra_rng_and_preserves_inputs(setup):
    arguments, helper = setup
    arguments['owned_character_ids'] = [1, 7, 5, 3, 2, 4]
    arguments['released_at_by_id'][7] = FIRST + timedelta(seconds=1)
    arguments['released_at_by_id'][8] = REFERENCE + timedelta(days=1)  # 미보유 master도 전달 가능.
    original = deepcopy(arguments)
    rng = Mock(spec=random.Random)
    rng.randint.side_effect = lambda lower, upper: upper
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=rng)
    assert arguments == original
    assert list(result) == arguments['owned_character_ids']
    assert len(result) == len(arguments['owned_character_ids'])
    assert result[1] == SIGNUP
    assert result[5] == result[3] == FIRST - timedelta(seconds=1)
    assert result[7] == result[2] == result[4] == REFERENCE
    assert [entry.kwargs['released_at'] for entry in helper.call_args_list] == [
        arguments['released_at_by_id'][cid] for cid in arguments['owned_character_ids'][1:]
    ]
    assert [entry.kwargs['must_exist_before'] for entry in helper.call_args_list] == [
        None, FIRST, FIRST, None, None,
    ]
    assert all(entry.kwargs['rng'] is rng for entry in helper.call_args_list)
    assert rng.mock_calls == [call.randint(0, 19), call.randint(0, 9), call.randint(0, 9),
                              call.randint(0, 30), call.randint(0, 30)]


@pytest.mark.parametrize('count', [1, 2, 6])
def test_without_historical_attempt_uses_release_bounds_without_early_selection(setup, count):
    arguments, helper = setup
    arguments.update(owned_character_ids=OWNED[:count], first_historical_attempt_at=None)
    arguments['released_at_by_id'][4] = SIGNUP + timedelta(seconds=3)
    original = deepcopy(arguments)
    actual_rng = random.Random(42)
    rng = Mock(spec=random.Random, wraps=actual_rng)
    before = actual_rng.getstate()
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=rng)
    assert list(result) == OWNED[:count]
    assert result[1] == SIGNUP
    assert all(max(SIGNUP, arguments['released_at_by_id'][cid]) <= at <= REFERENCE
               for cid, at in result.items())
    assert helper.call_count == count - 1
    assert all(entry.kwargs['must_exist_before'] is None for entry in helper.call_args_list)
    assert all(entry[0] == 'randint' for entry in rng.mock_calls)
    assert len(rng.mock_calls) == count - 1
    assert arguments == original
    if count == 1:
        assert actual_rng.getstate() == before


@pytest.mark.parametrize('release_delta,selected', [
    (timedelta(microseconds=-1), True),
    (timedelta(0), False),
    (timedelta(microseconds=1), False),
])
def test_release_at_first_attempt_is_excluded_from_early_group(setup, release_delta, selected):
    arguments, helper = setup
    arguments['released_at_by_id'][4] = FIRST + release_delta
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=random.Random(42))
    assert helper.call_args_list[0].kwargs['must_exist_before'] == (FIRST if selected else None)
    assert sum(entry.kwargs['must_exist_before'] == FIRST for entry in helper.call_args_list) == 2
    if selected:
        assert result[4] == FIRST - timedelta(microseconds=1)
    else:
        assert result[4] >= FIRST


def test_starter_release_at_signup_and_subsecond_first_attempt_are_valid(setup):
    arguments, helper = setup
    arguments.update(owned_character_ids=[1, 2, 3], first_historical_attempt_at=SIGNUP + timedelta(microseconds=1))
    arguments['released_at_by_id'][1] = SIGNUP
    rng = Mock(spec=random.Random)
    rng.randint.return_value = 0
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=rng)
    assert result == {1: SIGNUP, 2: SIGNUP, 3: SIGNUP}
    assert helper.call_count == 2
    assert rng.mock_calls == [call.randint(0, 0), call.randint(0, 0)]


def test_non_early_release_at_reference_is_included(setup):
    arguments, helper = setup
    arguments['released_at_by_id'][7] = REFERENCE
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=random.Random(42))
    assert result[7] == REFERENCE
    assert helper.call_args_list[-1].kwargs['must_exist_before'] is None


@pytest.mark.parametrize('problem,message', [
    ('empty_map', 'valid released_at'),
    ('missing_last', 'valid released_at'),
    ('null_release', 'valid released_at'),
    ('string_release', 'valid released_at'),
    ('wrong_mapping_type', 'dictionary'),
    ('incomparable_release', 'comparable'),
    ('incomparable_first', 'comparable'),
    ('wrong_first_type', 'must be a datetime'),
    ('starter_unreleased', 'ARON starter'),
    ('after_reference', 'after reference_time'),
    ('fewer_than_three_eligible', 'at least 3 characters must be acquirable'),
    ('first_at_signup', 'at least 3 characters must be acquirable'),
    ('first_before_signup', 'at least 3 characters must be acquirable'),
    ('duplicate_ids', 'distinct positive integers'),
    ('invalid_id', 'distinct positive integers'),
    ('bool_id', 'distinct positive integers'),
])
def test_invalid_release_context_fails_before_any_helper_or_rng(setup, problem, message):
    arguments, helper = setup
    releases = arguments['released_at_by_id']
    if problem == 'empty_map':
        arguments['released_at_by_id'] = {}
    elif problem == 'missing_last':
        del releases[7]
    elif problem == 'null_release':
        releases[7] = None
    elif problem == 'string_release':
        releases[7] = '2026-02-01'
    elif problem == 'wrong_mapping_type':
        arguments['released_at_by_id'] = []
    elif problem == 'incomparable_release':
        releases[7] = SIGNUP.replace(tzinfo=None)
    elif problem == 'incomparable_first':
        arguments['first_historical_attempt_at'] = FIRST.replace(tzinfo=None)
    elif problem == 'wrong_first_type':
        arguments['first_historical_attempt_at'] = '2026-02-10'
    elif problem == 'starter_unreleased':
        releases[1] = SIGNUP + timedelta(microseconds=1)
    elif problem == 'after_reference':
        releases[7] = REFERENCE + timedelta(microseconds=1)
    elif problem == 'fewer_than_three_eligible':
        for cid in (4, 3, 5, 7):
            releases[cid] = FIRST
    elif problem == 'first_at_signup':
        arguments['first_historical_attempt_at'] = SIGNUP
    elif problem == 'first_before_signup':
        arguments['first_historical_attempt_at'] = SIGNUP - timedelta(microseconds=1)
    elif problem == 'duplicate_ids':
        arguments['owned_character_ids'] = [1, 2, 2]
    elif problem == 'invalid_id':
        arguments['owned_character_ids'] = [1, 2, -1]
    else:
        arguments['owned_character_ids'] = [1, 2, True]
    original = deepcopy(arguments)
    actual_rng = random.Random(42)
    before = actual_rng.getstate()
    rng = Mock(spec=random.Random, wraps=actual_rng)
    with pytest.raises(ValueError, match=message):
        service.generate_initial_character_acquired_at_by_id(**arguments, rng=rng)
    assert arguments == original
    assert actual_rng.getstate() == before
    assert rng.mock_calls == []
    helper.assert_not_called()


# 변경 전 실제 함수의 반환 오프셋과 전체 RNG 상태 해시.
@pytest.mark.parametrize('count,has_history,seed,offsets,digest', [
    (1, False, 42, [0], 'a52169fac48aa2d80acadd41f776ce38656ab70adc3b32c80c1fb1f0ee56b71f'),
    (1, False, 420051, [0], 'ec7175525e42510f1b6b288a9660d11ea38faeaf74c799c7525e75ecd68856fc'),
    (2, False, 42, [0, 20], '7bcc0026314efb4e5085a9d233dd8503bf5581ed3d30f8b2bdf280bc6392c8bd'),
    (2, False, 420051, [0, 15], '4807e7b6cd7bf99b4087fbe741ad896ad6adc84f4a801bb5fef0409154c50c77'),
    (6, False, 42, [0, 20, 3, 0, 23, 8], 'f2faf0f68235247df77e4c4bcdf9be99d6a4df6d19dc7a841e5f945917093ed6'),
    (6, False, 420051, [0, 15, 29, 26, 25, 23], '245e465f3a4a08bca3fed69c4ed3997d0a4cdce1f1c551fc260e7c7de0bbb8c4'),
    (6, True, 42, [0, 1, 0, 23, 8, 7], 'aa02cb3b4b72f624f79e1591bd17619dda9d804723b97b925c4b8f4ff4b4e711'),
    (6, True, 420051, [0, 7, 2, 0, 17, 25], 'dee47e95a7f335bd1fee472ff1e9fc2a9f165112022c83db0b8a309be4505745'),
])
@pytest.mark.parametrize('explicit_none', [False, True])
def test_legacy_result_helper_contract_and_exact_rng_state_are_preserved(
    setup, count, has_history, seed, offsets, digest, explicit_none,
):
    _, helper = setup
    actual_rng = random.Random(seed)
    rng = Mock(spec=random.Random, wraps=actual_rng)
    owned = OWNED[:count]
    result = service.generate_initial_character_acquired_at_by_id(
        owned, SIGNUP, REFERENCE, FIRST if has_history else None, rng,
        **({'released_at_by_id': None} if explicit_none else {}),
    )
    assert list(result) == owned
    assert list(result.values()) == [SIGNUP + timedelta(seconds=offset) for offset in offsets]
    assert hashlib.sha256(repr(actual_rng.getstate()).encode()).hexdigest() == digest
    assert helper.call_count == count - 1
    assert all('released_at' not in entry.kwargs for entry in helper.call_args_list)
    assert all(entry[0] == 'randint' for entry in rng.mock_calls)
    assert len(rng.mock_calls) == count - 1


@pytest.mark.parametrize('has_history', [False, True])
@pytest.mark.parametrize('seed', [7, 42, 420051])
def test_user_51_structure_is_reproducible_without_changing_roster(setup, has_history, seed):
    arguments, helper = setup
    first = datetime(2026, 2, 10, 14, 12, 38, tzinfo=SIGNUP.tzinfo)
    arguments.update(reference_time=datetime(2026, 9, 25, tzinfo=SIGNUP.tzinfo),
                     first_historical_attempt_at=first if has_history else None,
                     released_at_by_id={
                         1: datetime(2026, 1, 10, 10, tzinfo=SIGNUP.tzinfo),
                         4: datetime(2026, 2, 12, 10, tzinfo=SIGNUP.tzinfo),
                         2: datetime(2026, 1, 10, 10, tzinfo=SIGNUP.tzinfo),
                         3: datetime(2026, 1, 10, 10, tzinfo=SIGNUP.tzinfo),
                         5: datetime(2026, 3, 20, 10, tzinfo=SIGNUP.tzinfo),
                         7: datetime(2026, 6, 5, 10, tzinfo=SIGNUP.tzinfo),
                     })
    original = deepcopy(arguments)
    global_state = random.getstate()
    snapshots = []
    for _ in range(2):
        rng = random.Random(seed)
        result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=rng)
        snapshots.append((result, rng.getstate()))
        assert list(result) == OWNED
        assert result[1] == SIGNUP
        assert all(max(SIGNUP, arguments['released_at_by_id'][cid]) <= at <= arguments['reference_time']
                   for cid, at in result.items())
        assert result[4] > first
        if has_history:
            assert all(result[cid] < first for cid in (1, 2, 3))
    assert snapshots[0] == snapshots[1]
    assert arguments == original
    assert random.getstate() == global_state
    if has_history:
        assert [entry.kwargs['must_exist_before'] for entry in helper.call_args_list[:5]] == [
            None, first, first, None, None,
        ]


def test_release_mapping_accepts_equivalent_aware_timezones(setup):
    arguments, _ = setup
    arguments['released_at_by_id'] = {
        cid: released.astimezone(timezone.utc) for cid, released in arguments['released_at_by_id'].items()
    }
    result = service.generate_initial_character_acquired_at_by_id(**arguments, rng=random.Random(42))
    assert all(result[cid] < FIRST for cid in (1, 4, 2))
