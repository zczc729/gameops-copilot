"""실제 PostgreSQL에서 환불 조회를 검증한다. 표본과 원장 변경은 모두 rollback한다.

루트 conftest의 DB 사전 검증을 사용한다. 실행 시 새로 준비한 격리 DB를
POSTGRES_DB로 명시해야 하며, 이 모듈은 DB/스키마 생성이나 제약 해제를 하지 않는다.
"""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from importlib import import_module
import random
import re
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import event, inspect, text
from sqlalchemy.dialects import postgresql

from src import db_tables
from src.db_tables import refunds
from src.database import engine
from src.models.refund_models import (
    RefundPaymentContext,
    PreparedRefundRequest,
)
from src.repositories.refund_repository import (
    insert_refund_request,
    mark_refund_completed_with_connection,
    insert_refund_revoke_transactions_with_connection,
)

PAID_AT = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)

KST = timezone(timedelta(hours=9))

REQUESTED_AT = datetime(2026, 9, 25, 14, 0, tzinfo=KST)
COMPLETED_AT = REQUESTED_AT + timedelta(hours=24)


@pytest.fixture
def refund_payment():
    assert (engine.url.database or "").startswith(("gameops_test_", "gameops_verify_"))
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            ids = [
                8_000_000_000_000_000_000 + uuid4().int % 1_000_000_000_000_000_000
                for _ in range(2)
            ]
            for user_id in ids:
                connection.execute(
                    text("""
                    INSERT INTO ops.users (user_id, signup_at, platform, current_stage_id, created_at)
                    VALUES (:uid, :at, 'ios', 1, :at)
                """),
                    dict(uid=user_id, at=PAID_AT - timedelta(days=30)),
                )
                connection.execute(
                    text("""
                    INSERT INTO simulation.user_profiles
                        (user_id, player_type, payer_profile, login_probability,
                         failure_sensitivity, crash_sensitivity, random_seed)
                    VALUES (:uid, 'normal', 'middle', 0.5, 0.5, 0.5, 42)
                """),
                    dict(uid=user_id),
                )
            product = connection.execute(text("""
                SELECT product_id, product_type, product_code, price_krw, grant_diamonds
                FROM ops.products WHERE product_code = 'DIAMOND_SMALL'
            """)).mappings().one()
            context = SimpleNamespace(
                connection=connection,
                transaction=transaction,
                user_id=ids[0],
                other_user_id=ids[1],
                product=product,
            )
            context.payment_id = insert_payment(context)
            yield context
        finally:
            transaction.rollback()


def insert_payment(context, status="succeeded", user_id=None):
    return context.connection.execute(
        text("""
        INSERT INTO ops.payments
            (user_id, product_id, paid_at, amount_krw, status, provider_reference)
        VALUES (:uid, :product, :at, :amount, :status, :reference) RETURNING payment_id
    """),
        dict(
            uid=context.user_id if user_id is None else user_id,
            product=context.product["product_id"],
            at=PAID_AT,
            amount=context.product["price_krw"],
            status=status,
            reference="refund-context-" + uuid4().hex,
        ),
    ).scalar_one()


def ledger(
    context,
    amount,
    resource="diamond",
    kind="payment_grant",
    reference_type="payment",
    reference_id=None,
    user_id=None,
):
    context.connection.execute(
        text("""
        INSERT INTO ops.resource_transactions
            (user_id, resource_type, amount_delta, transaction_type,
             reference_type, reference_id, occurred_at)
        VALUES (:uid, :resource, :amount, :kind, :reference_type, :reference_id, :at)
    """),
        dict(
            uid=context.user_id if user_id is None else user_id,
            resource=resource,
            amount=amount,
            kind=kind,
            reference_type=reference_type,
            reference_id=context.payment_id if reference_id is None else reference_id,
            at=PAID_AT,
        ),
    )


def insert_refund(context, status="completed", amount=100, payment_id=None):
    return context.connection.execute(
        text("""
        INSERT INTO ops.refunds
            (payment_id, requested_at, completed_at, amount_krw, reason, status)
        VALUES (:pid, :at, :completed, :amount, 'purchase_regret', :status)
        RETURNING refund_id
    """),
        dict(
            pid=context.payment_id if payment_id is None else payment_id,
            at=PAID_AT,
            completed=PAID_AT if status == "completed" else None,
            amount=amount,
            status=status,
        ),
    ).scalar_one()


def fetch(context, **overrides):
    # 지연 import로 production import 오류가 다른 테스트 모듈 수집까지 막지 않게 한다.
    # 테이블을 주입하거나 import 오류를 숨기지 않는다.
    repository = import_module("src.repositories.refund_repository")
    arguments = dict(
        connection=context.connection,
        user_id=context.user_id,
        payment_id=context.payment_id,
    )
    arguments.update(overrides)
    return repository.fetch_refund_payment_context(**arguments)


@pytest.mark.parametrize(
    "name,schema,columns",
    [
        (
            "payments",
            "ops",
            {"payment_id", "user_id", "product_id", "amount_krw", "paid_at", "status"},
        ),
        ("products", "ops", {"product_id", "product_type", "product_code"}),
        ("user_profiles", "simulation", {"user_id", "payer_profile"}),
        ("refunds", "ops", {"refund_id", "payment_id", "amount_krw", "status"}),
        (
            "resource_transactions",
            "ops",
            {
                "user_id",
                "resource_type",
                "amount_delta",
                "transaction_type",
                "reference_type",
                "reference_id",
            },
        ),
    ],
)
def test_repository_tables_match_actual_schema(name, schema, columns):
    table = getattr(db_tables, name)
    assert table.name == name and table.schema == schema
    with engine.connect() as connection:
        actual = {
            column["name"]
            for column in inspect(connection).get_columns(name, schema=schema)
        }
    assert set(table.c.keys()) == actual
    assert columns <= actual


def test_fetch_basic_payment_and_zero_refund_totals(refund_payment):
    context = refund_payment
    ledger(context, 73)
    result = fetch(context)
    assert isinstance(result, RefundPaymentContext)
    assert asdict(result) == dict(
        user_id=context.user_id,
        payment_id=context.payment_id,
        product_id=context.product["product_id"],
        amount_krw=context.product["price_krw"],
        paid_at=PAID_AT,
        payment_status="succeeded",
        product_type=context.product["product_type"],
        product_code="DIAMOND_SMALL",
        payer_profile="middle",
        granted_resources={"diamond": 73},
        reserved_refund_amount_krw=0,
        completed_refund_amount_krw=0,
        revoked_resources={},
    )


def test_grants_aggregate_actual_ledger_instead_of_product_or_balance(refund_payment):
    context = refund_payment
    ledger(context, 23)
    ledger(context, 50)
    ledger(context, 17, resource="gold")
    ledger(context, 1000, kind="initial_balance")
    ledger(context, 2, kind="admin_adjustment")
    ledger(context, 200, reference_type="unrelated")
    other_payment = insert_payment(context)
    ledger(context, 300, reference_id=other_payment)
    assert context.product["grant_diamonds"] != 73
    result = fetch(context)
    assert result.granted_resources == {"diamond": 73, "gold": 17}
    assert result.revoked_resources == {}


@pytest.mark.parametrize(
    "status,reserved,completed",
    [
        ("requested", 100, 0),
        ("approved", 100, 0),
        ("completed", 100, 100),
        ("rejected", 0, 0),
    ],
)
def test_refund_status_totals(refund_payment, status, reserved, completed):
    ledger(refund_payment, 100)
    insert_refund(refund_payment, status=status)
    result = fetch(refund_payment)
    assert result.reserved_refund_amount_krw == reserved
    assert result.completed_refund_amount_krw == completed


def test_multiple_refunds_and_ledger_rows_do_not_multiply_join_totals(refund_payment):
    context = refund_payment
    ledger(context, 40)
    ledger(context, 60)
    ledger(context, 50, resource="gold")
    first = insert_refund(context, amount=100)
    second = insert_refund(context, amount=200)
    insert_refund(context, status="requested", amount=300)
    insert_refund(context, status="approved", amount=400)
    insert_refund(context, status="rejected", amount=context.product["price_krw"])
    for refund_id, diamond, gold in ((first, 10, 4), (second, 20, 6)):
        ledger(
            context,
            -diamond,
            reference_type="refund",
            reference_id=refund_id,
            kind="refund_revoke",
        )
        ledger(
            context,
            -gold,
            resource="gold",
            reference_type="refund",
            reference_id=refund_id,
            kind="refund_revoke",
        )
    ledger(
        context, -5, reference_type="refund", reference_id=first, kind="refund_revoke"
    )
    # reference_id가 같아도 종류가 다른 행과 다른 결제의 회수는 제외한다.
    ledger(
        context, -1, reference_type="payment", reference_id=first, kind="refund_revoke"
    )
    ledger(
        context,
        -1,
        reference_type="refund",
        reference_id=first,
        kind="admin_adjustment",
    )
    other_payment = insert_payment(context, user_id=context.other_user_id)
    other_refund = insert_refund(context, payment_id=other_payment)
    ledger(context, 50, user_id=context.other_user_id, reference_id=other_payment)
    ledger(
        context,
        -40,
        user_id=context.other_user_id,
        reference_type="refund",
        reference_id=other_refund,
        kind="refund_revoke",
    )
    result = fetch(context)
    assert result.granted_resources == {"diamond": 100, "gold": 50}
    assert result.reserved_refund_amount_krw == 1000
    assert result.completed_refund_amount_krw == 300
    assert result.revoked_resources == {"diamond": 35, "gold": 10}


def test_exact_grant_and_refund_limits_are_accepted(refund_payment):
    context = refund_payment
    ledger(context, 100)
    refund_id = insert_refund(context, amount=context.product["price_krw"])
    ledger(
        context,
        -100,
        kind="refund_revoke",
        reference_type="refund",
        reference_id=refund_id,
    )
    result = fetch(context)
    assert result.revoked_resources == result.granted_resources == {"diamond": 100}
    assert (
        result.reserved_refund_amount_krw
        == result.completed_refund_amount_krw
        == context.product["price_krw"]
    )


@pytest.mark.parametrize(
    "case,message",
    [
        ("over_revoke", "Revoked resources exceed granted resources"),
        ("cumulative_over_revoke", "Revoked resources exceed granted resources"),
        ("ungranted_resource", "Revoked resources exceed granted resources"),
        ("wrong_grant_owner", "Invalid payment grant transactions"),
        ("negative_grant", "Invalid payment grant transactions"),
        ("wrong_revoke_owner", "Invalid refund revoke transactions"),
        ("positive_revoke", "Invalid refund revoke transactions"),
        ("requested_revoke", "Invalid refund revoke transactions"),
        ("approved_revoke", "Invalid refund revoke transactions"),
        ("rejected_revoke", "Invalid refund revoke transactions"),
    ],
)
def test_inconsistent_ledger_is_rejected_without_disabling_db_constraints(
    refund_payment, case, message
):
    context = refund_payment
    ledger(context, 100)
    # 정상 잔액을 별도로 마련해 잔액 trigger와 결제별 원장 검증을 구분한다.
    ledger(context, 500, kind="initial_balance")
    ledger(context, 500, resource="gold", kind="initial_balance")
    ledger(context, 500, user_id=context.other_user_id, kind="initial_balance")
    if case == "wrong_grant_owner":
        ledger(context, 1, user_id=context.other_user_id)
    elif case == "negative_grant":
        ledger(context, -1)
    else:
        status = (
            case.removesuffix("_revoke")
            if case
            in (
                "requested_revoke",
                "approved_revoke",
                "rejected_revoke",
            )
            else "completed"
        )
        refund_id = insert_refund(context, status=status)
        if case == "cumulative_over_revoke":
            first_refund = insert_refund(context)
            ledger(
                context,
                -60,
                kind="refund_revoke",
                reference_type="refund",
                reference_id=first_refund,
            )
        ledger(
            context,
            1 if case == "positive_revoke" else -101 if case == "over_revoke" else -1,
            resource="gold" if case == "ungranted_resource" else "diamond",
            user_id=(
                context.other_user_id
                if case == "wrong_revoke_owner"
                else context.user_id
            ),
            kind="refund_revoke",
            reference_type="refund",
            reference_id=refund_id,
        )
        if case == "cumulative_over_revoke":
            ledger(
                context,
                -40,
                kind="refund_revoke",
                reference_type="refund",
                reference_id=refund_id,
            )
    with pytest.raises(ValueError, match=message):
        fetch(context)


def test_succeeded_payment_requires_actual_grants(refund_payment):
    with pytest.raises(ValueError, match="Succeeded payment has no grant transactions"):
        fetch(refund_payment)


@pytest.mark.parametrize("status", ["failed", "cancelled"])
@pytest.mark.parametrize("has_grant", [False, True])
def test_non_succeeded_payment_grant_consistency(refund_payment, status, has_grant):
    context = refund_payment
    context.connection.execute(
        text("UPDATE ops.payments SET status=:status WHERE payment_id=:pid"),
        dict(status=status, pid=context.payment_id),
    )
    if has_grant:
        ledger(context, 1)
        with pytest.raises(
            ValueError, match="Non-succeeded payment has grant transactions"
        ):
            fetch(context)
    else:
        result = fetch(context)
        assert result.payment_status == status
        assert result.granted_resources == result.revoked_resources == {}
        assert (
            result.reserved_refund_amount_krw == result.completed_refund_amount_krw == 0
        )


def test_missing_payment_is_rejected(refund_payment):
    # 큰 사용자 ID를 미존재 결제 ID로 사용하며 실제 미존재 여부도 확인한다.
    missing_id = refund_payment.other_user_id
    assert (
        refund_payment.connection.execute(
            text("SELECT count(*) FROM ops.payments WHERE payment_id=:pid"),
            dict(pid=missing_id),
        ).scalar_one()
        == 0
    )
    with pytest.raises(ValueError, match="Payment not found"):
        fetch(refund_payment, payment_id=missing_id)


def test_other_users_payment_is_rejected(refund_payment):
    ledger(refund_payment, 100)
    with pytest.raises(ValueError, match="Payment does not belong to the user"):
        fetch(refund_payment, user_id=refund_payment.other_user_id)


@pytest.mark.parametrize("field", ["user_id", "payment_id"])
@pytest.mark.parametrize("value", [0, -1, -9223372036854775808])
def test_nonpositive_ids_are_rejected_before_any_sql(
    refund_payment, monkeypatch, field, value
):
    execute = Mock(wraps=refund_payment.connection.execute)
    monkeypatch.setattr(refund_payment.connection, "execute", execute)
    with pytest.raises(ValueError, match=field + " must be greater than 0"):
        fetch(refund_payment, **{field: value})
    execute.assert_not_called()


def snapshot(context):
    connection = context.connection
    result = {}
    for table in (
        "ops.users",
        "simulation.user_profiles",
        "ops.payments",
        "ops.resource_transactions",
        "ops.user_resources",
    ):
        result[table] = connection.execute(
            text(
                "SELECT * FROM "
                + table
                + " WHERE user_id IN (:uid,:other) ORDER BY 1,2"
            ),
            dict(uid=context.user_id, other=context.other_user_id),
        ).all()
    result["refunds"] = connection.execute(
        text("""
        SELECT * FROM ops.refunds WHERE payment_id=:pid ORDER BY refund_id
    """),
        dict(pid=context.payment_id),
    ).all()
    return result


@pytest.mark.parametrize("invalid_ledger", [False, True])
def test_fetch_is_read_only_and_does_not_control_transaction_or_rng(
    refund_payment, monkeypatch, invalid_ledger
):
    context = refund_payment
    ledger(context, 100)
    refund_id = insert_refund(context)
    ledger(
        context,
        1 if invalid_ledger else -10,
        kind="refund_revoke",
        reference_type="refund",
        reference_id=refund_id,
    )
    before = snapshot(context)
    rng_state = random.getstate()
    statements = []

    def only_select(
        connection, cursor, statement, parameters, execution_context, executemany
    ):
        assert statement.lstrip().upper().startswith("SELECT ")
        assert not re.search(
            r"\b(random|setseed|nextval)\s*\(|\bFOR\s+(UPDATE|SHARE)\b", statement, re.I
        )
        statements.append(statement)

    def forbidden(*args, **kwargs):
        pytest.fail("fetch must not write, control transactions, or use RNG")

    connection = context.connection
    event.listen(connection, "before_cursor_execute", only_select)
    try:
        with monkeypatch.context() as guarded:
            for method in ("commit", "rollback", "begin", "begin_nested"):
                guarded.setattr(connection, method, forbidden)
            for method in ("commit", "rollback"):
                guarded.setattr(type(context.transaction), method, forbidden)
            for owner in (random, random.Random, random.SystemRandom):
                for method in (
                    "random",
                    "getrandbits",
                    "randrange",
                    "randint",
                    "choice",
                    "choices",
                    "sample",
                    "shuffle",
                    "uniform",
                    "seed",
                ):
                    guarded.setattr(owner, method, forbidden)
            if invalid_ledger:
                with pytest.raises(
                    ValueError, match="Invalid refund revoke transactions"
                ):
                    fetch(context)
            else:
                result = fetch(context)
                assert result.revoked_resources == {"diamond": 10}
    finally:
        event.remove(connection, "before_cursor_execute", only_select)
    assert statements
    assert context.transaction.is_active
    assert connection.get_transaction() is context.transaction
    assert random.getstate() == rng_state
    assert snapshot(context) == before


@pytest.fixture
def prepared_request():
    return PreparedRefundRequest(
        user_id=6,
        payment_id=1,
        refund_source="payment_error",
        reason="payment_error",
        amount_krw=1200,
        requested_at=REQUESTED_AT,
        review_status="requested",
        completion_candidate_at=None,
    )


@pytest.mark.parametrize(
    ("review_status", "completion_candidate_at"),
    [
        ("requested", None),
        ("approved", None),
        ("approved", COMPLETED_AT),
        ("rejected", None),
    ],
)
def test_insert_refund_request_inserts_expected_values(
    prepared_request,
    review_status,
    completion_candidate_at,
):
    # 저장 결과로 refund_id=10이 반환되도록 설정
    connection = Mock()
    connection.execute.return_value.scalar_one.return_value = 10

    request = PreparedRefundRequest(
        user_id=prepared_request.user_id,
        payment_id=prepared_request.payment_id,
        refund_source=prepared_request.refund_source,
        reason=prepared_request.reason,
        amount_krw=prepared_request.amount_krw,
        requested_at=prepared_request.requested_at,
        review_status=review_status,
        completion_candidate_at=completion_candidate_at,
    )

    result = insert_refund_request(
        connection=connection,
        prepared_request=request,
    )

    assert result == 10
    connection.execute.assert_called_once()

    # Repository가 생성한 SQLAlchemy INSERT 구문 확인
    statement = connection.execute.call_args.args[0]

    assert statement.table is refunds

    compiled = statement.compile(dialect=postgresql.dialect())

    # DB에 실제로 저장할 값만 포함하는지 검증
    assert compiled.params == {
        "payment_id": 1,
        "requested_at": REQUESTED_AT,
        "amount_krw": 1200,
        "reason": "payment_error",
        "status": review_status,
    }

    # INSERT에서 생성된 refund_id를 반환하는지 확인
    assert "RETURNING ops.refunds.refund_id" in str(compiled)

    # 완료 후보 시각은 아직 DB에 저장하지 않음
    assert "completed_at" not in compiled.params
    assert "completion_candidate_at" not in compiled.params

    # Refund 테이블에 없는 계획용 필드도 제외
    assert "user_id" not in compiled.params
    assert "refund_source" not in compiled.params


def test_insert_refund_request_does_not_commit_or_rollback(
    prepared_request,
):
    connection = Mock()
    connection.execute.return_value.scalar_one.return_value = 25

    result = insert_refund_request(
        connection=connection,
        prepared_request=prepared_request,
    )

    assert result == 25

    # 트랜잭션의 소유자는 상위 Service
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_insert_refund_request_propagates_database_error(
    prepared_request,
):
    connection = Mock()
    connection.execute.side_effect = RuntimeError("Database insert failed")

    with pytest.raises(
        RuntimeError,
        match="Database insert failed",
    ):
        insert_refund_request(
            connection=connection,
            prepared_request=prepared_request,
        )

    # Repository가 DB 오류를 숨기거나 자체 rollback하지 않음
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


KST = timezone(timedelta(hours=9))
COMPLETED_AT = datetime(2026, 9, 27, 15, 0, tzinfo=KST)


@pytest.fixture
def connection():
    connection = Mock()
    connection.execute.return_value.scalar_one_or_none.return_value = 42
    return connection


def test_mark_refund_completed_updates_expected_values(connection):
    # 정상적으로 환불 ID가 반환되는지 확인한다.
    result = mark_refund_completed_with_connection(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    assert result == 42
    connection.execute.assert_called_once()

    # SQLAlchemy가 생성한 UPDATE 구문을 검증한다.
    statement = connection.execute.call_args.args[0]

    compiled = statement.compile(
        dialect=postgresql.dialect()
    )

    sql = str(compiled)
    params = list(compiled.params.values())

    # ops.refunds 테이블 UPDATE
    assert "UPDATE ops.refunds" in sql

    # 승인된 환불만 완료 처리
    assert "ops.refunds.status =" in sql
    assert "approved" in params

    # 완료 시각은 요청 시각 이상이어야 함
    assert "ops.refunds.requested_at <=" in sql

    # 환불 ID 조건
    assert "ops.refunds.refund_id =" in sql
    assert 42 in params

    # 변경될 값
    assert "completed" in params
    assert params.count(COMPLETED_AT) == 2

    # 변경된 환불 ID 반환
    assert "RETURNING ops.refunds.refund_id" in sql


@pytest.mark.parametrize(
    "refund_id",
    [0, -1, -100],
)
def test_mark_refund_completed_rejects_invalid_id(
    connection,
    refund_id,
):
    # 0 이하의 환불 ID는 DB 접근 전에 거부한다.
    with pytest.raises(ValueError, match="Invalid refund_id"):
        mark_refund_completed_with_connection(
            connection=connection,
            refund_id=refund_id,
            completed_at=COMPLETED_AT,
        )

    connection.execute.assert_not_called()


def test_mark_refund_completed_rejects_no_updated_row(connection):
    # 환불이 없거나, approved가 아니거나,
    # completed_at이 requested_at보다 빠른 경우를 모의한다.
    connection.execute.return_value.scalar_one_or_none.return_value = None

    with pytest.raises(ValueError, match="cannot be completed"):
        mark_refund_completed_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    connection.execute.assert_called_once()


def test_mark_refund_completed_does_not_commit_or_rollback(connection):
    result = mark_refund_completed_with_connection(
        connection=connection,
        refund_id=42,
        completed_at=COMPLETED_AT,
    )

    assert result == 42

    # 트랜잭션은 상위 Service가 관리한다.
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_mark_refund_completed_propagates_database_error(connection):
    connection.execute.side_effect = RuntimeError(
        "Database update failed"
    )

    with pytest.raises(RuntimeError, match="Database update failed"):
        mark_refund_completed_with_connection(
            connection=connection,
            refund_id=42,
            completed_at=COMPLETED_AT,
        )

    # 오류를 숨기거나 트랜잭션을 종료하지 않는다.
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()



KST = timezone(timedelta(hours=9))
OCCURRED_AT = datetime(2026, 9, 27, 15, 0, tzinfo=KST)


@pytest.fixture
def revoke_connection():
    return Mock()


@pytest.mark.parametrize(
    ("revoked_resources", "expected_rows"),
    [
        (
            {"diamond": 60},
            [
                ("diamond", -60),
            ],
        ),
        (
            {"diamond": 60, "gacha_ticket": 2},
            [
                ("diamond", -60),
                ("gacha_ticket", -2),
            ],
        ),
        (
            {},
            [],
        ),
    ],
)
def test_insert_refund_revoke_transactions_success(
    revoke_connection,
    revoked_resources,
    expected_rows,
):
    result = insert_refund_revoke_transactions_with_connection(
        connection=revoke_connection,
        user_id=6,
        refund_id=42,
        revoked_resources=revoked_resources,
        occurred_at=OCCURRED_AT,
    )

    assert result == len(expected_rows)
    assert revoke_connection.execute.call_count == len(expected_rows)

    # 실제 실행 요청된 INSERT 문을 검증
    for call, (resource_type, amount_delta) in zip(
        revoke_connection.execute.call_args_list,
        expected_rows,
    ):
        statement = call.args[0]

        assert statement.table.schema == "ops"
        assert statement.table.name == "resource_transactions"

        compiled = statement.compile(
            dialect=postgresql.dialect()
        )

        params = compiled.params

        assert params["user_id"] == 6
        assert params["resource_type"] == resource_type
        assert params["amount_delta"] == amount_delta
        assert params["transaction_type"] == "refund_revoke"
        assert params["reference_type"] == "refund"
        assert params["reference_id"] == 42
        assert params["occurred_at"] == OCCURRED_AT

        # 트리거와 DB가 처리하는 컬럼은 직접 지정하지 않음
        assert "balance_after" not in params
        assert "resource_transaction_id" not in params
        assert "session_id" not in params

    revoke_connection.commit.assert_not_called()
    revoke_connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    ("user_id", "refund_id", "error_message"),
    [
        (0, 42, "Invalid user_id"),
        (-1, 42, "Invalid user_id"),
        (6, 0, "Invalid refund_id"),
        (6, -1, "Invalid refund_id"),
    ],
)
def test_insert_refund_revoke_transactions_invalid_identifier(
    revoke_connection,
    user_id,
    refund_id,
    error_message,
):
    with pytest.raises(ValueError, match=error_message):
        insert_refund_revoke_transactions_with_connection(
            connection=revoke_connection,
            user_id=user_id,
            refund_id=refund_id,
            revoked_resources={"diamond": 60},
            occurred_at=OCCURRED_AT,
        )

    # 잘못된 ID라면 INSERT하지 않는다.
    revoke_connection.execute.assert_not_called()


@pytest.mark.parametrize(
    "revoked_resources",
    [
        {"diamond": 0},
        {"diamond": -10},
        {"diamond": 60, "gacha_ticket": 0},
        {"diamond": 60, "gacha_ticket": -2},
    ],
)
def test_insert_refund_revoke_transactions_invalid_amount(
    revoke_connection,
    revoked_resources,
):
    with pytest.raises(
        ValueError,
        match="Invalid refund revoke amount",
    ):
        insert_refund_revoke_transactions_with_connection(
            connection=revoke_connection,
            user_id=6,
            refund_id=42,
            revoked_resources=revoked_resources,
            occurred_at=OCCURRED_AT,
        )

    # 모든 입력값을 먼저 검증하므로
    # 뒤쪽 재화가 잘못됐더라도 INSERT는 0건이어야 한다.
    revoke_connection.execute.assert_not_called()


def test_insert_refund_revoke_transactions_database_error(
    revoke_connection,
):
    revoke_connection.execute.side_effect = RuntimeError(
        "Database insert failed"
    )

    with pytest.raises(RuntimeError, match="Database insert failed"):
        insert_refund_revoke_transactions_with_connection(
            connection=revoke_connection,
            user_id=6,
            refund_id=42,
            revoked_resources={"diamond": 60},
            occurred_at=OCCURRED_AT,
        )

    revoke_connection.execute.assert_called_once()

    # Repository에서는 트랜잭션을 종료하지 않는다.
    revoke_connection.commit.assert_not_called()
    revoke_connection.rollback.assert_not_called()


def test_insert_refund_revoke_transactions_second_insert_error(
    revoke_connection,
):
    # 첫 번째 INSERT는 성공하지만 두 번째 INSERT에서 오류 발생
    revoke_connection.execute.side_effect = [
        Mock(),
        RuntimeError("Second insert failed"),
    ]

    with pytest.raises(RuntimeError, match="Second insert failed"):
        insert_refund_revoke_transactions_with_connection(
            connection=revoke_connection,
            user_id=6,
            refund_id=42,
            revoked_resources={
                "diamond": 60,
                "gacha_ticket": 2,
            },
            occurred_at=OCCURRED_AT,
        )

    assert revoke_connection.execute.call_count == 2

    # Repository는 오류를 전파한다.
    # 최종 롤백은 상위 트랜잭션에서 담당한다.
    revoke_connection.commit.assert_not_called()
    revoke_connection.rollback.assert_not_called()


def test_insert_refund_revoke_transactions_does_not_mutate_input(
    revoke_connection,
):
    revoked_resources = {
        "diamond": 60,
        "gacha_ticket": 2,
    }

    result = insert_refund_revoke_transactions_with_connection(
        connection=revoke_connection,
        user_id=6,
        refund_id=42,
        revoked_resources=revoked_resources,
        occurred_at=OCCURRED_AT,
    )

    assert result == 2

    # 함수 호출 이후에도 입력값은 양수 수량 그대로 유지
    assert revoked_resources == {
        "diamond": 60,
        "gacha_ticket": 2,
    }
