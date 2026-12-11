"""Real probability branch -> public Stage storage -> deferred Crash links."""
from datetime import datetime, timedelta
import random
from unittest.mock import Mock
from uuid import uuid4
import pytest
from sqlalchemy import text
from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.generators.crash_generator import determine_crash_probability
from src.generators.session_generator import select_game_version_id
from src.models.stage_attempt_models import PreparedStageSession, StageSessionGenerationResult
from src.models.user_models import PlayerSimulationState
from src.repositories.crash_repository import update_crash_event_reconnection
from src.repositories.incident_repository import fetch_crash_incident_rule
from src.repositories.session_repository import fetch_game_versions
from src.services.stage_attempt_service import save_stage_session_records_with_connection

START = datetime(2026, 9, 26, 10, tzinfo=GAME_TIMEZONE)
END = datetime(2026, 9, 28, 18, tzinfo=GAME_TIMEZONE)


def insert_session(connection, uid, platform, version, began, ended):
    return connection.execute(text("""
        INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
        VALUES(:uid,:version,:platform,:began,:ended,'logout') RETURNING session_id
    """), dict(uid=uid, version=version, platform=platform, began=began, ended=ended)).scalar_one()


@pytest.fixture
def stored_context():
    with engine.connect() as connection:
        transaction = connection.begin()
        def prepare(platform, version, stage_id, began):
            uid = 8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000
            connection.execute(text("""
                INSERT INTO ops.users(user_id,signup_at,platform,current_power,current_stage_id,created_at)
                VALUES(:uid,:signup,:platform,900,:stage,:began)
            """), dict(uid=uid, signup=began-timedelta(days=10), platform=platform, stage=stage_id, began=began))
            sid = insert_session(connection, uid, platform, version, began, began+timedelta(minutes=30))
            characters = {}
            for cid in (1, 2, 3):
                characters[cid] = connection.execute(text("""
                    INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,power_contribution)
                    VALUES(:uid,:cid,:at,'historical',300) RETURNING user_character_id
                """), dict(uid=uid, cid=cid, at=began-timedelta(days=1))).scalar_one()
            return uid, sid, characters
        try:
            yield connection, prepare
        finally:
            transaction.rollback()


@pytest.mark.parametrize('platform,version,stage_id,began,probability,code', [
    ('ios', 2, 3, START, .18, 'IOS_STAGE_1_3_EFFECT_PIPELINE'),
    ('ios', 2, 3, END-timedelta(seconds=61), .18, 'IOS_STAGE_1_3_EFFECT_PIPELINE'),
    ('android', 4, 3, START, .01, 'BASELINE_CRASH'),
    ('ios', 2, 4, START, .01, 'BASELINE_CRASH'),
    ('ios', 1, 3, START-timedelta(minutes=2), .01, 'BASELINE_CRASH'),
    # Battle ends at incident start, but the Session retains its old version.
    ('ios', 1, 3, START-timedelta(seconds=60), .01, 'BASELINE_CRASH'),
    ('ios', 2, 3, END-timedelta(seconds=60), .01, 'BASELINE_CRASH'),
    ('ios', 2, 3, END-timedelta(seconds=30), .01, 'BASELINE_CRASH'),
    ('ios', 3, 3, END, .01, 'BASELINE_CRASH'),
    ('android', 5, 3, END+timedelta(days=2), .01, 'BASELINE_CRASH'),
])
def test_real_branch_code_attempt_and_reconnection_links(
    stored_context, monkeypatch, platform, version, stage_id, began, probability, code,
):
    connection, prepare = stored_context
    versions = fetch_game_versions()
    assert select_game_version_id(platform, began, versions) == version
    rule = fetch_crash_incident_rule(connection, 'ios_stage_1_3_crash')
    uid, sid, characters = prepare(platform, version, stage_id, began)
    ended = began+timedelta(seconds=60)
    scope = Mock(wraps=determine_crash_probability)
    monkeypatch.setattr(stage, 'determine_crash_probability', scope)
    monkeypatch.setattr(stage, 'determine_stage_attempt_duration', Mock(return_value=60))
    monkeypatch.setattr(stage, 'generate_stage_attempt_timing', Mock(return_value=(began, ended)))
    # A single controlled draw below both thresholds; probability branching is real.
    rng = Mock(spec=random.Random)
    rng.random.return_value = .005
    record, crashed = stage.generate_stage_attempt_record(
        session_id=sid, stage_id=stage_id, earliest_attempted_at=began,
        session_ended_at=began+timedelta(minutes=30), user_power=900, recommended_power=1000,
        previous_attempt_count=0, has_cleared_stage=False, retry_stamina_cost=20,
        has_adena_bonus=False, current_stamina=100, is_interrupted=False, rng=rng,
        platform=platform, game_version_id=version, incident_rule=rule,
    )
    assert crashed and record['result'] == 'interrupted' and record['stamina_spent'] == 0
    assert determine_crash_probability(platform, version, stage_id, ended, rule) == probability
    scope.assert_called_once_with(platform=platform, game_version_id=version, stage_id=stage_id,
                                  occurred_at=ended, incident_rule=rule)
    assert rng.random.call_count == 1
    calls = list(rng.mock_calls)
    state = PlayerSimulationState(stage_id, [], {}, 100, 900, 0, 0, 0, 1)
    result = StageSessionGenerationResult([record], state, [{1:300, 2:300, 3:300}], [],
                                         {1:300, 2:300, 3:300}, {1:0, 2:0, 3:0}, crash_attempt_index=0)
    prepared = PreparedStageSession(uid, sid, result, [1, 2, 3], characters)
    saved = save_stage_session_records_with_connection(connection, uid, sid, prepared, version, rule)
    row = connection.execute(text("""
        SELECT c.crash_code,c.occurred_at,c.stage_attempt_id,a.result,a.ended_at,
               s.ended_at AS session_end,s.end_reason,c.game_version_id
        FROM ops.crash_events c JOIN ops.stage_attempts a USING(stage_attempt_id)
        JOIN ops.sessions s ON s.session_id=c.session_id WHERE c.crash_event_id=:id
    """), dict(id=saved.crash_event_id)).mappings().one()
    assert row['crash_code'] == code and row['stage_attempt_id'] == saved.stage_attempt_ids[0]
    assert row['occurred_at'] == row['ended_at'] == row['session_end'] == ended
    assert row['result'] == 'interrupted' and row['end_reason'] == 'crash'
    assert row['game_version_id'] == version
    reconnect = ended+timedelta(seconds=30)
    rid = insert_session(connection, uid, platform, select_game_version_id(platform,reconnect,versions),
                         reconnect, reconnect+timedelta(minutes=1))
    update_crash_event_reconnection(connection, saved.crash_event_id, rid, reconnect)
    connection.exec_driver_sql('SET CONSTRAINTS ALL IMMEDIATE')
    assert connection.execute(text('SELECT reconnected_at FROM ops.crash_events WHERE crash_event_id=:id'),
                              dict(id=saved.crash_event_id)).scalar_one() == reconnect
    assert rng.mock_calls == calls
