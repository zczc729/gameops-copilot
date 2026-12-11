from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import NoResultFound
from sqlalchemy.dialects import postgresql

from src.db_tables import payments, products, resource_transactions
from src.repositories.payment_repository import (
    fetch_active_payment_products,
    fetch_payment_product_grants,
    fetch_payment_product_price,
    fetch_payment_product_for_save,
    fetch_payment_session_for_save,
    fetch_user_successfully_purchased_product_ids,
    insert_payment,
    insert_payment_grant_resource_transactions,
)


def test_fetch_payment_session_for_save_locks_user_and_actual_session():
    connection = Mock(spec=Connection)
    start = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
    end = datetime(2026, 9, 30, 13, tzinfo=timezone.utc)
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = dict(
        started_at=start, ended_at=end, end_reason="crash",
    )
    connection.execute.return_value.scalar_one_or_none.return_value = 42
    assert fetch_payment_session_for_save(connection, 42, 7) == (start, end, "crash")
    user_query = connection.execute.call_args_list[0].args[0]
    user_sql = str(user_query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "ops.users.user_id = 42" in user_sql and "for update" in user_sql
    assert "ops.sessions" not in user_sql
    query = connection.execute.call_args_list[1].args[0]
    sql = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "ops.sessions.user_id = 42" in sql
    assert "ops.sessions.session_id = 7" in sql
    assert "ops.sessions.ended_at > ops.sessions.started_at" in sql
    assert "for update" in sql
    assert connection.execute.call_count == 2
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize("missing_user", [False, True])
def test_fetch_payment_session_for_save_rejects_missing_owner_or_range(missing_user):
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one_or_none.return_value = None if missing_user else 42
    connection.execute.return_value.mappings.return_value.one_or_none.return_value = None
    with pytest.raises(ValueError, match="ended session belonging"):
        fetch_payment_session_for_save(connection, 42, 7)
    assert connection.execute.call_count == (1 if missing_user else 2)
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_payment_product_for_save_uses_share_lock_without_changing_values():
    connection = Mock(spec=Connection)
    product = dict(product_id=2, is_active=False, is_repeatable=False, price_krw=4900)
    connection.execute.return_value.mappings.return_value.one.return_value = product
    result = fetch_payment_product_for_save(connection, 2)
    assert result == product and result is not product
    sql = str(connection.execute.call_args.args[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "ops.products.product_id = 2" in sql and "for share" in sql
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_payment_product_for_save_propagates_missing_product():
    connection = Mock(spec=Connection)
    connection.execute.return_value.mappings.return_value.one.side_effect = NoResultFound()
    with pytest.raises(NoResultFound):
        fetch_payment_product_for_save(connection, 99)


def test_fetch_active_payment_products_filters_and_orders():
    connection = Mock(spec=Connection)

    expected_products = [
        {"product_id": 1, "product_code": "MONTHLY_PASS", "is_active": True},
        {"product_id": 3, "product_code": "DIAMOND_SMALL", "is_active": True},
    ]

    connection.execute.return_value.mappings.return_value.all.return_value = (
        expected_products
    )

    result = fetch_active_payment_products(connection)

    assert result == expected_products
    assert result is not expected_products

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]
    compiled_sql = str(query.compile(compile_kwargs={"literal_binds": True})).lower()

    assert "where ops.products.is_active is true" in compiled_sql
    assert "order by ops.products.product_id" in compiled_sql

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_active_payment_products_returns_empty_list():
    connection = Mock(spec=Connection)
    connection.execute.return_value.mappings.return_value.all.return_value = []

    result = fetch_active_payment_products(connection)

    assert result == []
    connection.execute.assert_called_once()


def test_fetch_user_successfully_purchased_product_ids():
    connection = Mock(spec=Connection)

    connection.execute.return_value.scalars.return_value.all.return_value = [1, 1, 2, 3]

    result = fetch_user_successfully_purchased_product_ids(
        connection=connection,
        user_id=42,
    )

    assert result == {1, 2, 3}

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]

    compiled_sql = str(query.compile(compile_kwargs={"literal_binds": True})).lower()

    assert "select distinct ops.payments.product_id" in compiled_sql
    assert "ops.payments.user_id = 42" in compiled_sql
    assert "ops.payments.status = 'succeeded'" in compiled_sql

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_user_successfully_purchased_product_ids_returns_empty_set():
    connection = Mock(spec=Connection)

    connection.execute.return_value.scalars.return_value.all.return_value = []

    result = fetch_user_successfully_purchased_product_ids(
        connection=connection,
        user_id=42,
    )

    assert result == set()
    connection.execute.assert_called_once()


def test_insert_payment():
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one.return_value = 42

    record = {
        "user_id": 1,
        "product_id": 3,
        "paid_at": datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc),
        "amount_krw": 1200,
        "status": "succeeded",
        "provider_reference": "payment-test-001",
    }

    result = insert_payment(
        connection=connection,
        record=record,
    )

    assert result == 42

    connection.execute.assert_called_once()

    query = connection.execute.call_args.args[0]

    assert query.table is payments
    assert query.compile().params == record

    compiled_sql = str(query.compile()).lower()

    assert "insert into ops.payments" in compiled_sql
    assert "returning ops.payments.payment_id" in compiled_sql

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_insert_payment_propagates_database_error():
    connection = Mock(spec=Connection)
    connection.execute.side_effect = RuntimeError("Database error")

    record = {
        "user_id": 1,
        "product_id": 3,
        "paid_at": datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc),
        "amount_krw": 1200,
        "status": "succeeded",
        "provider_reference": "payment-test-001",
    }

    with pytest.raises(RuntimeError, match="Database error"):
        insert_payment(
            connection=connection,
            record=record,
        )

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_payment_product_price():
    connection = Mock(spec=Connection)
    connection.execute.return_value.scalar_one.return_value = 11_900

    product_id = 4

    result = fetch_payment_product_price(
        connection=connection,
        product_id=product_id,
    )

    assert result == 11_900

    connection.execute.assert_called_once()
    connection.execute.return_value.scalar_one.assert_called_once_with()

    query = connection.execute.call_args.args[0]
    compiled = query.compile()
    compiled_sql = str(compiled).lower()

    # 조회 대상 테이블과 컬럼 검증
    assert list(query.selected_columns)[0] is products.c.price_krw
    assert "from ops.products" in compiled_sql

    # WHERE 조건에 전달된 상품 ID 검증
    assert compiled.params == {"product_id_1": product_id}

    # Repository는 트랜잭션을 직접 종료하지 않음
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_payment_product_price_propagates_no_result():
    connection = Mock(spec=Connection)

    connection.execute.return_value.scalar_one.side_effect = NoResultFound(
        "Payment product not found"
    )

    with pytest.raises(NoResultFound, match="Payment product not found"):
        fetch_payment_product_price(
            connection=connection,
            product_id=999,
        )

    connection.execute.assert_called_once()
    connection.execute.return_value.scalar_one.assert_called_once_with()

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    ("product_id", "grant_values"),
    [
        (
            3,
            {
                "grant_diamonds": 100,
                "grant_gold": 0,
                "grant_material": 0,
                "grant_tickets": 0,
            },
        ),
        (
            5,
            {
                "grant_diamonds": 0,
                "grant_gold": 1000,
                "grant_material": 50,
                "grant_tickets": 10,
            },
        ),
    ],
)
def test_fetch_payment_product_grants(product_id, grant_values):
    connection = Mock(spec=Connection)
    connection.execute.return_value.mappings.return_value.one.return_value = (
        grant_values
    )

    result = fetch_payment_product_grants(
        connection=connection,
        product_id=product_id,
    )

    assert result == grant_values

    connection.execute.assert_called_once()
    connection.execute.return_value.mappings.assert_called_once_with()
    connection.execute.return_value.mappings.return_value.one.assert_called_once_with()

    query = connection.execute.call_args.args[0]

    assert query.compile().params == {"product_id_1": product_id}

    assert list(query.selected_columns) == [
        products.c.grant_diamonds,
        products.c.grant_gold,
        products.c.grant_material,
        products.c.grant_tickets,
    ]

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_fetch_payment_product_grants_propagates_no_result():
    connection = Mock(spec=Connection)

    connection.execute.return_value.mappings.return_value.one.side_effect = (
        NoResultFound("Payment product not found")
    )

    with pytest.raises(NoResultFound, match="Payment product not found"):
        fetch_payment_product_grants(
            connection=connection,
            product_id=999,
        )

    connection.execute.assert_called_once()

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    ("session_id", "grants", "expected_rows"),
    [
        (
            10,
            {
                "grant_diamonds": 100,
                "grant_gold": 0,
                "grant_material": 50,
                "grant_tickets": 3,
            },
            [
                ("diamond", 100),
                ("growth_material", 50),
                ("gacha_ticket", 3),
            ],
        ),
        (
            None,
            {"grant_gold": 1000},
            [("gold", 1000)],
        ),
        (
            None,
            {
                "grant_diamonds": 0,
                "grant_gold": 0,
                "grant_material": 0,
                "grant_tickets": 0,
            },
            [],
        ),
        (
            None,
            {},
            [],
        ),
    ],
)
def test_insert_payment_grant_resource_transactions(
    session_id,
    grants,
    expected_rows,
):
    connection = Mock(spec=Connection)

    user_id = 42
    payment_id = 100
    occurred_at = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)

    expected_ids = list(range(501, 501 + len(expected_rows)))
    connection.execute.return_value.scalar_one.side_effect = expected_ids

    result = insert_payment_grant_resource_transactions(
        connection=connection,
        user_id=user_id,
        payment_id=payment_id,
        grants=grants,
        occurred_at=occurred_at,
        session_id=session_id,
    )

    assert result == expected_ids
    assert connection.execute.call_count == len(expected_rows)

    for executed_call, (resource_type, amount_delta) in zip(
        connection.execute.call_args_list,
        expected_rows,
    ):
        query = executed_call.args[0]

        assert query.table is resource_transactions

        assert query.compile().params == {
            "user_id": user_id,
            "session_id": session_id,
            "resource_type": resource_type,
            "amount_delta": amount_delta,
            "transaction_type": "payment_grant",
            "reference_type": "payment",
            "reference_id": payment_id,
            "occurred_at": occurred_at,
        }

        assert (
            "returning ops.resource_transactions.resource_transaction_id"
            in str(query.compile()).lower()
        )

    assert (
        connection.execute.return_value.scalar_one.call_count
        == len(expected_rows)
    )

    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize(
    ("grants", "error_message"),
    [
        (
            {"grant_gold": -1},
            None,
        ),
        (
            {"grant_gold": 100, "grant_diamonds": -10},
            None,
        ),
        (
            {"grant_unknown": 100},
            "grants contains unsupported resource types",
        ),
        (
            {"grant_gold": 100, "grant_unknown": 0},
            "grants contains unsupported resource types",
        ),
    ],
)
def test_insert_payment_grant_resource_transactions_rejects_invalid_grants(
    grants,
    error_message,
):
    connection = Mock(spec=Connection)

    with pytest.raises(ValueError, match=error_message):
        insert_payment_grant_resource_transactions(
            connection=connection,
            user_id=42,
            payment_id=100,
            grants=grants,
            occurred_at=datetime(
                2026, 9, 27, 12, 0, tzinfo=timezone.utc
            ),
        )

    # 일부 정상 재화가 있더라도 입력 전체를 검증하기 전에는 INSERT하지 않는다.
    connection.execute.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_insert_payment_grant_resource_transactions_propagates_database_error():
    connection = Mock(spec=Connection)

    first_result = Mock()
    first_result.scalar_one.return_value = 501

    connection.execute.side_effect = [
        first_result,
        RuntimeError("Database error"),
    ]

    with pytest.raises(RuntimeError, match="Database error"):
        insert_payment_grant_resource_transactions(
            connection=connection,
            user_id=42,
            payment_id=100,
            grants={
                "grant_diamonds": 100,
                "grant_gold": 1000,
                "grant_tickets": 3,
            },
            occurred_at=datetime(
                2026, 9, 27, 12, 0, tzinfo=timezone.utc
            ),
        )

    # 첫 거래 성공 후 두 번째 INSERT가 실패하면 세 번째 거래는 실행하지 않는다.
    assert connection.execute.call_count == 2

    # 트랜잭션 종료는 외부 호출자의 책임이다.
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()
