"""15A 저장 경계만 검증한다. 과거 행동 Generator/Bootstrap/Batch는 실행하지 않는다."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.database import engine
from src.db_tables import historical_payment_grant_snapshots as snapshots
from src.repositories.historical_payment_repository import insert_historical_payment_with_snapshot
from src.repositories.payment_repository import insert_payment

START = datetime(2026, 9, 20, 12, tzinfo=timezone(timedelta(hours=9)))
GRANTS = dict(grant_diamonds=120, grant_gold=0, grant_material=0, grant_tickets=0)


@pytest.fixture
def historical_user(postgres_sample):
    uid = postgres_sample[0]
    try:
        yield uid
    finally:
        with engine.begin() as connection:
            connection.execute(text("""
                DELETE FROM ops.historical_payment_grant_snapshots
                WHERE payment_id IN (SELECT payment_id FROM ops.payments WHERE user_id=:uid)
            """), {"uid": uid})
            connection.execute(text("DELETE FROM ops.payments WHERE user_id=:uid"), {"uid": uid})


def payment(uid, **overrides):
    record = dict(user_id=uid, product_id=3, paid_at=START - timedelta(days=1),
                  amount_krw=1200, status="succeeded", provider_reference="15a-" + uuid4().hex)
    record.update(overrides)
    return record


def save(connection, uid, grants=None, **overrides):
    return insert_historical_payment_with_snapshot(
        connection, payment(uid, **overrides), GRANTS if grants is None else grants,
        analysis_start_at=START,
    )


def economy(connection, uid):
    # Includes initial_balance, balance_after, wallet balance and updated_at.
    return {
        table: connection.execute(text(
            f"SELECT * FROM ops.{table} WHERE user_id=:uid ORDER BY {ordering}"
        ), {"uid": uid}).all()
        for table, ordering in (("resource_transactions", "resource_transaction_id"),
                                ("user_resources", "resource_type"))
    }


def trigger_definitions(connection):
    return connection.execute(text("""
        SELECT n.nspname, c.relname, t.tgname, pg_get_triggerdef(t.oid),
               pg_get_functiondef(t.tgfoid)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname IN ('ops', 'simulation', 'evaluation') AND NOT t.tgisinternal
        ORDER BY 1, 2, 3
    """)).all()


def test_pair_commit_classification_and_wallet_unchanged(historical_user):
    uid = historical_user
    with engine.begin() as connection:
        before = economy(connection, uid)
        triggers = trigger_definitions(connection)
        record = payment(uid)
        original = dict(record)
        grants = dict(GRANTS)
        pid = insert_historical_payment_with_snapshot(connection, record, grants, analysis_start_at=START)
        # A regular successful Payment without a grant is neither historical nor ledger-backed.
        regular_id = insert_payment(connection, payment(uid, paid_at=START))
        assert record == original and grants == GRANTS
        assert economy(connection, uid) == before
        assert trigger_definitions(connection) == triggers
        assert connection.execute(text("""
            SELECT COUNT(*) FROM pg_trigger
            WHERE tgrelid='ops.historical_payment_grant_snapshots'::regclass AND NOT tgisinternal
        """)).scalar_one() == 0
        with engine.connect() as observer:
            assert observer.execute(text("SELECT COUNT(*) FROM ops.payments WHERE payment_id=:pid"),
                                    {"pid": pid}).scalar_one() == 0
            assert observer.execute(select(snapshots.c.payment_id).where(snapshots.c.payment_id == pid)).all() == []
    # A second connection sees both rows only after the external commit.
    with engine.connect() as connection:
        row = connection.execute(select(snapshots).where(snapshots.c.payment_id == pid)).mappings().one()
        assert dict(row) == dict(payment_id=pid, analysis_start_at=START, **GRANTS)
        kinds = dict(connection.execute(text("""
            SELECT p.payment_id, EXISTS (
                SELECT 1 FROM ops.historical_payment_grant_snapshots h WHERE h.payment_id=p.payment_id
            ) AS is_historical FROM ops.payments p WHERE p.user_id=:uid
        """), {"uid": uid}).all())
        assert kinds == {pid: True, regular_id: False}
        assert economy(connection, uid) == before


def test_fk_rejects_nonexistent_payment_and_parent_deletion(historical_user):
    with engine.begin() as connection:
        with pytest.raises(IntegrityError) as error, connection.begin_nested():
            connection.execute(insert(snapshots).values(payment_id=-1, analysis_start_at=START, **GRANTS))
        assert error.value.orig.sqlstate == "23503"
        pid = save(connection, historical_user)
        with pytest.raises(IntegrityError) as error, connection.begin_nested():
            connection.execute(text("DELETE FROM ops.payments WHERE payment_id=:pid"), {"pid": pid})
        assert error.value.orig.sqlstate == "23503"


def test_same_payment_cannot_have_two_snapshots(historical_user):
    with engine.begin() as connection:
        pid = save(connection, historical_user)
        with pytest.raises(IntegrityError) as error, connection.begin_nested():
            connection.execute(insert(snapshots).values(payment_id=pid, analysis_start_at=START, **GRANTS))
        assert error.value.orig.sqlstate == "23505"


@pytest.mark.parametrize("field", list(GRANTS))
@pytest.mark.parametrize("invalid,sqlstate", [(-1, "23514"), (None, "23502")])
def test_database_rejects_negative_or_null_quantities(historical_user, field, invalid, sqlstate):
    with engine.begin() as connection:
        pid = insert_payment(connection, payment(historical_user))
        with pytest.raises(IntegrityError) as error, connection.begin_nested():
            connection.execute(insert(snapshots).values(
                payment_id=pid, analysis_start_at=START, **dict(GRANTS, **{field: invalid})
            ))
        assert error.value.orig.sqlstate == sqlstate


def test_zero_quantities_are_valid_and_all_four_fields_round_trip(historical_user):
    # Storage supports every resource, independent of the future diamond-only generation policy.
    with engine.begin() as connection:
        for grants in (dict.fromkeys(GRANTS, 0), dict(zip(GRANTS, (1, 2, 3, 4)))):
            pid = save(connection, historical_user, grants)
            row = connection.execute(select(snapshots).where(snapshots.c.payment_id == pid)).mappings().one()
            assert {key: row[key] for key in GRANTS} == grants


def test_snapshot_insert_failure_removes_payment_even_if_caller_commits(historical_user):
    with engine.begin() as connection:
        before = economy(connection, historical_user)
        # INTEGER overflow fails inside the snapshot INSERT, after the Payment INSERT succeeded.
        with pytest.raises(DBAPIError):
            save(connection, historical_user, dict(GRANTS, grant_gold=2**31))
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  {"uid": historical_user}).scalar_one() == 0
        assert economy(connection, historical_user) == before
    with engine.connect() as connection:
        assert connection.execute(select(snapshots.c.payment_id)).all() == []


def test_outer_rollback_removes_both_rows(historical_user):
    with engine.connect() as connection:
        transaction = connection.begin()
        before = economy(connection, historical_user)
        pid = save(connection, historical_user)
        assert connection.execute(select(snapshots.c.payment_id).where(snapshots.c.payment_id == pid)).scalar_one() == pid
        transaction.rollback()
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE payment_id=:pid"),
                                  {"pid": pid}).scalar_one() == 0
        assert connection.execute(select(snapshots.c.payment_id).where(snapshots.c.payment_id == pid)).all() == []
        assert economy(connection, historical_user) == before


@pytest.mark.parametrize("overrides", [dict(status="failed"), dict(status="cancelled"),
                                       dict(paid_at=START), dict(paid_at=START + timedelta(seconds=1))])
def test_save_rejects_non_historical_success_before_insert(historical_user, overrides):
    with engine.begin() as connection:
        with pytest.raises(ValueError):
            save(connection, historical_user, **overrides)
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  {"uid": historical_user}).scalar_one() == 0


def test_save_requires_external_transaction_and_disallows_autocommit(historical_user):
    with engine.connect() as connection:
        with pytest.raises(RuntimeError, match="active caller transaction"):
            save(connection, historical_user)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        with connection.begin(), pytest.raises(ValueError, match="without autocommit"):
            save(connection, historical_user)


def test_existing_price_trigger_still_rejects_wrong_amount(historical_user):
    with engine.begin() as connection:
        with pytest.raises(DBAPIError, match="Payment amount"):
            save(connection, historical_user, amount_krw=1)
        assert connection.execute(text("SELECT COUNT(*) FROM ops.payments WHERE user_id=:uid"),
                                  {"uid": historical_user}).scalar_one() == 0


def test_migration_matches_fresh_schema_and_preserves_existing_triggers():
    migration = (Path(__file__).parents[2] / "db/migrations/20261103_01_add_historical_payment_grant_snapshots.sql").read_text()
    ddl = migration.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0]
    catalog = text("""
        SELECT 'column', a.attname, format_type(a.atttypid,a.atttypmod), a.attnotnull::text,
               COALESCE(col_description(a.attrelid,a.attnum),'')
        FROM pg_attribute a WHERE a.attrelid='ops.historical_payment_grant_snapshots'::regclass
            AND a.attnum>0 AND NOT a.attisdropped
        UNION ALL
        SELECT 'constraint', conname, pg_get_constraintdef(oid), convalidated::text, ''
        FROM pg_constraint WHERE conrelid='ops.historical_payment_grant_snapshots'::regclass
        UNION ALL
        SELECT 'table', '', '', '', obj_description('ops.historical_payment_grant_snapshots'::regclass)
        ORDER BY 1,2
    """)
    with engine.connect() as connection, connection.begin():
        before = connection.execute(catalog).all()
        triggers = trigger_definitions(connection)
        savepoint = connection.begin_nested()
        try:
            connection.execute(text("DROP TABLE ops.historical_payment_grant_snapshots"))
            connection.exec_driver_sql(ddl)
            assert connection.execute(catalog).all() == before
            assert trigger_definitions(connection) == triggers
        finally:
            savepoint.rollback()
