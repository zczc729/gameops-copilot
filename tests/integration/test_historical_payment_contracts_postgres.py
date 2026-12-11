"""15C: mixed payment reads/refunds/audit, with every test change rolled back."""
import ast
import json
from datetime import datetime, timedelta
from pathlib import Path
from random import Random
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.models.payment_models import PreparedPaymentRecord
from src.models.refund_models import PreparedRefundRequest
from src.repositories.historical_payment_repository import insert_historical_payment_with_snapshot
from src.repositories.payment_repository import (
    PAYMENT_GRANT_RESOURCE_TYPES, fetch_user_successfully_purchased_product_ids,
    insert_payment, insert_payment_grant_resource_transactions,
)
from src.repositories.refund_repository import fetch_refund_payment_context
from src.services.payment_service import (
    _select_payment_product_from_catalog, save_prepared_payment_with_connection,
    select_payment_product_for_user,
)
from src.services.refund_service import complete_refund_with_connection, save_prepared_refund_request_with_connection

PROJECT = Path(__file__).parents[2]
START = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)


@pytest.fixture
def case(postgres_sample):
    with engine.connect() as c, c.begin() as transaction:
        uid = postgres_sample[0]
        c.execute(text("""INSERT INTO simulation.user_profiles
            (user_id,player_type,payer_profile,login_probability,failure_sensitivity,crash_sensitivity,random_seed)
            VALUES (:uid,'normal','middle',.82,.5,.5,42)"""), dict(uid=uid))
        sid = c.execute(text("""INSERT INTO ops.sessions
            (user_id,game_version_id,platform,started_at,ended_at,end_reason)
            VALUES (:uid,1,'ios',:at,:end,'logout') RETURNING session_id"""),
            dict(uid=uid, at=START, end=START+timedelta(minutes=30))).scalar_one()
        products = {p['product_code']: dict(p) for p in c.execute(text('SELECT * FROM ops.products')).mappings()}
        value = SimpleNamespace(c=c, uid=uid, sid=sid, products=products)
        try:
            yield value
        finally:
            transaction.rollback()


def record(g, code='DIAMOND_SMALL', at=START):
    p = g.products[code]
    return dict(user_id=g.uid, product_id=p['product_id'], amount_krw=p['price_krw'],
                paid_at=at, status='succeeded', provider_reference='15c-'+uuid4().hex)


def grants(g, code='DIAMOND_SMALL'):
    return {key: g.products[code][key] for key in PAYMENT_GRANT_RESOURCE_TYPES}


def historical(g, code='DIAMOND_SMALL', at=START-timedelta(days=15)):
    # Storage boundary also supports nonrepeatable products; the Generator is unchanged.
    return insert_historical_payment_with_snapshot(g.c, record(g, code, at), grants(g, code),
                                                    analysis_start_at=START+timedelta(days=1))


def prepared(g, code='DIAMOND_SMALL'):
    r = record(g, code)
    r.pop('status')
    return PreparedPaymentRecord(**r, session_id=g.sid, payment_sequence=1, **grants(g, code))


def economy(g):
    return {table: g.c.execute(text(f'SELECT * FROM ops.{table} WHERE user_id=:uid ORDER BY {order}'),
                              dict(uid=g.uid)).all()
            for table, order in [('resource_transactions','resource_transaction_id'),
                                 ('user_resources','resource_type')]}


def request(g, pid):
    return PreparedRefundRequest(user_id=g.uid, payment_id=pid, refund_source='payment_error',
        reason='payment_error', amount_krw=g.products['DIAMOND_SMALL']['price_krw']//2,
        requested_at=START+timedelta(hours=1), review_status='approved',
        completion_candidate_at=START+timedelta(days=1))


def batch_candidates(g):
    # Execute only the actual embedded post-commit SELECT, never the Batch owner.
    tree = ast.parse((PROJECT/'src/services/data_generation_service.py').read_text())
    queries = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
               and isinstance(n.value, str) and 'WHERE p.user_id=ANY(:user_ids)' in n.value]
    assert len(queries) == 1
    return g.c.execute(text(queries[0]), dict(user_ids=[g.uid], period_start=START-timedelta(days=20),
                                           period_end=START+timedelta(days=2))).mappings().all()


@pytest.mark.parametrize('at', [START-timedelta(days=15), START])
@pytest.mark.parametrize('with_grant', [False, True])
def test_snapshot_is_excluded_by_identity_even_with_current_date_or_ledger(case, at, with_grant):
    g = case
    pid = historical(g, at=at)
    if with_grant:
        # Deliberately invalid overlap must not become a normal refundable Payment.
        insert_payment_grant_resource_transactions(g.c, g.uid, pid, grants(g), START, g.sid)
    before = economy(g)
    statements = []
    def capture(c, cursor, statement, parameters, context, many):
        statements.append(statement)
    event.listen(g.c, 'before_cursor_execute', capture)
    try:
        assert batch_candidates(g) == []
        assert g.products['DIAMOND_SMALL']['product_id'] in fetch_user_successfully_purchased_product_ids(g.c, g.uid)
        with pytest.raises(ValueError, match='Historical snapshot payment is not refundable'):
            fetch_refund_payment_context(g.c, g.uid, pid)
        with pytest.raises(ValueError, match='Historical snapshot payment is not refundable'):
            save_prepared_refund_request_with_connection(g.c, request(g, pid))
    finally:
        event.remove(g.c, 'before_cursor_execute', capture)
    assert all(s.lstrip().upper().startswith('SELECT') for s in statements)
    assert economy(g) == before
    assert g.c.execute(text('SELECT count(*) FROM ops.refunds WHERE payment_id=:pid'), dict(pid=pid)).scalar_one() == 0


def test_old_regular_success_still_requires_real_grants(case):
    g = case
    pid = insert_payment(g.c, record(g, at=START-timedelta(days=15)))
    before = economy(g)
    assert batch_candidates(g) == []
    with pytest.raises(ValueError, match='Succeeded payment has no grant transactions'):
        fetch_refund_payment_context(g.c, g.uid, pid)
    assert economy(g) == before


def test_regular_candidate_request_completion_and_revoke_are_preserved(case):
    g = case
    hid = historical(g)
    pid = save_prepared_payment_with_connection(g.c, prepared(g))
    assert [r['payment_id'] for r in batch_candidates(g)] == [pid]
    before = economy(g)
    context = fetch_refund_payment_context(g.c, g.uid, pid)
    assert context.granted_resources == {'diamond': grants(g)['grant_diamonds']}
    assert economy(g) == before
    rid = save_prepared_refund_request_with_connection(g.c, request(g, pid))
    assert complete_refund_with_connection(g.c, rid, START+timedelta(days=1)) == rid
    context = fetch_refund_payment_context(g.c, g.uid, pid)
    assert context.revoked_resources == {'diamond': grants(g)['grant_diamonds']//2}
    assert g.c.execute(text('SELECT status FROM ops.refunds WHERE refund_id=:rid'), dict(rid=rid)).scalar_one() == 'completed'
    assert g.c.execute(text("""SELECT count(*) FROM ops.resource_transactions
        WHERE reference_type='payment' AND reference_id=:pid"""), dict(pid=hid)).scalar_one() == 0


def test_historical_nonrepeatable_history_blocks_selection_and_save(case):
    g = case
    code = next(code for code, p in g.products.items() if not p['is_repeatable'] and p['is_active'])
    historical(g, code)
    before = economy(g)
    assert g.products[code]['product_id'] in fetch_user_successfully_purchased_product_ids(g.c, g.uid)
    assert select_payment_product_for_user(g.c, g.uid, 'middle', START, Random(42)) != g.products[code]['product_id']
    with pytest.raises(ValueError, match='No available payment product matches constraints'):
        _select_payment_product_from_catalog(
            active_products=list(g.products.values()),
            purchased_product_ids=fetch_user_successfully_purchased_product_ids(g.c, g.uid),
            payer_profile='middle', paid_at=START, rng=Random(42), required_product_code=code)
    with pytest.raises(ValueError, match='non-repeatable payment product has already been purchased successfully'):
        save_prepared_payment_with_connection(g.c, prepared(g, code))
    assert economy(g) == before


def audit(g, name):
    queries = json.loads((PROJECT/'reports/free_gacha_5_4C_7_12/audit_queries.json').read_text())
    return dict(g.c.execute(text(queries[name])).mappings().one())


def test_existing_audit_separates_history_and_detects_missing_normal_grant(case):
    g = case
    historical(g)
    save_prepared_payment_with_connection(g.c, prepared(g))
    before = economy(g)
    assert audit(g, 'payment_integrity')['grant_mismatch'] == 0
    assert audit(g, 'payment_integrity')['expected_grant_rows'] == 1
    assert audit(g, 'refund_cumulative_revoke')['tested_payment_resources'] == 1
    assert audit(g, 'historical_payment_integrity') == dict(historical_payments=1,
        invalid_status_time=0, unexpected_grants=0, unexpected_refunds=0, unexpected_revokes=0)
    insert_payment(g.c, record(g))
    assert audit(g, 'payment_integrity')['grant_mismatch'] == 1
    assert economy(g) == before


def test_historical_audit_reports_overlap_and_refund_without_using_snapshot_as_wallet(case):
    g = case
    pid = historical(g)
    insert_payment_grant_resource_transactions(g.c, g.uid, pid, grants(g), START, g.sid)
    rid = g.c.execute(text("""INSERT INTO ops.refunds(payment_id,requested_at,amount_krw,reason,status)
        VALUES (:pid,:at,600,'payment_error','approved') RETURNING refund_id"""), dict(pid=pid, at=START)).scalar_one()
    before = economy(g)
    result = audit(g, 'historical_payment_integrity')
    assert result['unexpected_grants'] == result['unexpected_refunds'] == 1
    with pytest.raises(ValueError, match='Historical snapshot payment is not refundable'):
        complete_refund_with_connection(g.c, rid, START+timedelta(days=1))
    assert g.c.execute(text('SELECT status FROM ops.refunds WHERE refund_id=:rid'), dict(rid=rid)).scalar_one() == 'approved'
    assert economy(g) == before
