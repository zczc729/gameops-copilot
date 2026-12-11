"""격리 PostgreSQL에서 최종 Stage 전후의 재방문·원장·파티 저장을 검증한다."""

import random
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as generator
from src.repositories.master_data_repository import (
    fetch_character_configs_by_id, fetch_required_exp_by_level, fetch_stage_configs_by_id,
)
from src.repositories.stage_attempt_repository import fetch_player_simulation_state
from src.services import stage_attempt_service as service


@pytest.mark.parametrize("final_cleared", [False, True])
def test_final_stage_transition_persists_repeat_cost_reward_party_and_progress(
    postgres_sample, monkeypatch, final_cleared,
):
    stages = fetch_stage_configs_by_id()
    ordered = sorted(stages.values(), key=lambda stage: stage.stage_order)
    first, final = ordered[0], ordered[-1]
    assert len(ordered) > 3
    levels = fetch_required_exp_by_level()
    characters = fetch_character_configs_by_id()
    user_id = postgres_sample[0]
    start = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    monkeypatch.setattr(generator, "determine_stage_attempt_count", Mock(return_value=2))
    monkeypatch.setattr(generator, "determine_stage_battle_result", Mock(return_value="win"))
    branch = Mock(wraps=generator.should_attempt_new_stage)
    monkeypatch.setattr(generator, "should_attempt_new_stage", branch)
    rng = Mock(spec=random.Random, wraps=random.Random(42))
    rng.random.return_value = 0.0  # 진행 분기는 항상 선택된다.
    rng.choice.return_value = first.stage_id  # 최근 3개 밖의 Stage를 재방문한다.

    # 공통 fixture 사용자만 사용하며 이 테스트의 추가 저장은 전부 rollback한다.
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            history_session = connection.execute(text("""
                SELECT session_id, started_at FROM ops.sessions WHERE user_id=:uid
                ORDER BY session_id LIMIT 1
            """), dict(uid=user_id)).mappings().one()
            cleared = ordered if final_cleared else ordered[:-1]
            _, powers, owned_ids, _ = service.fetch_user_character_state(connection, user_id)
            service.save_stage_attempts_with_party(
                connection=connection,
                party_character_ids=sorted(powers),
                party_power_snapshots=[powers.copy() for _ in cleared],
                user_character_id_by_character_id=owned_ids,
                stage_attempt_records=[dict(
                    session_id=history_session["session_id"], stage_id=stage.stage_id,
                    attempted_at=history_session["started_at"] + timedelta(seconds=index * 2),
                    ended_at=history_session["started_at"] + timedelta(seconds=index * 2 + 1),
                    result="win", user_power_snapshot=900,
                    recommended_power_snapshot=stage.base_recommended_power,
                    is_first_attempt=True, attempt_number=1, stamina_spent=0,
                ) for index, stage in enumerate(cleared)],
            )
            connection.execute(text("UPDATE ops.users SET current_stage_id=:sid WHERE user_id=:uid"),
                               dict(sid=final.stage_id, uid=user_id))
            session_id = connection.execute(text("""
                INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
                VALUES (:uid,1,'ios',:start,:end,'logout') RETURNING session_id
            """), dict(uid=user_id, start=start, end=start + timedelta(hours=1))).scalar_one()
            before = fetch_player_simulation_state(connection, user_id)
            prepared = service.prepare_stage_session_with_connection(
                connection=connection, user_id=user_id, session_id=session_id,
                player_type="normal", session_started_at=start,
                session_ended_at=start + timedelta(hours=1), stage_configs_by_id=stages,
                required_exp_by_level=levels, characters_by_id=characters,
                interrupted_attempt_number=None, rng=rng,
            )
            result = prepared.result
            attempts = result.stage_attempt_records
            expected_stages = [first.stage_id, first.stage_id] if final_cleared else [final.stage_id, first.stage_id]
            assert [row["stage_id"] for row in attempts] == expected_stages
            assert branch.call_count == 2
            assert rng.choice.call_count == (2 if final_cleared else 1)
            assert rng.choice.call_args.args[0] == sorted(stages)
            assert first.stage_id not in rng.choice.call_args.args[0][-3:]
            rng_after_prepare = rng._mock_wraps.getstate()
            rng_calls = list(rng.mock_calls)
            service.save_stage_session_with_connection(
                connection=connection, user_id=user_id, session_id=session_id, prepared=prepared,
            )
            assert rng._mock_wraps.getstate() == rng_after_prepare
            assert rng.mock_calls == rng_calls
            assert fetch_player_simulation_state(connection, user_id) == result.updated_player_state
            assert result.updated_player_state.current_stage_id == final.stage_id
            assert result.updated_player_state.current_stamina == before.current_stamina - sum(
                row["stamina_spent"] for row in attempts
            )
            assert [row["stamina_spent"] for row in attempts] == (
                [first.retry_stamina_cost] * 2 if final_cleared else [0, first.retry_stamina_cost]
            )
            rewards = result.stage_reward_records
            assert [row["reward_gold"] for row in rewards] == (
                [first.repeat_clear_gold] * 2 if final_cleared
                else [final.first_clear_gold, first.repeat_clear_gold]
            )
            assert result.updated_player_state.account_exp_total == before.account_exp_total + sum(
                stages[sid].account_exp for sid in expected_stages
            )
            saved = connection.execute(text("""
                SELECT stage_attempt_id,stage_id,attempt_number,stamina_spent
                FROM ops.stage_attempts WHERE session_id=:sid ORDER BY stage_attempt_id
            """), dict(sid=session_id)).mappings().all()
            assert [row["stage_id"] for row in saved] == expected_stages
            assert [row["attempt_number"] for row in saved] == ([2, 3] if final_cleared else [1, 2])
            for index, row in enumerate(saved):
                party = connection.execute(text("""
                    SELECT uc.character_id,p.character_power_snapshot
                    FROM ops.stage_party_members p JOIN ops.user_characters uc USING(user_character_id)
                    WHERE p.stage_attempt_id=:aid
                """), dict(aid=row["stage_attempt_id"])).all()
                assert len(party) == 3
                assert dict(party) == result.party_power_snapshots[index]
                costs = connection.execute(text("""
                    SELECT amount_delta FROM ops.resource_transactions
                    WHERE user_id=:uid AND transaction_type='stage_cost'
                      AND reference_type='stage_attempt' AND reference_id=:aid
                """), dict(uid=user_id, aid=row["stage_attempt_id"])).scalars().all()
                assert costs == ([-row["stamina_spent"]] if row["stamina_spent"] else [])
            invalid_balances = connection.execute(text("""
                SELECT COUNT(*) FROM ops.user_resources r WHERE user_id=:uid AND balance <>
                    (SELECT SUM(amount_delta) FROM ops.resource_transactions t
                     WHERE t.user_id=r.user_id AND t.resource_type=r.resource_type)
            """), dict(uid=user_id)).scalar_one()
            assert invalid_balances == 0
            connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        finally:
            transaction.rollback()
