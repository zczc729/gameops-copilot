"""실제 master의 출시 시각 연결과 seed 42를 DB 저장 없이 검증한다."""

import random
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.generation_config import ANALYSIS_START, KST
from src.generators import initial_user_generator as service
from src.generators import stage_attempt_generator as stage


@pytest.fixture(scope='module')
def masters():
    from sqlalchemy import event
    from src.database import engine
    from src.repositories.master_data_repository import (
        fetch_character_configs_by_id, fetch_required_exp_by_level, fetch_stage_configs_by_id,
    )

    assert (engine.url.database or '').startswith(('gameops_test_', 'gameops_verify_'))

    def read_only(connection):
        connection.exec_driver_sql('SET TRANSACTION READ ONLY')

    event.listen(engine, 'begin', read_only)
    try:
        return SimpleNamespace(characters=fetch_character_configs_by_id(),
                               levels=fetch_required_exp_by_level(), stages=fetch_stage_configs_by_id())
    finally:
        event.remove(engine, 'begin', read_only)


def reproduce_seed_42(masters):
    """실제 Bootstrap의 순수 생성 순서를 사용한다. 메모리 ID는 저장하지 않는다."""
    users = service.build_users(seed=42, required_exp_by_level=masters.levels)
    snapshots = {}
    totals = Counter()
    for user in users:
        rng = random.Random(user.random_seed)
        age = service.calculate_account_age_days(user.signup_at, ANALYSIS_START)
        history = stage.generate_initial_stage_attempt_histories(
            current_stage_id=user.current_stage_id, signup_at=user.signup_at, analysis_start=ANALYSIS_START,
            player_type=user.player_type, user_power=user.current_power, stage_configs_by_id=masters.stages,
            is_current_stage_cleared=service.determine_initial_current_stage_cleared(age), rng=rng,
        )
        history_before = deepcopy(history)
        records, owned, acquired = service.generate_initial_user_character_data(
            user_id=user.user_id, signup_at=user.signup_at, analysis_start=ANALYSIS_START,
            current_user_power=user.current_power, stage_attempt_histories=history,
            characters_by_id=masters.characters, rng=rng,
        )
        assert history == history_before
        party = stage.generate_initial_stage_party_member_records(
            stage_attempt_ids=list(range(1, len(history) + 1)), stage_attempt_histories=history,
            owned_character_ids=owned, acquired_at_by_id=acquired,
            user_character_id_by_character_id={cid: cid for cid in owned}, rng=rng,
        )
        totals['owned_records'] += len(records)
        totals['unreleased_acquisitions'] += sum(
            acquired[cid] < masters.characters[cid].released_at for cid in owned
        )
        totals['historical_attempts'] += len(history)
        invalid_attempts = {
            member['stage_attempt_id'] for member in party
            if history[member['stage_attempt_id'] - 1]['attempted_at']
            < masters.characters[member['user_character_id']].released_at
        }
        totals['unreleased_party_attempts'] += len(invalid_attempts)
        snapshots[user.user_id] = dict(user=user, history=history, records=records, owned=owned,
                                      acquired=acquired, party=party, rng_state=rng.getstate())
    return snapshots, totals


@pytest.fixture(scope='module')
def seed_42(masters):
    original_masters = deepcopy(masters.characters)
    global_state = random.getstate()
    acquire = service.generate_initial_character_acquired_at_by_id

    def legacy_acquire(**kwargs):
        # 기존 경로는 helper의 None 계약으로 재현하고 선택과 RNG는 그대로 사용한다.
        kwargs.pop('released_at_by_id')
        return acquire(**kwargs)

    with patch.object(service, 'generate_initial_character_acquired_at_by_id', side_effect=legacy_acquire):
        before, before_totals = reproduce_seed_42(masters)
    after, after_totals = reproduce_seed_42(masters)
    repeated, repeated_totals = reproduce_seed_42(masters)
    assert masters.characters == original_masters
    assert random.getstate() == global_state
    return SimpleNamespace(before=before, after=after, repeated=repeated,
                           before_totals=before_totals, after_totals=after_totals,
                           repeated_totals=repeated_totals)


def test_actual_master_releases_match_seed_master_data(masters):
    assert masters.characters[4].character_code == 'KAIL'
    assert masters.characters[4].released_at == datetime(2026, 2, 12, 10, tzinfo=KST)
    assert masters.characters[6].character_code == 'VARGON'
    assert masters.characters[6].released_at == datetime(2026, 4, 17, 10, tzinfo=KST)


def test_actual_master_mapping_and_shared_rng_reach_acquisition_helper(masters, seed_42, monkeypatch):
    snapshot = seed_42.after[24]
    user, history = snapshot['user'], snapshot['history']
    expected_selection_rng = random.Random(user.random_seed)
    # 과거 전투 생성 뒤의 RNG 상태를 사용하도록 실제 순수 생성 순서를 재현한다.
    stage.generate_initial_stage_attempt_histories(
        current_stage_id=user.current_stage_id, signup_at=user.signup_at, analysis_start=ANALYSIS_START,
        player_type=user.player_type, user_power=user.current_power, stage_configs_by_id=masters.stages,
        is_current_stage_cleared=True, rng=expected_selection_rng,
    )
    helper = Mock(wraps=service.generate_initial_character_acquired_at_by_id)
    selector = Mock(wraps=service.determine_initial_owned_character_ids)
    monkeypatch.setattr(service, 'generate_initial_character_acquired_at_by_id', helper)
    monkeypatch.setattr(service, 'determine_initial_owned_character_ids', selector)
    original = deepcopy((history, masters.characters))
    result = service.generate_initial_user_character_data(
        user_id=user.user_id, signup_at=user.signup_at, analysis_start=ANALYSIS_START,
        current_user_power=user.current_power, stage_attempt_histories=history,
        characters_by_id=masters.characters, rng=expected_selection_rng,
    )
    selector.assert_called_once()
    helper.assert_called_once()
    kwargs = helper.call_args.kwargs
    assert kwargs['released_at_by_id'] == {cid: masters.characters[cid].released_at for cid in result[1]}
    assert kwargs['owned_character_ids'] is result[1]
    assert kwargs['rng'] is selector.call_args.kwargs['rng'] is expected_selection_rng
    assert kwargs['first_historical_attempt_at'] == history[0]['attempted_at']
    assert (history, masters.characters) == original


def test_seed_42_known_ten_acquisitions_and_eighteen_party_attempts_are_fixed(masters, seed_42):
    assert seed_42.before_totals['owned_records'] == seed_42.after_totals['owned_records'] == 462
    assert seed_42.before_totals['unreleased_acquisitions'] == 10
    assert seed_42.after_totals['unreleased_acquisitions'] == 0
    assert seed_42.before_totals['unreleased_party_attempts'] == 18
    assert seed_42.after_totals['unreleased_party_attempts'] == 0
    assert seed_42.before_totals['historical_attempts'] == seed_42.after_totals['historical_attempts'] == 1244
    for uid, current in seed_42.after.items():
        previous = seed_42.before[uid]
        user, owned, acquired, history = (current[key] for key in ('user', 'owned', 'acquired', 'history'))
        assert current['user'] == previous['user']
        assert owned == previous['owned']
        assert history == previous['history']
        assert list(acquired) == [record['character_id'] for record in current['records']] == owned
        assert [{key: value for key, value in record.items() if key != 'acquired_at'}
                for record in current['records']] == [
                    {key: value for key, value in record.items() if key != 'acquired_at'}
                    for record in previous['records']]
        assert acquired[owned[0]] == user.signup_at
        assert all(max(user.signup_at, masters.characters[cid].released_at) <= acquired[cid] <= ANALYSIS_START
                   for cid in owned)
        if history:
            assert sum(at < history[0]['attempted_at'] for at in acquired.values()) >= 3
        for index, attempt in enumerate(history, start=1):
            members = [member for member in current['party'] if member['stage_attempt_id'] == index]
            assert len(members) == len({member['user_character_id'] for member in members}) == 3
            assert all(masters.characters[member['user_character_id']].released_at
                       <= acquired[member['user_character_id']] <= attempt['attempted_at'] for member in members)


@pytest.mark.parametrize('uid,owned', [(24, [1, 4, 2, 3, 5, 6, 7]), (51, [1, 4, 2, 3, 5, 7])])
def test_user_24_and_51_keep_original_rosters_and_valid_early_party(masters, seed_42, uid, owned):
    current = seed_42.after[uid]
    acquired = current['acquired']
    first = current['history'][0]['attempted_at']
    assert current['owned'] == seed_42.before[uid]['owned'] == owned
    assert acquired[4] >= masters.characters[4].released_at
    if uid == 24:
        assert acquired[4] < first
        assert acquired[6] >= masters.characters[6].released_at
    else:
        assert first < masters.characters[4].released_at <= acquired[4]
        assert all(acquired[cid] < first for cid in (1, 2, 3))


def test_seed_42_reproduces_full_generated_results_and_keeps_unaffected_rng(masters, seed_42):
    assert seed_42.after == seed_42.repeated
    assert seed_42.after_totals == seed_42.repeated_totals
    assert Counter(len(value['owned']) for value in seed_42.after.values()) == {
        1: 1, 3: 32, 4: 14, 5: 27, 6: 8, 7: 18,
    }
    unchanged = 0
    for uid, current in seed_42.after.items():
        if all(masters.characters[cid].released_at <= current['user'].signup_at for cid in current['owned']):
            assert current == seed_42.before[uid]
            unchanged += 1
    assert unchanged == 85


@pytest.mark.parametrize('problem,error,message', [
    ('missing', KeyError, '2'),
    ('missing_starter', ValueError, 'ARON starter character not found'),
    ('not_a_model', ValueError, 'invalid character master'),
    ('mismatched_id', ValueError, 'invalid character master'),
    ('null_release', ValueError, 'valid released_at'),
    ('string_release', ValueError, 'valid released_at'),
    ('naive_release', ValueError, 'comparable'),
    ('unreleased_starter', ValueError, 'ARON starter'),
])
def test_invalid_master_does_not_fall_back_to_default_release(masters, monkeypatch, problem, error, message):
    characters = masters.characters.copy()
    user = service.build_users(seed=42, required_exp_by_level=masters.levels)[23]
    if problem == 'missing_starter':
        del characters[1]
    else:
        monkeypatch.setattr(service, 'determine_initial_owned_character_ids', Mock(return_value=[1, 2, 3]))
        if problem == 'missing':
            del characters[2]
        elif problem == 'not_a_model':
            characters[2] = None
        elif problem == 'mismatched_id':
            characters[2] = replace(characters[2], character_id=99)
        elif problem == 'unreleased_starter':
            characters[1] = replace(characters[1], released_at=user.signup_at + timedelta(microseconds=1))
        else:
            release = {'null_release': None, 'string_release': '2026-01-10',
                       'naive_release': datetime(2026, 1, 10)}[problem]
            characters[2] = replace(characters[2], released_at=release)
    original = deepcopy(characters)
    with pytest.raises(error, match=message):
        service.generate_initial_user_character_data(
            user_id=user.user_id, signup_at=user.signup_at, analysis_start=ANALYSIS_START,
            current_user_power=user.current_power, stage_attempt_histories=[],
            characters_by_id=characters, rng=random.Random(user.random_seed),
        )
    assert characters == original
