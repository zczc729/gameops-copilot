"""실제 C안 시드와 세션 시작/전투 종료 경계의 연결을 검증한다."""

import random
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import session_generator, stage_attempt_generator
from src.generators.crash_generator import determine_crash_probability
from src.models.session_models import SessionUserProfile
from src.repositories.incident_repository import fetch_crash_incident_rule
from src.repositories.session_repository import fetch_game_versions


START = datetime(2026, 9, 26, 10, tzinfo=GAME_TIMEZONE)
END = datetime(2026, 9, 28, 18, tzinfo=GAME_TIMEZONE)
ANDROID_RELEASE = datetime(2026, 9, 29, 10, tzinfo=GAME_TIMEZONE)
EPSILON = timedelta(microseconds=1)


@pytest.fixture
def schedule():
    with engine.connect() as connection:
        rule = fetch_crash_incident_rule(connection, 'ios_stage_1_3_crash')
    return fetch_game_versions(), rule


def test_seed_versions_are_continuous_and_crash_window_matches_release(schedule):
    versions, rule = schedule
    ios = [version for version in versions if version.platform == 'ios']
    assert [(v.game_version_id, v.version_name, v.released_at, v.retired_at) for v in ios] == [
        (1, '1.0.0', datetime(2026, 1, 28, tzinfo=GAME_TIMEZONE), START),
        (2, '1.1.0', START, END),
        (3, '1.1.1', END, None),
    ]
    assert all(left.retired_at == right.released_at for left, right in zip(ios, ios[1:]))
    assert (rule['starts_at'], rule['ends_at']) == (START, END)
    assert END - START == timedelta(hours=56)
    assert (rule['target_platform'], rule['target_version_id'], rule['target_stage_id']) == ('ios', 2, 3)
    assert rule['parameter_config']['baseline_crash_probability'] == .01
    assert rule['parameter_config']['incident_crash_probability'] == .18
    android = [version for version in versions if version.platform == 'android']
    assert [(v.game_version_id, v.version_name, v.released_at, v.retired_at) for v in android] == [
        (4, '1.0.0', datetime(2026, 1, 28, tzinfo=GAME_TIMEZONE), ANDROID_RELEASE),
        (5, '1.1.0', ANDROID_RELEASE, None),
    ]


@pytest.mark.parametrize('platform, started_at, version_id', [
    ('ios', START - EPSILON, 1), ('ios', START, 2), ('ios', START + EPSILON, 2),
    ('ios', END - EPSILON, 2), ('ios', END, 3), ('ios', END + EPSILON, 3),
    ('android', START, 4), ('android', END, 4),
    ('android', ANDROID_RELEASE - EPSILON, 4), ('android', ANDROID_RELEASE, 5),
])
def test_actual_seed_selects_version_at_session_start(schedule, platform, started_at, version_id):
    versions, _ = schedule
    assert session_generator.select_game_version_id(platform, started_at, versions) == version_id


@pytest.mark.parametrize('platform, version_id, stage_id, ended_at, probability', [
    ('ios', 2, 3, START - EPSILON, .01), ('ios', 2, 3, START, .18),
    ('ios', 2, 3, END - EPSILON, .18), ('ios', 2, 3, END, .01),
    ('ios', 2, 3, END + EPSILON, .01),
    ('ios', 1, 3, START, .01), ('ios', 3, 3, END, .01),
    ('android', 4, 3, START, .01), ('ios', 2, 4, START, .01),
])
def test_actual_seed_crash_scope_uses_inclusive_start_exclusive_end(
    schedule, platform, version_id, stage_id, ended_at, probability,
):
    _, rule = schedule
    assert determine_crash_probability(platform, version_id, stage_id, ended_at, rule) == probability


@pytest.mark.parametrize('platform, started_at, version_id, probability', [
    ('ios', START - timedelta(seconds=30), 1, .01),
    ('ios', START, 2, .18),
    ('ios', END - timedelta(seconds=61), 2, .18),
    ('ios', END - timedelta(seconds=60), 2, .01),
    ('ios', END - timedelta(seconds=30), 2, .01),
    ('ios', END, 3, .01),
    ('android', START, 4, .01),
])
def test_crossing_session_keeps_version_and_samples_crash_at_battle_end(
    schedule, monkeypatch, platform, started_at, version_id, probability,
):
    versions, rule = schedule
    session_end = started_at + timedelta(minutes=30)
    battle_end = started_at + timedelta(seconds=60)
    monkeypatch.setattr(session_generator, 'generate_daily_session_timings',
                        Mock(return_value=[(started_at, session_end, 30)]))
    session_rng = random.Random(42)
    before = session_rng.getstate()
    sessions = session_generator.generate_session_records_for_user(
        SessionUserProfile(1, platform, 'normal', 1.0, 42),
        started_at.date(), started_at.date(), versions, rng=session_rng,
    )
    assert len(sessions) == 1
    assert sessions[0]['game_version_id'] == version_id
    # 시각 생성 대역 밖의 버전 선택은 RNG를 사용하지 않는다.
    assert session_rng.getstate() == before
    monkeypatch.setattr(stage_attempt_generator, 'determine_stage_attempt_duration', Mock(return_value=60))
    monkeypatch.setattr(stage_attempt_generator, 'generate_stage_attempt_timing',
                        Mock(return_value=(started_at, battle_end)))
    scope = Mock(wraps=determine_crash_probability)
    monkeypatch.setattr(stage_attempt_generator, 'determine_crash_probability', scope)
    rng = Mock(spec=random.Random)
    rng.random.side_effect = [.10, .50]
    record, crashed = stage_attempt_generator.generate_stage_attempt_record(
        session_id=1, stage_id=3, earliest_attempted_at=started_at,
        session_ended_at=session_end, user_power=1000, recommended_power=1000,
        previous_attempt_count=1, has_cleared_stage=True, retry_stamina_cost=20,
        has_adena_bonus=False, current_stamina=100, is_interrupted=False, rng=rng,
        platform=platform, game_version_id=sessions[0]['game_version_id'], incident_rule=rule,
    )
    scope.assert_called_once_with(platform=platform, game_version_id=version_id, stage_id=3,
                                  occurred_at=battle_end, incident_rule=rule)
    assert crashed is (probability == .18)
    assert record['result'] == ('interrupted' if crashed else 'win')
    assert record['ended_at'] == battle_end
    # 시간 추첨을 제외하면 Crash 1회, 정상 전투에서만 승패 1회다.
    assert rng.random.call_count == (1 if crashed else 2)


def test_ground_truth_notices_and_other_incidents_match_seed_schedule(schedule):
    _, rule = schedule
    with engine.connect() as connection:
        truth = connection.execute(text('''SELECT expected_cause,expected_evidence,expected_metrics
            FROM evaluation.incident_ground_truth WHERE incident_code='ios_stage_1_3_crash' ''')).mappings().one()
        notices = connection.execute(text('''SELECT source_key,content,created_at,effective_at,game_version_id,platform,stage_id
            FROM ops.knowledge_documents WHERE source_key IN (
            'incident-2026-09-26-ios-stage-1-3-crash','incident-2026-09-28-ios-crash-fixed')
            ORDER BY effective_at''')).mappings().all()
        assert connection.execute(text("SELECT COUNT(*) FROM ops.knowledge_documents")).scalar_one() == 6
        assert connection.execute(text('''SELECT COUNT(*) FROM ops.knowledge_documents WHERE source_key IN (
            'incident-2026-09-29-ios-stage-1-3-crash','incident-2026-10-01-ios-crash-fixed')''')).scalar_one() == 0
        difficulty = fetch_crash_incident_rule(connection, 'stage_1_4_difficulty_spike')
        adena = fetch_crash_incident_rule(connection, 'adena_balance_issue')
    assert '2026년 9월 26일' in truth['expected_cause']
    assert truth['expected_evidence']['required_filters'] == [
        'platform = ios', 'version_name = 1.1.0', 'stage_code = 1-3',
        'occurred_at >= 2026-09-26 10:00 Asia/Seoul',
        'occurred_at < 2026-09-28 18:00 Asia/Seoul',
    ]
    assert any('실제 활성 Android 버전(1.0.0)' in item for item in truth['expected_evidence']['sql_evidence'])
    assert truth['expected_metrics']['target_crash_rate'] == rule['parameter_config']['target_crash_rate']
    assert [(n['effective_at'], n['created_at'], n['game_version_id'], n['platform'], n['stage_id']) for n in notices] == [
        (START, START + timedelta(hours=2, minutes=30), 2, 'ios', 3),
        (END, END + timedelta(minutes=10), 3, 'ios', 3),
    ]
    assert '9월 26일 10:00(KST)' in notices[0]['content']
    assert '9월 28일 18:00(KST)' in notices[1]['content']
    assert difficulty['starts_at'] == datetime(2026, 9, 27, tzinfo=GAME_TIMEZONE)
    assert difficulty['parameter_config']['recommended_power_multiplier'] == 1.2
    assert difficulty['parameter_config']['enemy_attack_multiplier'] == 1.25
    assert adena['starts_at'] == START
