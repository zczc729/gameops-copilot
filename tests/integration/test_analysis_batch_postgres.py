"""격리 PostgreSQL에서 100명 Batch의 독립 commit·검증·재실행 거부를 확인한다."""

from dataclasses import asdict, replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import text

from src.database import engine
from src.generation_config import ANALYSIS_START
from src.models.user_models import GeneratedUser
from src.services import data_generation_service as service
from src.generators import stage_attempt_generator
from src.repositories.historical_payment_repository import insert_historical_payment_with_snapshot
from src.repositories.payment_repository import insert_payment_grant_resource_transactions


def delete_fixture_users(connection, user_ids):
    """지정한 fixture 사용자만 정리하고 master/다른 사용자는 보존한다."""
    connection.execute(text('''DELETE FROM ops.refunds WHERE payment_id IN
        (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))'''), dict(ids=user_ids))
    for table in ("cs_tickets", "crash_events", "growth_events", "gacha_pulls"):
        connection.execute(text(f"DELETE FROM ops.{table} WHERE user_id=ANY(:ids)"), dict(ids=user_ids))
    connection.execute(text("""DELETE FROM ops.stage_party_members WHERE stage_attempt_id IN
        (SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
         WHERE s.user_id=ANY(:ids))"""), dict(ids=user_ids))
    connection.execute(text("""DELETE FROM ops.stage_attempts WHERE session_id IN
        (SELECT session_id FROM ops.sessions WHERE user_id=ANY(:ids))"""), dict(ids=user_ids))
    connection.execute(text("""DELETE FROM ops.historical_payment_grant_snapshots WHERE payment_id IN
        (SELECT payment_id FROM ops.payments WHERE user_id=ANY(:ids))"""), dict(ids=user_ids))
    for table in ("resource_transactions", "payments", "daily_mission_events", "user_resources",
                  "sessions", "user_characters"):
        connection.execute(text(f"DELETE FROM ops.{table} WHERE user_id=ANY(:ids)"), dict(ids=user_ids))
    connection.execute(text("DELETE FROM simulation.user_profiles WHERE user_id=ANY(:ids)"), dict(ids=user_ids))
    connection.execute(text("DELETE FROM ops.users WHERE user_id=ANY(:ids)"), dict(ids=user_ids))


@pytest.fixture
def batch_users(monkeypatch, request):
    database = engine.url.database or ""
    if not database.startswith(("gameops_verify_", "gameops_test_")):
        pytest.fail("analysis batch fixture requires an isolated test database")
    base_id = 8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000
    users = [GeneratedUser(
        user_id=base_id + index, signup_at=ANALYSIS_START - timedelta(days=30), platform="android",
        account_level=1, account_exp_total=0, current_power=900, current_stage_id=3,
        player_type="normal", payer_profile="low" if index == 0 else "middle" if index == 1 else "non_payer",
        login_probability=0.0, failure_sensitivity=.5, crash_sensitivity=.5, random_seed=1729 + index,
    ) for index in range(100)]
    user_ids = [user.user_id for user in users]
    rows = [dict(asdict(user), created_at=ANALYSIS_START) for user in users]
    monkeypatch.setattr(stage_attempt_generator, "should_generate_crash", Mock(return_value=False))
    real_owner = service.generate_and_save_user_analysis_period
    required_user_ids = {user.user_id for user in users[:2]}
    observed = dict(real_owner_calls=0, max_sessions=0, max_payments=0)
    def bounded_owner(**kwargs):
        # 이 회귀는 0% 접속 fixture와 필수 결제 세션 2개에 한정한다.
        # 실제 100명·7일 활동 데이터 생성으로 확장되면 다음 owner 전에 실패한다.
        assert kwargs["user_profile"].login_probability == 0.0
        observed["real_owner_calls"] += 1
        result = real_owner(**kwargs)
        with engine.connect() as connection:
            for table in ("sessions", "payments"):
                rows = connection.execute(text(f"""
                    SELECT user_id FROM ops.{table} WHERE user_id=ANY(:ids)
                """), dict(ids=user_ids)).scalars().all()
                observed["max_" + table] = max(observed["max_" + table], len(rows))
                assert len(rows) <= 2
                assert set(rows).issubset(required_user_ids)
        return result
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", bounded_owner)
    try:
        with engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO ops.users(user_id,signup_at,platform,account_level,account_exp_total,
                    current_power,current_stage_id,created_at)
                VALUES (:user_id,:signup_at,:platform,:account_level,:account_exp_total,
                    :current_power,:current_stage_id,:created_at)
            """), rows)
            connection.execute(text("""
                INSERT INTO simulation.user_profiles(user_id,player_type,payer_profile,login_probability,
                    failure_sensitivity,crash_sensitivity,random_seed)
                VALUES (:user_id,:player_type,:payer_profile,:login_probability,
                    :failure_sensitivity,:crash_sensitivity,:random_seed)
            """), rows)
            connection.execute(text("""
                INSERT INTO ops.user_characters(user_id,character_id,acquired_at,acquisition_source,
                    breakthrough_level,power_contribution)
                VALUES (:uid,:cid,:at,'historical',0,300)
            """), [dict(uid=user.user_id, cid=cid, at=user.signup_at) for user in users for cid in (1, 2, 3)])
            connection.execute(text("""
                INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,:resource,:balance,'initial_balance',:at)
            """), [dict(uid=user.user_id, resource=resource, balance=balance, at=ANALYSIS_START)
                   for user in users for resource, balance in
                   {"gold": 10000, "growth_material": 1000, "stamina": 120, "gacha_ticket": 1}.items()])
        yield users
    finally:
        request.node.user_properties.extend(("batch_" + key, value) for key, value in observed.items())
        # 새 fixture ID만 정리한다. 사용자 identity sequence는 생성/변경하지 않는다.
        with engine.begin() as connection:
            delete_fixture_users(connection, user_ids)


def counts(connection, users):
    ids = [user.user_id for user in users]
    return {table: connection.execute(text(f"SELECT COUNT(*) FROM ops.{table} WHERE user_id=ANY(:ids)"),
                                     dict(ids=ids)).scalar_one()
            for table in ("sessions", "payments", "resource_transactions", "daily_mission_events", "growth_events", "gacha_pulls")}


def save_fixture_historical_payment(connection, user):
    """기존 저장 경계로 최소 과거 1건만 저장한다. 행동/Batch는 실행하지 않는다."""
    return insert_historical_payment_with_snapshot(
        connection,
        dict(user_id=user.user_id, product_id=3, paid_at=ANALYSIS_START-timedelta(days=1),
             amount_krw=1200, status="succeeded", provider_reference="17a-"+uuid4().hex),
        dict(grant_diamonds=120, grant_gold=0, grant_material=0, grant_tickets=0),
        analysis_start_at=ANALYSIS_START,
    )


def test_real_hundred_user_batch_commits_required_payments_and_refuses_rerun(batch_users, monkeypatch):
    owner = Mock(wraps=service.generate_and_save_user_analysis_period)
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    result = service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    assert owner.call_count == 100
    assert result["payment_error"][0] == batch_users[0].user_id
    assert result["balance_complaint"][0] == batch_users[1].user_id
    assert len({uid for uid, _ in result.values()}) == 2
    with engine.connect() as connection:
        after = counts(connection, batch_users)
        assert after["sessions"] == after["payments"] == 2
        for source, (user_id, payment_id) in result.items():
            row = connection.execute(text("""
                SELECT p.user_id,p.status,p.paid_at,r.product_type,r.product_code,u.payer_profile
                FROM ops.payments p JOIN ops.products r USING(product_id)
                JOIN simulation.user_profiles u ON u.user_id=p.user_id WHERE payment_id=:pid
            """), dict(pid=payment_id)).mappings().one()
            assert row["user_id"] == user_id
            assert ANALYSIS_START <= row["paid_at"] < ANALYSIS_START + timedelta(days=7)
            assert service.is_eligible_refund_payment(row["status"], row["product_type"], row["product_code"],
                                                    row["payer_profile"], source)
    with pytest.raises(RuntimeError, match="existing analysis activity"):
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    assert owner.call_count == 100
    with engine.connect() as connection:
        assert counts(connection, batch_users) == after


def test_real_middle_failure_keeps_first_commit_rolls_back_second_and_blocks_retry(batch_users, monkeypatch):
    save = service._save_analysis_session_events
    def fail_second(context, state, session, result):
        save(context, state, session, result)
        if context.user_profile.user_id == batch_users[1].user_id:
            raise RuntimeError("second user failed after actual Payment/Stage writes")
    monkeypatch.setattr(service, "_save_analysis_session_events", fail_second)
    owner = Mock(wraps=service.generate_and_save_user_analysis_period)
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=user_generation") as caught:
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    assert f"confirmed_committed_user_ids={[batch_users[0].user_id]}" in str(caught.value)
    assert f"failed_or_uncertain_user_id={batch_users[1].user_id}" in str(caught.value)
    assert owner.call_count == 2
    with engine.connect() as connection:
        assert counts(connection, batch_users[:1])["payments"] == 1
        second = counts(connection, batch_users[1:2])
        assert second["sessions"] == second["payments"] == 0
        assert second["resource_transactions"] == 4
    with pytest.raises(RuntimeError, match="existing analysis activity"):
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    assert owner.call_count == 2


def test_post_commit_validation_uses_database_status_instead_of_owner_success(batch_users, monkeypatch):
    owner = service.generate_and_save_user_analysis_period
    committed = []
    def cancel_after_commit(**kwargs):
        owner(**kwargs)
        user_id = kwargs["user_profile"].user_id
        committed.append(user_id)
        if kwargs.get("required_refund_source") == "balance_complaint":
            with engine.begin() as connection:
                connection.execute(text("UPDATE ops.payments SET status='cancelled' WHERE user_id=:uid"), dict(uid=user_id))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", cancel_after_commit)
    with pytest.raises(RuntimeError, match="phase=post_commit_validation") as caught:
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    assert "committed eligible refund payment is missing" in str(caught.value)
    assert committed == [user.user_id for user in batch_users]
    with engine.connect() as connection:
        activity = counts(connection, batch_users)
        assert activity["sessions"] == activity["payments"] == 2


def test_advisory_guard_rejects_concurrent_batch_and_is_released(batch_users, monkeypatch):
    owner = Mock(side_effect=AssertionError("concurrent Batch must not run an owner"))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with engine.begin() as connection:
        assert connection.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('gameops_analysis_batch'))")).scalar_one()
        with pytest.raises(RuntimeError, match="another analysis batch is running"):
            service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    owner.assert_not_called()
    with engine.begin() as connection:
        assert connection.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('gameops_analysis_batch'))")).scalar_one()


@pytest.mark.parametrize("existing", ["payment", "resource", "profile"])
def test_database_preflight_refuses_existing_or_stale_state_before_first_owner(batch_users, monkeypatch, existing):
    uid = batch_users[0].user_id
    with engine.begin() as connection:
        if existing == "payment":
            connection.execute(text("""INSERT INTO ops.payments(user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,3,:at,1200,'succeeded',:ref)"""), dict(uid=uid, at=ANALYSIS_START, ref=f"existing-{uid}"))
        elif existing == "resource":
            connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'gold',1,'admin_adjustment',:at)"""), dict(uid=uid, at=ANALYSIS_START))
        else:
            connection.execute(text("UPDATE simulation.user_profiles SET payer_profile='middle' WHERE user_id=:uid"), dict(uid=uid))
    owner = Mock(side_effect=AssertionError("unsafe initial state"))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=preflight"):
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    owner.assert_not_called()


def test_preflight_accepts_snapshot_only_without_changing_bootstrap(batch_users, monkeypatch):
    with engine.begin() as connection:
        pid = save_fixture_historical_payment(connection, batch_users[0])
        before = counts(connection, batch_users)
        wallet = connection.execute(text("SELECT * FROM ops.user_resources ORDER BY user_id,resource_type")).all()
    assert_preflight_passes_without_running_analysis(batch_users, monkeypatch)
    with engine.connect() as connection:
        assert counts(connection, batch_users) == before
        assert connection.execute(text("SELECT * FROM ops.user_resources ORDER BY user_id,resource_type")).all() == wallet
        assert connection.execute(text("SELECT payment_id FROM ops.historical_payment_grant_snapshots WHERE payment_id=:pid"),
                                  dict(pid=pid)).scalar_one() == pid


@pytest.mark.parametrize("activity", [
    "ordinary_payment", "old_payment_without_snapshot", "session", "resource", "payment_grant", "refund",
    "failed_snapshot", "observed_snapshot_payment", "snapshot_boundary", "before_signup",
])
def test_preflight_rejects_unsafe_state_even_with_historical_snapshot(batch_users, monkeypatch, activity):
    user = batch_users[0]
    with engine.begin() as connection:
        pid = save_fixture_historical_payment(connection, user)
        params = dict(uid=user.user_id, pid=pid, at=ANALYSIS_START)
        if activity in ("ordinary_payment", "old_payment_without_snapshot"):
            paid = ANALYSIS_START if activity == "ordinary_payment" else ANALYSIS_START-timedelta(days=2)
            connection.execute(text("""INSERT INTO ops.payments
                (user_id,product_id,paid_at,amount_krw,status,provider_reference)
                VALUES (:uid,3,:at,1200,'succeeded',:reference)"""),
                dict(uid=user.user_id, at=paid, reference="17a-ordinary-"+uuid4().hex))
        elif activity == "session":
            connection.execute(text("""INSERT INTO ops.sessions
                (user_id,game_version_id,platform,started_at,ended_at,end_reason)
                SELECT :uid,game_version_id,'android',:at,:end,'logout' FROM ops.game_versions
                WHERE platform='android' AND released_at<=:at
                  AND (retired_at IS NULL OR retired_at>:at) ORDER BY released_at DESC LIMIT 1"""),
                dict(uid=user.user_id, at=ANALYSIS_START, end=ANALYSIS_START+timedelta(minutes=1)))
        elif activity == "resource":
            connection.execute(text("""INSERT INTO ops.resource_transactions
                (user_id,resource_type,amount_delta,transaction_type,occurred_at)
                VALUES (:uid,'gold',1,'admin_adjustment',:at)"""), params)
        elif activity == "payment_grant":
            insert_payment_grant_resource_transactions(connection, user.user_id, pid,
                                                       dict(grant_diamonds=120), ANALYSIS_START)
        elif activity == "refund":
            connection.execute(text("""INSERT INTO ops.refunds
                (payment_id,requested_at,amount_krw,reason,status)
                VALUES (:pid,:at,1200,'payment_error','approved')"""), params)
        elif activity == "failed_snapshot":
            connection.execute(text("UPDATE ops.payments SET status='failed' WHERE payment_id=:pid"), params)
        elif activity == "observed_snapshot_payment":
            connection.execute(text("UPDATE ops.payments SET paid_at=:at WHERE payment_id=:pid"), params)
        elif activity == "snapshot_boundary":
            connection.execute(text("UPDATE ops.historical_payment_grant_snapshots SET analysis_start_at=:at WHERE payment_id=:pid"),
                               dict(pid=pid, at=ANALYSIS_START+timedelta(days=1)))
        else:
            connection.execute(text("UPDATE ops.payments SET paid_at=:at WHERE payment_id=:pid"),
                               dict(pid=pid, at=user.signup_at))
        before = counts(connection, batch_users)
    owner = Mock(side_effect=AssertionError("unsafe initial state must not reach an owner"))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=preflight"):
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    owner.assert_not_called()
    with engine.connect() as connection:
        assert counts(connection, batch_users) == before


def test_fixture_cleanup_removes_child_before_parent_and_preserves_other_owner(batch_users):
    deleted_user, retained_user = batch_users[:2]
    with engine.begin() as connection:
        deleted_pid = save_fixture_historical_payment(connection, deleted_user)
        retained_pid = save_fixture_historical_payment(connection, retained_user)
        delete_fixture_users(connection, [deleted_user.user_id])
    with engine.connect() as connection:
        assert connection.execute(text("SELECT payment_id FROM ops.historical_payment_grant_snapshots WHERE payment_id=:pid"),
                                  dict(pid=deleted_pid)).all() == []
        for table in ("payments", "users", "user_resources", "resource_transactions"):
            assert connection.execute(text(f"SELECT count(*) FROM ops.{table} WHERE user_id=:uid"),
                                      dict(uid=deleted_user.user_id)).scalar_one() == 0
        assert connection.execute(text("SELECT payment_id FROM ops.historical_payment_grant_snapshots WHERE payment_id=:pid"),
                                  dict(pid=retained_pid)).scalar_one() == retained_pid
        assert counts(connection, [retained_user])["payments"] == 1


def assert_preflight_passes_without_running_analysis(users, monkeypatch):
    """전체 preflight 뒤 첫 owner 경계에서 중단하며 실제 Analysis는 실행하지 않는다."""
    stop = RuntimeError("preflight passed; Analysis execution disabled in this test")
    owner = Mock(side_effect=stop)
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=user_generation") as caught:
        service.generate_and_save_analysis_batch(users, batch_seed=42)
    assert caught.value.__cause__ is stop
    assert "confirmed_committed_user_ids=[]" in str(caught.value)
    owner.assert_called_once()
    assert owner.call_args.kwargs["user_profile"].user_id == users[0].user_id


@pytest.mark.parametrize("character_count", [1, 2, 3])
@pytest.mark.parametrize("user_index", [0, 1, 70], ids=["payment-error", "balance-complaint", "general"])
def test_preflight_allows_valid_small_and_full_parties_without_analysis(
    batch_users, monkeypatch, character_count, user_index,
):
    user = batch_users[user_index]
    # 일반 사용자도 접속 가능한 상태로 검증한다. 두 필수 대상자는 기존 0%를 유지한다.
    if user_index == 70:
        user = replace(user, login_probability=.82)
        batch_users[user_index] = user
    with engine.begin() as connection:
        connection.execute(text("UPDATE simulation.user_profiles SET login_probability=:prob WHERE user_id=:uid"),
                           dict(uid=user.user_id, prob=user.login_probability))
        connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id>:count"),
                           dict(uid=user.user_id, count=character_count))
        connection.execute(text("UPDATE ops.user_characters SET power_contribution=:power WHERE user_id=:uid"),
                           dict(uid=user.user_id, power=900 // character_count))
        before = counts(connection, batch_users)
    assert_preflight_passes_without_running_analysis(batch_users, monkeypatch)
    with engine.connect() as connection:
        assert counts(connection, batch_users) == before
        assert connection.execute(text("SELECT COUNT(*) FROM ops.user_characters WHERE user_id=:uid"),
                                  dict(uid=user.user_id)).scalar_one() == character_count


def save_valid_historical_party(connection, user):
    """가입 후 초기 기준 이전의 실제 3인 파티 이력을 작은 fixture로 만든다."""
    start = user.signup_at + timedelta(hours=1)
    end = start + timedelta(minutes=5)
    session_id = connection.execute(text("""
        INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
        VALUES (:uid,4,'android',:start,:end,'logout') RETURNING session_id
    """), dict(uid=user.user_id, start=start, end=end)).scalar_one()
    attempt_id = connection.execute(text("""
        INSERT INTO ops.stage_attempts(session_id,stage_id,attempted_at,ended_at,result,
            user_power_snapshot,recommended_power_snapshot,is_first_attempt,attempt_number,stamina_spent)
        VALUES (:sid,1,:start,:end,'loss',900,700,TRUE,1,0) RETURNING stage_attempt_id
    """), dict(sid=session_id, start=start + timedelta(seconds=30),
               end=start + timedelta(seconds=90))).scalar_one()
    connection.execute(text("""
        INSERT INTO ops.stage_party_members(stage_attempt_id,user_character_id,slot_number,character_power_snapshot)
        SELECT :aid,user_character_id,character_id,300 FROM ops.user_characters
        WHERE user_id=:uid AND character_id IN (1,2,3)
    """), dict(aid=attempt_id, uid=user.user_id))
    return start, end


def set_fixture_character_count(connection, user, character_count):
    if character_count == 4:
        connection.execute(text("""INSERT INTO ops.user_characters(user_id,character_id,acquired_at,
            acquisition_source,breakthrough_level,power_contribution)
            VALUES (:uid,4,:at,'historical',0,225)"""), dict(uid=user.user_id, at=user.signup_at))
    connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id>:count"),
                       dict(uid=user.user_id, count=character_count))
    connection.execute(text("UPDATE ops.user_characters SET power_contribution=:power WHERE user_id=:uid"),
                       dict(uid=user.user_id, power=900 // min(3, character_count)))


def preflight_fixture_state(connection, users, user):
    """사전 검증이 결함 fixture를 자동 보정하거나 이벤트를 쓰지 않는지 비교한다."""
    queries = {
        "signup": "SELECT signup_at FROM ops.users WHERE user_id=:uid",
        "characters": """SELECT user_character_id,character_id,acquired_at,acquisition_source,
            breakthrough_level,power_contribution FROM ops.user_characters
            WHERE user_id=:uid ORDER BY character_id""",
        "history": """SELECT a.stage_attempt_id,a.attempted_at,a.ended_at,s.started_at,s.ended_at
            FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id)
            WHERE s.user_id=:uid ORDER BY a.stage_attempt_id""",
        "party": """SELECT p.stage_attempt_id,p.user_character_id,p.slot_number,p.character_power_snapshot
            FROM ops.stage_party_members p JOIN ops.stage_attempts a USING(stage_attempt_id)
            JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid
            ORDER BY p.stage_attempt_id,p.slot_number""",
    }
    return (counts(connection, users), {
        name: [tuple(row) for row in connection.execute(text(query), dict(uid=user.user_id))]
        for name, query in queries.items()
    })


@pytest.mark.parametrize("character_count", [1, 2, 3, 4])
@pytest.mark.parametrize("problem", ["before_release", "before_signup", "after_bootstrap", "signup_mismatch", "invalid_owned_id"])
def test_common_character_integrity_is_enforced_at_every_count(
    batch_users, monkeypatch, character_count, problem,
):
    user = batch_users[0]
    with engine.begin() as connection:
        set_fixture_character_count(connection, user, character_count)
        if problem == "before_release":
            connection.execute(text("UPDATE ops.user_characters SET character_id=8 WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id))
        elif problem == "before_signup":
            connection.execute(text("UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, at=user.signup_at - timedelta(microseconds=1)))
        elif problem == "after_bootstrap":
            connection.execute(text("UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, at=ANALYSIS_START + timedelta(microseconds=1)))
        elif problem == "signup_mismatch":
            connection.execute(text("UPDATE ops.users SET signup_at=:at WHERE user_id=:uid"),
                               dict(uid=user.user_id, at=user.signup_at - timedelta(days=1)))
        else:
            connection.execute(text("UPDATE ops.user_characters SET user_character_id=:id WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, id=-user.user_id))
        before = preflight_fixture_state(connection, batch_users, user)
    owner = Mock(side_effect=AssertionError("invalid initial character data must not reach owner"))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=preflight") as caught:
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    expected = ("initial user/profile differs" if problem == "signup_mismatch" else
                "initial bootstrap is incomplete" if problem == "after_bootstrap" and character_count == 1 else
                "invalid initial character ownership/acquisition/history")
    assert expected in str(caught.value)
    assert "confirmed_committed_user_ids=[]" in str(caught.value)
    owner.assert_not_called()
    with engine.connect() as connection:
        assert preflight_fixture_state(connection, batch_users, user) == before


@pytest.mark.parametrize("case,character_count,allowed", [
    ("valid", 3, True), ("valid", 4, True), ("just_before_first", 3, True),
    ("at_first", 3, False), ("after_first", 3, False),
    ("late_party_member", 4, False), ("foreign_party_member", 4, False),
    ("session_before_signup", 3, False), ("attempt_outside_session", 3, False),
])
def test_historical_three_character_availability_and_actual_party_integrity(
    batch_users, monkeypatch, case, character_count, allowed,
):
    user = batch_users[0]
    with engine.begin() as connection:
        set_fixture_character_count(connection, user, character_count)
        start, _ = save_valid_historical_party(connection, user)
        first = start + timedelta(seconds=30)
        if case in ("just_before_first", "at_first", "after_first", "late_party_member"):
            offset = -1 if case == "just_before_first" else 0 if case == "at_first" else 1
            connection.execute(text("UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid AND character_id=3"),
                               dict(uid=user.user_id, at=first + timedelta(microseconds=offset)))
        elif case == "foreign_party_member":
            other = batch_users[1].user_id
            connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id=3"), dict(uid=other))
            connection.execute(text("UPDATE ops.user_characters SET user_id=:other WHERE user_id=:uid AND character_id=3"),
                               dict(uid=user.user_id, other=other))
        elif case == "session_before_signup":
            connection.execute(text("UPDATE ops.sessions SET started_at=:at WHERE user_id=:uid"),
                               dict(uid=user.user_id, at=user.signup_at - timedelta(microseconds=1)))
        elif case == "attempt_outside_session":
            connection.execute(text("UPDATE ops.sessions SET ended_at=:at WHERE user_id=:uid"),
                               dict(uid=user.user_id, at=first + timedelta(seconds=1)))
        if case in ("late_party_member", "foreign_party_member"):
            assert connection.execute(text("""SELECT COUNT(*) FROM ops.user_characters
                WHERE user_id=:uid AND acquired_at<:first"""), dict(uid=user.user_id, first=first)).scalar_one() == 3
        before = preflight_fixture_state(connection, batch_users, user)
    if allowed:
        assert_preflight_passes_without_running_analysis(batch_users, monkeypatch)
    else:
        owner = Mock(side_effect=AssertionError("invalid historical party must not reach owner"))
        monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
        with pytest.raises(RuntimeError, match="phase=preflight") as caught:
            service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
        assert "invalid initial character ownership/acquisition/history" in str(caught.value)
        assert "confirmed_committed_user_ids=[]" in str(caught.value)
        owner.assert_not_called()
    with engine.connect() as connection:
        assert preflight_fixture_state(connection, batch_users, user) == before


@pytest.mark.parametrize("problem", [
    "zero", "before_signup", "before_release", "after_bootstrap", "invalid_owned_id", "signup_mismatch",
    "party_ownership", "session_before_signup",
])
def test_preflight_rejects_invalid_characters_and_historical_ownership_before_owners(
    batch_users, monkeypatch, problem,
):
    user = batch_users[0]
    with engine.begin() as connection:
        if problem != "party_ownership":
            connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id=3"),
                               dict(uid=user.user_id))
        if problem == "zero":
            connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid"), dict(uid=user.user_id))
        elif problem == "before_signup":
            connection.execute(text("UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, at=user.signup_at - timedelta(seconds=1)))
        elif problem == "before_release":
            connection.execute(text("UPDATE ops.user_characters SET character_id=8 WHERE user_id=:uid AND character_id=2"),
                               dict(uid=user.user_id))
        elif problem == "after_bootstrap":
            connection.execute(text("UPDATE ops.user_characters SET acquired_at=:at WHERE user_id=:uid AND character_id=2"),
                               dict(uid=user.user_id, at=ANALYSIS_START + timedelta(seconds=1)))
        elif problem == "invalid_owned_id":
            connection.execute(text("UPDATE ops.user_characters SET user_character_id=:id WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, id=-user.user_id))
        elif problem == "signup_mismatch":
            connection.execute(text("UPDATE ops.users SET signup_at=:at WHERE user_id=:uid"),
                               dict(uid=user.user_id, at=user.signup_at - timedelta(days=1)))
        elif problem == "party_ownership":
            save_valid_historical_party(connection, user)
            other = batch_users[1].user_id
            connection.execute(text("DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id=1"), dict(uid=other))
            connection.execute(text("UPDATE ops.user_characters SET user_id=:other WHERE user_id=:uid AND character_id=1"),
                               dict(uid=user.user_id, other=other))
        else:
            connection.execute(text("""INSERT INTO ops.sessions(user_id,game_version_id,platform,started_at,ended_at,end_reason)
                VALUES (:uid,4,'android',:start,:end,'logout')"""),
                dict(uid=user.user_id, start=user.signup_at - timedelta(seconds=1),
                     end=user.signup_at + timedelta(minutes=5)))
        before = counts(connection, batch_users)
    owner = Mock(side_effect=AssertionError("invalid bootstrap must not run an Analysis owner"))
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", owner)
    with pytest.raises(RuntimeError, match="phase=preflight") as caught:
        service.generate_and_save_analysis_batch(batch_users, batch_seed=42)
    expected = ("initial bootstrap is incomplete" if problem == "zero" else
                "initial user/profile differs" if problem == "signup_mismatch" else
                "invalid initial character ownership/acquisition/history")
    assert expected in str(caught.value)
    assert "confirmed_committed_user_ids=[]" in str(caught.value)
    owner.assert_not_called()
    with engine.connect() as connection:
        assert counts(connection, batch_users) == before


def test_actual_seed_42_user_71_passes_preflight_without_running_analysis(monkeypatch):
    if not (engine.url.database or "").startswith(("gameops_verify_", "gameops_test_")):
        pytest.fail("full MVP fixture requires an isolated test database")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM ops.users")).scalar_one() == 0
        sequence_name = connection.execute(text("SELECT PG_GET_SERIAL_SEQUENCE('ops.users','user_id')")).scalar_one()
        sequence_state = connection.execute(text(f"SELECT last_value,is_called FROM {sequence_name}")).mappings().one()
    try:
        users = service.generate_initial_data(seed=42)
        assert len(users) == 100 and all(isinstance(user, GeneratedUser) for user in users)
        with engine.connect() as connection:
            before = counts(connection, users)
            characters = connection.execute(text("""SELECT m.character_code,c.acquisition_source,c.acquired_at
                FROM ops.user_characters c JOIN ops.characters m USING(character_id)
                WHERE c.user_id=71""")).all()
            assert characters == [("ARON", "tutorial", users[70].signup_at)]
            assert characters[0].acquired_at <= ANALYSIS_START
        assert_preflight_passes_without_running_analysis(users, monkeypatch)
        with engine.connect() as connection:
            assert counts(connection, users) == before
    finally:
        with engine.begin() as connection:
            delete_fixture_users(connection, list(range(1, 101)))
            assert connection.execute(text("""SELECT count(*) FROM ops.historical_payment_grant_snapshots h
                JOIN ops.payments p USING(payment_id) WHERE p.user_id BETWEEN 1 AND 100""")).scalar_one() == 0
            assert connection.execute(text("SELECT count(*) FROM ops.payments WHERE user_id BETWEEN 1 AND 100")).scalar_one() == 0
            connection.execute(text("SELECT SETVAL(CAST(:sequence_name AS regclass),:last_value,:is_called)"),
                               dict(sequence_name=sequence_name, last_value=sequence_state["last_value"],
                                    is_called=sequence_state["is_called"]))
