"""소형 사용자 Bootstrap만 실행한다. 관측 기간/Batch/환불 후보 감사는 범위 밖이다."""
from contextlib import contextmanager
from datetime import timedelta
from random import Random
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import ANALYSIS_START
from src.models.user_models import GeneratedUser
from src.repositories.user_repository import save_users
from src.services import data_generation_service as owner, historical_payment_service as service


@pytest.fixture
def bootstrap_context():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    users = []

    def create(payer="middle", age=30):
        uid = 8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000_000
        user = GeneratedUser(uid, ANALYSIS_START-timedelta(days=age), "ios", 1, 0, 1800, 3,
                             "normal", payer, .82, .5, .5, 42)
        save_users([user])
        users.append(user)
        return user

    arguments = dict(stage_configs_by_id=owner.fetch_stage_configs_by_id(),
                     characters_by_id=owner.fetch_character_configs_by_id(),
                     game_versions=owner.fetch_game_versions(), analysis_start=ANALYSIS_START)
    try:
        yield SimpleNamespace(create=create, arguments=arguments)
    finally:
        with engine.begin() as c:
            for user in users:
                params = dict(uid=user.user_id)
                c.execute(text("""DELETE FROM ops.historical_payment_grant_snapshots
                    WHERE payment_id IN (SELECT payment_id FROM ops.payments WHERE user_id=:uid)"""), params)
                c.execute(text("DELETE FROM ops.payments WHERE user_id=:uid"), params)
                c.execute(text("""DELETE FROM ops.stage_party_members WHERE stage_attempt_id IN (
                    SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
                    WHERE s.user_id=:uid)"""), params)
                c.execute(text("""DELETE FROM ops.stage_attempts WHERE session_id IN (
                    SELECT session_id FROM ops.sessions WHERE user_id=:uid)"""), params)
                for table in ("resource_transactions", "user_resources", "user_characters", "sessions"):
                    c.execute(text(f"DELETE FROM ops.{table} WHERE user_id=:uid"), params)
                c.execute(text("DELETE FROM simulation.user_profiles WHERE user_id=:uid"), params)
                c.execute(text("DELETE FROM ops.users WHERE user_id=:uid"), params)


def bootstrap_state(c, uid, *, replay=False):
    """identity를 정규화하고 재실행 비교에서만 실제 실행 시각 updated_at을 제외한다."""
    queries = {
        "user": "SELECT to_jsonb(u) FROM ops.users u WHERE user_id=:uid",
        "profile": "SELECT to_jsonb(p) FROM simulation.user_profiles p WHERE user_id=:uid",
        "sessions": "SELECT to_jsonb(s)-'session_id' FROM ops.sessions s WHERE user_id=:uid ORDER BY started_at",
        "characters": """SELECT to_jsonb(c)-'user_character_id' FROM ops.user_characters c
            WHERE user_id=:uid ORDER BY character_id""",
        "stages": """SELECT to_jsonb(a)-'stage_attempt_id'-'session_id', s.started_at
            FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid ORDER BY a.attempted_at, a.stage_id, a.attempt_number""",
        "party": """SELECT a.attempted_at, a.stage_id, a.attempt_number, pm.slot_number,
            uc.character_id, pm.character_power_snapshot FROM ops.stage_party_members pm
            JOIN ops.stage_attempts a USING(stage_attempt_id) JOIN ops.sessions s USING(session_id)
            JOIN ops.user_characters uc USING(user_character_id)
            WHERE s.user_id=:uid ORDER BY a.attempted_at,a.stage_id,a.attempt_number,pm.slot_number""",
        "ledger": """SELECT to_jsonb(t)-'resource_transaction_id'-'session_id', s.started_at
            FROM ops.resource_transactions t LEFT JOIN ops.sessions s USING(session_id)
            WHERE t.user_id=:uid ORDER BY t.occurred_at,t.resource_type,t.transaction_type""",
        "wallet": "SELECT to_jsonb(r) FROM ops.user_resources r WHERE user_id=:uid ORDER BY resource_type",
    }
    if replay:
        for name, alias in (("user", "u"), ("characters", "c")):
            queries[name] = queries[name].replace(f"to_jsonb({alias})", f"to_jsonb({alias})-'updated_at'")
    return {name: c.execute(text(query), dict(uid=uid)).all() for name, query in queries.items()}


def payment_rows(c, uid):
    return c.execute(text("""
        SELECT p.paid_at,p.product_id,p.amount_krw,p.status,p.provider_reference,
               h.analysis_start_at,h.grant_diamonds,h.grant_gold,h.grant_material,h.grant_tickets,
               pr.product_code,pr.product_type,pr.is_repeatable,pr.price_krw,
               pr.grant_diamonds AS seed_diamonds,pr.grant_gold AS seed_gold,
               pr.grant_material AS seed_material,pr.grant_tickets AS seed_tickets
        FROM ops.payments p JOIN ops.historical_payment_grant_snapshots h USING(payment_id)
        JOIN ops.products pr USING(product_id) WHERE p.user_id=:uid ORDER BY p.paid_at,p.payment_id
    """), dict(uid=uid)).mappings().all()


@pytest.mark.parametrize("payer,count", [("low", 1), ("middle", 2), ("high", 3)])
def test_real_bootstrap_commits_exact_seeded_pairs_without_economic_effects(bootstrap_context, monkeypatch, payer, count):
    g = bootstrap_context
    user = g.create(payer, age=180)
    save = owner.generate_and_save_historical_payments_with_connection
    observed = []

    def watch(c, u, at):
        before = bootstrap_state(c, u.user_id)
        ids = save(c, u, at)
        assert len(ids) == count
        assert bootstrap_state(c, u.user_id) == before
        observed.extend(ids)
        return ids

    monkeypatch.setattr(owner, "generate_and_save_historical_payments_with_connection", watch)
    owner.generate_and_save_user_bootstrap(user=user, **g.arguments)
    with engine.connect() as c:
        rows = payment_rows(c, user.user_id)
        assert len(rows) == len(observed) == count
        assert c.execute(text("SELECT count(*) FROM ops.payments WHERE user_id=:uid"),
                         dict(uid=user.user_id)).scalar_one() == count
        for row in rows:
            assert max(user.signup_at, ANALYSIS_START-timedelta(days=90)) <= row.paid_at < ANALYSIS_START
            assert row.paid_at > user.signup_at and row.status == "succeeded"
            assert row.analysis_start_at == ANALYSIS_START and row.is_repeatable
            assert row.product_type == "diamond" and row.product_code in ("DIAMOND_SMALL", "DIAMOND_MEDIUM")
            assert row.amount_krw == row.price_krw
            assert (row.grant_diamonds,row.grant_gold,row.grant_material,row.grant_tickets) == (
                row.seed_diamonds,row.seed_gold,row.seed_material,row.seed_tickets)
        assert c.execute(text("""SELECT count(*) FROM ops.resource_transactions
            WHERE user_id=:uid AND transaction_type<>'initial_balance'"""), dict(uid=user.user_id)).scalar_one() == 0
        assert c.execute(text("""SELECT count(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id)
            WHERE p.user_id=:uid"""), dict(uid=user.user_id)).scalar_one() == 0
        assert c.execute(text("SELECT payer_profile FROM simulation.user_profiles WHERE user_id=:uid"),
                         dict(uid=user.user_id)).scalar_one() == payer


def test_new_bootstrap_reproduces_old_initial_state_and_behavior_rng(bootstrap_context, monkeypatch):
    g = bootstrap_context
    user = g.create("high")
    real_save = owner.generate_and_save_historical_payments_with_connection
    results, streams = [], []

    @contextmanager
    def rollback_run():
        with engine.connect() as c:
            tx = c.begin()
            try:
                yield c
                results.append((bootstrap_state(c,user.user_id,replay=True),payment_rows(c,user.user_id)))
            finally:
                tx.rollback()

    def rng_factory(seed):
        rng = Random(seed)
        streams.append(rng)
        return rng

    monkeypatch.setattr(owner, "engine", SimpleNamespace(begin=rollback_run))
    monkeypatch.setattr(owner, "random", SimpleNamespace(Random=rng_factory))
    for save in (lambda *args: [], real_save, real_save):
        monkeypatch.setattr(owner, "generate_and_save_historical_payments_with_connection", save)
        owner.generate_and_save_user_bootstrap(user=user, **g.arguments)
    assert results[0][0] == results[1][0] == results[2][0]
    assert results[0][1] == [] and len(results[1][1]) == 3
    assert results[1][1] == results[2][1]
    assert streams[0].getstate() == streams[1].getstate() == streams[2].getstate()


@pytest.mark.parametrize("after_release", [False, True])
def test_savepoint_does_not_prevent_full_bootstrap_rollback(bootstrap_context, monkeypatch, after_release):
    g = bootstrap_context
    user = g.create("high")
    insert_pair = service.insert_historical_payment_with_snapshot
    saved = []
    with engine.connect() as c:
        before = bootstrap_state(c, user.user_id)

    def fail(c, record, grants, **kwargs):
        if len(saved) == 1 and not after_release:
            # A real second snapshot INSERT fails after the second Payment INSERT.
            return insert_pair(c, record, dict(grants, grant_gold=2**31), **kwargs)
        pid = insert_pair(c, record, grants, **kwargs)
        saved.append(pid)
        if len(saved) == 2 and after_release:
            raise RuntimeError("failure after released payment savepoints")
        return pid

    monkeypatch.setattr(service, "insert_historical_payment_with_snapshot", fail)
    with pytest.raises(RuntimeError if after_release else DBAPIError):
        owner.generate_and_save_user_bootstrap(user=user, **g.arguments)
    assert len(saved) == (2 if after_release else 1)
    with engine.connect() as c:
        assert bootstrap_state(c, user.user_id) == before
        assert payment_rows(c, user.user_id) == []
        assert c.execute(text("SELECT count(*) FROM ops.payments WHERE user_id=:uid"),
                         dict(uid=user.user_id)).scalar_one() == 0


def test_duplicate_generation_fails_without_adding_partial_pairs(bootstrap_context):
    g = bootstrap_context
    user = g.create("middle")
    owner.generate_and_save_user_bootstrap(user=user, **g.arguments)
    with engine.connect() as c:
        before = payment_rows(c,user.user_id)
    with pytest.raises(DBAPIError):
        with engine.begin() as c:
            service.generate_and_save_historical_payments_with_connection(c,user,ANALYSIS_START)
    with engine.connect() as c:
        assert payment_rows(c,user.user_id) == before
