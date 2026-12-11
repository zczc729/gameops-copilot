"""100명 Batch의 호출 계약, commit 후 판정 및 실패/재실행 거부를 검증한다."""

import random
from dataclasses import asdict, replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from src.generation_config import ANALYSIS_START
from src.models.user_models import GeneratedUser
from src.models.session_models import SessionUserProfile
from src.services import data_generation_service as service


RANDOM_CLASS = random.Random


@pytest.fixture
def batch(monkeypatch):
    users = [GeneratedUser(
        user_id=uid, signup_at=ANALYSIS_START - timedelta(days=30), platform="ios",
        account_level=1, account_exp_total=0, current_power=900, current_stage_id=3,
        player_type="normal", payer_profile=("non_payer" if uid <= 90 else
                                           "low" if uid <= 96 else "middle" if uid <= 99 else "high"),
        login_probability=.82, failure_sensitivity=.5, crash_sensitivity=.5, random_seed=420000 + uid,
    ) for uid in range(1, 101)]
    rows = [dict(asdict(user), has_activity=False, resource_count=4, eligible_character_count=3,
                 has_invalid_character_acquisition=False, has_invalid_character_history=False) for user in users]
    engine, guard, verification = MagicMock(), MagicMock(), MagicMock()
    guard_transaction = engine.begin.return_value
    guard_transaction.__enter__.return_value = guard
    guard_transaction.__exit__.return_value = False
    engine.connect.return_value.__enter__.return_value = verification
    lock = Mock()
    lock.scalar_one.return_value = True
    preflight = Mock()
    preflight.mappings.return_value.all.return_value = rows
    guard.execute.side_effect = lambda query, *args: lock if "pg_try_advisory" in str(query) else preflight
    setup = SimpleNamespace(users=users, rows=rows, engine=engine, guard=guard, verification=verification,
                            lock=lock, commits=[], rng_states=[], guard_transaction=guard_transaction)
    def run_owner(**kwargs):
        profile = kwargs["user_profile"]
        rng = RANDOM_CLASS(profile.random_seed)
        setup.rng_states.append((profile.user_id, rng.random(), rng.getstate()))
        setup.commits.append(profile.user_id)
    setup.owner = Mock(side_effect=run_owner)
    setup.selector = Mock(wraps=service.select_required_refund_target_user_ids)
    setup.eligible = Mock(wraps=service.is_eligible_refund_payment)
    def read_payments(query, parameters):
        assert setup.commits == list(range(1, 101))
        payment_user, balance_user = setup.selector.returned_targets
        result = Mock()
        values = [dict(payment_id=501 + index, user_id=uid, paid_at=ANALYSIS_START + timedelta(days=index + 1),
                       status="succeeded", product_type=kind, product_code=code,
                       payer_profile=users[uid - 1].payer_profile)
                  for index, (uid, kind, code) in enumerate([
                      (payment_user, "diamond", "DIAMOND_SMALL"), (balance_user, "gacha_pack", "ADENA_GACHA_PACK")])]
        result.mappings.return_value.all.return_value = setup.payment_rows if hasattr(setup, "payment_rows") else values
        return result
    verification.execute.side_effect = read_payments
    selector = service.select_required_refund_target_user_ids
    def select(profiles, rng):
        setup.selector.returned_targets = selector(profiles, rng)
        return setup.selector.returned_targets
    setup.selector.side_effect = select
    monkeypatch.setattr(service, "engine", engine)
    monkeypatch.setattr(service, "generate_and_save_user_analysis_period", setup.owner)
    monkeypatch.setattr(service, "select_required_refund_target_user_ids", setup.selector)
    monkeypatch.setattr(service, "is_eligible_refund_payment", setup.eligible)
    setup.masters = {}
    for name, value in [("fetch_stage_configs_by_id", {}), ("fetch_required_exp_by_level", {}),
                        ("fetch_character_configs_by_id", {}), ("fetch_game_versions", [])]:
        setup.masters[name] = Mock(return_value=value)
        monkeypatch.setattr(service, name, setup.masters[name])
    setup.run = lambda **kwargs: service.generate_and_save_analysis_batch(setup.users, batch_seed=42, **kwargs)
    return setup


def test_hundred_owners_only_two_required_sources_and_committed_payment_result(batch):
    result = batch.run()
    payment_user, balance_user = batch.selector.returned_targets
    assert payment_user != balance_user
    assert result == {"payment_error": (payment_user, 501), "balance_complaint": (balance_user, 502)}
    assert batch.owner.call_count == 100
    for user, invocation in zip(batch.users, batch.owner.call_args_list):
        args = invocation.kwargs
        assert args["user_profile"] == SessionUserProfile(user.user_id, user.platform, user.player_type,
                                                         user.login_probability, user.random_seed)
        assert args["start_date"] == ANALYSIS_START.date()
        assert args["end_date"] == ANALYSIS_START.date() + timedelta(days=6)
        expected_source = {payment_user: "payment_error", balance_user: "balance_complaint"}.get(user.user_id)
        if expected_source:
            assert args["required_refund_source"] == expected_source
        else:
            assert "required_refund_source" not in args
    for lookup in batch.masters.values():
        lookup.assert_called_once_with()
    batch.selector.assert_called_once()
    assert batch.selector.call_args.args[0] == [(u.user_id, u.payer_profile) for u in batch.users]
    batch.verification.execute.assert_called_once()
    batch.guard_transaction.__exit__.assert_called_once_with(None, None, None)


@pytest.mark.parametrize("days", [7, 8, 30, 90])
def test_analysis_batch_accepts_valid_period_lengths(batch, days):
    start = ANALYSIS_START.date()
    end = start + timedelta(days=days - 1)

    result = batch.run(start_date=start, end_date=end)

    assert set(result) == {"payment_error", "balance_complaint"}
    assert batch.owner.call_count == len(batch.users)
    for invocation in batch.owner.call_args_list:
        assert invocation.kwargs["start_date"] == start
        assert invocation.kwargs["end_date"] == end
        assert (invocation.kwargs["end_date"] - invocation.kwargs["start_date"]).days + 1 == days
    parameters = batch.verification.execute.call_args.args[1]
    assert parameters["period_start"] == ANALYSIS_START
    assert parameters["period_end"] == ANALYSIS_START + timedelta(days=days)


def test_analysis_batch_rejects_reversed_period(batch, monkeypatch):
    rng = Mock(side_effect=AssertionError("invalid period must not create RNG"))
    monkeypatch.setattr(service.random, "Random", rng)

    with pytest.raises(ValueError, match="start_date must not be later than end_date"):
        batch.run(end_date=ANALYSIS_START.date() - timedelta(days=1))

    rng.assert_not_called()
    batch.engine.begin.assert_not_called()
    batch.engine.connect.assert_not_called()
    batch.selector.assert_not_called()
    batch.owner.assert_not_called()
    for lookup in batch.masters.values():
        lookup.assert_not_called()


def test_analysis_batch_preserves_default_seven_days(batch):
    first = batch.run()
    calls = list(batch.owner.call_args_list)
    rng_states = list(batch.rng_states)
    batch.owner.reset_mock()
    batch.commits.clear()
    batch.rng_states.clear()

    explicit = batch.run(end_date=ANALYSIS_START.date() + timedelta(days=6))

    assert first == explicit == {"payment_error": (91, 501), "balance_complaint": (97, 502)}
    assert batch.owner.call_args_list == calls
    assert batch.rng_states == rng_states
    expected_rng = RANDOM_CLASS(42)
    expected_targets = service.select_required_refund_target_user_ids(
        [(u.user_id, u.payer_profile) for u in batch.users], expected_rng,
    )
    assert expected_targets == (91, 97)
    assert batch.selector.call_args.args[1].getstate() == expected_rng.getstate()


@pytest.mark.parametrize("days", [8, 30, 90])
def test_required_refund_cases_are_not_repeated_by_week(batch, days):
    batch.run(end_date=ANALYSIS_START.date() + timedelta(days=days - 1))

    sources = [invocation.kwargs.get("required_refund_source")
               for invocation in batch.owner.call_args_list]
    assert sources.count("payment_error") == sources.count("balance_complaint") == 1
    assert sources.count(None) == len(batch.users) - 2
    assert batch.owner.call_count == len(batch.users)
    batch.selector.assert_called_once()
    assert batch.selector.returned_targets == (91, 97)


def test_analysis_batch_rejects_unreleased_required_product_before_rng(batch, monkeypatch):
    rng = Mock(side_effect=AssertionError("unreleased product must not create RNG"))
    monkeypatch.setattr(service.random, "Random", rng)

    with pytest.raises(ValueError, match="not released.*source=balance_complaint"):
        batch.run(end_date=ANALYSIS_START.date())

    rng.assert_not_called()
    batch.engine.begin.assert_not_called()
    batch.owner.assert_not_called()


@pytest.mark.parametrize("character_count", [1, 2, 3])
def test_batch_rng_is_separate_reproducible_and_preserves_user_seeds_and_global_rng(batch, monkeypatch, character_count):
    batch.rows[70]["eligible_character_count"] = character_count
    before = random.getstate()
    factory = Mock(side_effect=RANDOM_CLASS)
    monkeypatch.setattr(service.random, "Random", factory)
    first = batch.run()
    expected_rng = RANDOM_CLASS(42)
    from src.generators.refund_generator import select_required_refund_target_user_ids
    expected = select_required_refund_target_user_ids([(u.user_id, u.payer_profile) for u in batch.users], expected_rng)
    assert batch.selector.returned_targets == expected
    assert batch.selector.call_args.args[1].getstate() == expected_rng.getstate()
    factory.assert_called_once_with(42)
    assert [value for _, value, _ in batch.rng_states] == [RANDOM_CLASS(u.random_seed).random() for u in batch.users]
    batch.commits.clear()
    batch.rng_states.clear()
    assert batch.run() == first  # 두 독립 초기 DB snapshot을 모사한다.
    assert random.getstate() == before


@pytest.mark.parametrize("problem", ["missing", "failed", "wrong_product", "wrong_user", "before_period", "after_period", "before_release", "wrong_payer"])
def test_post_commit_validation_rejects_missing_or_ineligible_database_rows(batch, problem):
    # selector의 실제 결과를 먼저 구해 DB 반환값을 구성한다. Batch RNG와는 독립이다.
    from src.generators.refund_generator import select_required_refund_target_user_ids
    payment_user, balance_user = select_required_refund_target_user_ids([(u.user_id, u.payer_profile) for u in batch.users], RANDOM_CLASS(42))
    payment = dict(payment_id=501, user_id=payment_user, paid_at=ANALYSIS_START + timedelta(days=1),
                   status="succeeded", product_type="diamond", product_code="DIAMOND_SMALL",
                   payer_profile=batch.users[payment_user - 1].payer_profile)
    balance = dict(payment_id=502, user_id=balance_user, paid_at=ANALYSIS_START + timedelta(days=2),
                   status="succeeded", product_type="gacha_pack", product_code="ADENA_GACHA_PACK",
                   payer_profile=batch.users[balance_user - 1].payer_profile)
    changes = dict(failed=dict(status="failed"), wrong_product=dict(product_code="OTHER_PACK"),
                   wrong_user=dict(user_id=1), before_period=dict(paid_at=ANALYSIS_START - timedelta(seconds=1)),
                   after_period=dict(paid_at=ANALYSIS_START + timedelta(days=7)),
                   before_release=dict(paid_at=ANALYSIS_START + timedelta(days=1, hours=9)),
                   wrong_payer=dict(payer_profile="low"))
    if problem != "missing":
        balance.update(changes[problem])
    batch.payment_rows = [payment] if problem == "missing" else [payment, balance]
    with pytest.raises(RuntimeError, match="phase=post_commit_validation") as caught:
        batch.run()
    assert "committed eligible refund payment is missing" in str(caught.value)
    assert f"confirmed_committed_user_ids={list(range(1, 101))}" in str(caught.value)
    assert batch.owner.call_count == 100


@pytest.mark.parametrize("commit_uncertain", [False, True])
def test_middle_failure_reports_previous_commits_and_does_not_retry(batch, commit_uncertain):
    run_owner = batch.owner.side_effect
    error = SQLAlchemyError("owner transaction or commit response failed")
    def fail(**kwargs):
        if kwargs["user_profile"].user_id == 3:
            if commit_uncertain:
                batch.commits.append(3)
            raise error
        run_owner(**kwargs)
    batch.owner.side_effect = fail
    with pytest.raises(RuntimeError, match=r"confirmed_committed_user_ids=\[1, 2\]") as caught:
        batch.run()
    assert caught.value.__cause__ is error
    assert "failed_or_uncertain_user_id=3" in str(caught.value)
    assert "no automatic retry" in str(caught.value)
    assert batch.owner.call_count == 3
    batch.verification.execute.assert_not_called()


@pytest.mark.parametrize("problem", ["activity", "profile", "signup", "resources", "characters",
                                     "character_history", "missing_user", "concurrent_batch"])
def test_unsafe_preflight_refuses_before_any_owner_or_rng(batch, monkeypatch, problem):
    if problem == "activity":
        batch.rows[0]["has_activity"] = True
    elif problem == "profile":
        batch.rows[0]["payer_profile"] = "low"
    elif problem == "signup":
        batch.rows[0]["signup_at"] -= timedelta(days=1)
    elif problem == "resources":
        batch.rows[0]["resource_count"] = 3
    elif problem == "characters":
        batch.rows[0]["eligible_character_count"] = 0
    elif problem == "character_history":
        batch.rows[0].update(eligible_character_count=2, has_invalid_character_history=True)
    elif problem == "missing_user":
        batch.rows.pop()
    else:
        batch.lock.scalar_one.return_value = False
    rng = Mock(side_effect=AssertionError("preflight must finish before target RNG"))
    monkeypatch.setattr(service.random, "Random", rng)
    with pytest.raises(RuntimeError, match="phase=preflight"):
        batch.run()
    rng.assert_not_called()
    batch.owner.assert_not_called()
    batch.verification.execute.assert_not_called()


@pytest.mark.parametrize("character_count", [1, 2, 3, 4])
@pytest.mark.parametrize("flag", ["has_invalid_character_acquisition", "has_invalid_character_history"])
def test_character_integrity_is_required_at_every_count_before_target_rng(batch, monkeypatch, character_count, flag):
    batch.rows[70].update(eligible_character_count=character_count, **{flag: True})
    rng = Mock(side_effect=AssertionError("invalid preflight must not create Batch RNG"))
    monkeypatch.setattr(service.random, "Random", rng)
    with pytest.raises(RuntimeError, match="invalid initial character ownership/acquisition/history: user_id=71") as caught:
        batch.run()
    assert "confirmed_committed_user_ids=[]" in str(caught.value)
    rng.assert_not_called()
    batch.selector.assert_not_called()
    batch.owner.assert_not_called()
    batch.verification.execute.assert_not_called()


@pytest.mark.parametrize("character_count", [1, 2, 3, 4])
def test_valid_initial_characters_allow_stage_deferral_or_normal_execution(batch, character_count):
    batch.rows[70]["eligible_character_count"] = character_count
    assert set(batch.run()) == {"payment_error", "balance_complaint"}
    assert batch.owner.call_count == 100
    assert batch.owner.call_args_list[70].kwargs["user_profile"].user_id == 71
    assert "required_refund_source" not in batch.owner.call_args_list[70].kwargs


def test_zero_login_general_user_does_not_require_an_unneeded_stage_party(batch):
    batch.users[0] = replace(batch.users[0], login_probability=0.0)
    batch.rows[0].update(login_probability=0.0, eligible_character_count=1)
    assert set(batch.run()) == {"payment_error", "balance_complaint"}
    assert batch.owner.call_count == 100


@pytest.mark.parametrize("target_index", [0, 1])
@pytest.mark.parametrize("character_count", [1, 2, 3])
def test_zero_login_required_target_can_defer_stage(batch, target_index, character_count):
    from src.generators.refund_generator import select_required_refund_target_user_ids

    target = select_required_refund_target_user_ids(
        [(u.user_id, u.payer_profile) for u in batch.users], RANDOM_CLASS(42),
    )[target_index]
    batch.users[target - 1] = replace(batch.users[target - 1], login_probability=0.0)
    batch.rows[target - 1].update(login_probability=0.0, eligible_character_count=character_count)
    source = ("payment_error", "balance_complaint")[target_index]
    assert batch.run()[source][0] == target
    assert batch.owner.call_args_list[target - 1].kwargs["required_refund_source"] == source
    assert batch.owner.call_count == 100


@pytest.mark.parametrize("problem", ["count", "duplicate", "invalid_id", "seed", "period", "before_bootstrap"])
def test_invalid_batch_arguments_fail_without_database_access(batch, problem):
    kwargs = dict(users=batch.users, batch_seed=42)
    if problem == "count":
        kwargs["users"] = batch.users[:-1]
    elif problem == "duplicate":
        kwargs["users"] = batch.users[:-1] + [batch.users[0]]
    elif problem == "invalid_id":
        kwargs["users"] = [replace(batch.users[0], user_id=True)] + batch.users[1:]
    elif problem == "seed":
        kwargs["batch_seed"] = True
    elif problem == "period":
        kwargs["end_date"] = ANALYSIS_START.date() - timedelta(days=1)
    else:
        kwargs["start_date"] = ANALYSIS_START.date() - timedelta(days=1)
    with pytest.raises(ValueError):
        service.generate_and_save_analysis_batch(**kwargs)
    batch.engine.begin.assert_not_called()
