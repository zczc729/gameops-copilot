"""Actual Analysis owner, Payment/Refund/CS SQL and unchanged economic rollback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.services import cs_service, refund_service, data_generation_service as owner
from test_analysis_period_payment_postgres import context, canonical_state, assert_ledger
from test_analysis_refund_gap_completion_postgres import gap_owner, rows
from test_analysis_c1_refunds_postgres import multi


def links(connection, uid):
    return connection.execute(text("""SELECT r.refund_id,r.payment_id,r.reason,r.status refund_status,
        r.requested_at,r.completed_at,p.user_id,p.paid_at,pr.product_code,pr.product_type,up.payer_profile,
        c.cs_ticket_id,c.user_id cs_user,c.related_payment_id,c.category,c.status cs_status,c.created_at
        FROM ops.refunds r JOIN ops.payments p USING(payment_id) JOIN ops.products pr USING(product_id)
        JOIN simulation.user_profiles up USING(user_id)
        LEFT JOIN ops.cs_tickets c ON c.related_payment_id=p.payment_id
            AND c.category=CASE r.reason WHEN 'payment_error' THEN 'payment' WHEN 'balance_complaint' THEN 'balance' END
            AND c.created_at=r.requested_at
        WHERE p.user_id=:uid ORDER BY r.refund_id"""), dict(uid=uid)).mappings().all()


@pytest.mark.parametrize('source', ['payment_error','balance_complaint'])
@pytest.mark.parametrize('status', ['requested','approved','rejected','completed'])
def test_real_owner_creates_cs_after_actual_request_in_every_state(gap_owner, monkeypatch, source, status):
    g = gap_owner
    prepare = owner.prepare_refund_request
    monkeypatch.setattr(owner, 'prepare_refund_request', lambda **kw: replace(prepare(**kw),
        review_status='approved' if status == 'completed' else status,
        completion_candidate_at=g.candidate if status == 'completed' else None))
    save_cs = owner.generate_and_save_required_refund_cs_ticket_with_connection
    trace = []
    def cs(**kw):
        c = kw['connection']; request = kw['prepared_request']
        row = c.execute(text('SELECT requested_at FROM ops.refunds WHERE refund_id=:rid'),dict(rid=kw['refund_id'])).one()
        assert row.requested_at == request.requested_at
        assert c.in_transaction() and not c.in_nested_transaction()
        before = c.get_transaction(); rng = g.seen.rngs[-1].getstate()
        result = save_cs(**kw)
        assert c.get_transaction() is before and g.seen.rngs[-1].getstate() == rng
        trace.append(result)
        return result
    monkeypatch.setattr(owner, 'generate_and_save_required_refund_cs_ticket_with_connection', cs)
    owner.generate_and_save_user_analysis_period(**g.context.arguments, required_refund_source=source)
    state = g.seen.states[0]
    assert len(trace) == 1 and state.required_refund_cs_ticket_id == trace[0]
    with engine.connect() as c:
        row, = links(c, g.context.user_id)
        assert row['refund_id'] == state.required_refund_id
        assert row['payment_id'] == state.required_payment_id == row['related_payment_id']
        assert row['user_id'] == row['cs_user'] == g.context.user_id
        assert row['created_at'] == row['requested_at'] >= row['paid_at']
        assert row['refund_status'] == status and row['cs_status'] == 'open'
        assert row['category'] == ('payment' if source == 'payment_error' else 'balance')
        if source == 'payment_error': assert row['product_type'] == 'diamond'
        else: assert row['product_code'] == 'ADENA_GACHA_PACK' and row['payer_profile'] in ('middle','high')
        revokes = [r for r in rows(c,g.context.user_id) if r['transaction_type'] == 'refund_revoke']
        assert bool(revokes) is (status == 'completed')
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('source', ['payment_error','balance_complaint'])
def test_completion_safety_boundary_does_not_block_required_cs(gap_owner, monkeypatch, source):
    g = gap_owner
    boundary = owner._run_analysis_refund_completion_between_sessions
    def unresolved(c, state, previous, future):
        daily = state.event_plans[g.start.date()]
        original = daily.mission_reward_ticket
        daily.mission_reward_ticket = None
        try: return boundary(c,state,previous,future)
        finally: daily.mission_reward_ticket = original
    monkeypatch.setattr(owner,'_run_analysis_refund_completion_between_sessions',unresolved)
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source=source)
    assert g.complete_calls == []
    with engine.connect() as c:
        row, = links(c,g.context.user_id)
        assert row['refund_status'] == 'approved' and row['cs_ticket_id'] is not None
        assert row['created_at'] == row['requested_at']
        assert not [r for r in rows(c,g.context.user_id) if r['transaction_type']=='refund_revoke']
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('source', ['payment_error','balance_complaint'])
def test_actual_resource_shortage_keeps_cs_and_approved_without_revocation(gap_owner,monkeypatch,source):
    g=gap_owner;save=owner._save_analysis_session_events
    def spend(c,state,session,result):
        save(c,state,session,result)
        if session.record['started_at']==g.start:
            amount=c.connection.execute(text("SELECT balance FROM ops.user_resources WHERE user_id=:uid AND resource_type='diamond'"),dict(uid=g.context.user_id)).scalar_one()
            c.connection.execute(text("""INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,
                transaction_type,occurred_at) VALUES(:uid,'diamond',:delta,'admin_adjustment',:at)"""),
                dict(uid=g.context.user_id,delta=-amount,at=session.record['ended_at']))
    monkeypatch.setattr(owner,'_save_analysis_session_events',spend)
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source=source)
    assert g.outcomes==['insufficient_resources'] and len(g.complete_calls)==1
    with engine.connect() as c:
        row,=links(c,g.context.user_id)
        assert row['refund_status']=='approved' and row['cs_ticket_id'] is not None
        assert row['created_at']==row['requested_at']
        assert not [r for r in rows(c,g.context.user_id) if r['transaction_type']=='refund_revoke']
        assert_ledger(c,g.context.user_id)


def test_c1_additional_refund_is_excluded_while_required_request_links_once(multi):
    g = multi; g.run()
    with engine.connect() as c:
        required, additional = links(c,g.context.user_id)
        assert required['reason']=='balance_complaint' and required['cs_ticket_id'] is not None
        assert additional['reason']=='purchase_regret' and additional['cs_ticket_id'] is None
        assert c.execute(text('SELECT count(*) FROM ops.cs_tickets WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==1
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('source', ['payment_error','balance_complaint'])
def test_cs_check_constraint_failure_rolls_back_entire_owner(gap_owner, monkeypatch, source):
    g = gap_owner
    with engine.connect() as c: before = canonical_state(c,g.context.user_id)
    insert = cs_service.insert_required_refund_cs_ticket
    def invalid(connection, record):
        assert connection.execute(text('SELECT count(*) FROM ops.refunds WHERE payment_id=:pid'),dict(pid=record['related_payment_id'])).scalar_one()==1
        return insert(connection,{**record,'status':'invalid'})
    monkeypatch.setattr(cs_service,'insert_required_refund_cs_ticket',invalid)
    with pytest.raises(DBAPIError) as error:
        owner.generate_and_save_user_analysis_period(**g.context.arguments, required_refund_source=source)
    assert error.value.orig.sqlstate == '23514'
    assert g.seen.states[0].required_refund_cs_ticket_id is None
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before
        assert links(c,g.context.user_id)==[]
        for table in ('cs_tickets','payments'):
            assert c.execute(text('SELECT count(*) FROM ops.'+table+' WHERE user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==0


def test_request_insert_failure_never_calls_cs_and_rolls_back_owner(gap_owner, monkeypatch):
    g = gap_owner
    with engine.connect() as c: before=canonical_state(c,g.context.user_id)
    save = refund_service.insert_refund_request
    def invalid(**kw):
        return save(**{**kw,'prepared_request':replace(kw['prepared_request'],review_status='invalid')})
    cs = Mock(wraps=owner.generate_and_save_required_refund_cs_ticket_with_connection)
    monkeypatch.setattr(refund_service,'insert_refund_request',invalid)
    monkeypatch.setattr(owner,'generate_and_save_required_refund_cs_ticket_with_connection',cs)
    with pytest.raises(DBAPIError): g.run()
    cs.assert_not_called()
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before
        assert links(c,g.context.user_id)==[]


def test_same_owner_and_direct_service_reentry_never_create_a_second_cs(gap_owner, monkeypatch):
    g=gap_owner; service=owner.generate_and_save_required_refund_cs_ticket_with_connection
    calls=[]
    def repeated(**kw):
        first=service(**kw); second=service(**kw)
        assert first==second
        calls.append(first); return first
    monkeypatch.setattr(owner,'generate_and_save_required_refund_cs_ticket_with_connection',repeated)
    g.run()
    assert len(calls)==1
    with engine.connect() as c:
        row,=links(c,g.context.user_id)
        assert row['cs_ticket_id']==calls[0]


def test_concurrent_service_calls_serialize_on_payment_and_return_one_cs(gap_owner):
    g=gap_owner;g.run()
    state=g.seen.states[0];plan=state.refund_plans[0]
    with engine.begin() as c:
        c.execute(text('DELETE FROM ops.cs_tickets WHERE user_id=:uid'),dict(uid=g.context.user_id))
    inserted=Event();second_lock=Event()
    def first():
        with engine.begin() as c:
            result=cs_service.generate_and_save_required_refund_cs_ticket_with_connection(c,plan.prepared_request,plan.refund_id)
            inserted.set()
            assert second_lock.wait(10)
            return result
    def second():
        assert inserted.wait(10)
        with engine.begin() as c:
            c.execute(text("SET LOCAL lock_timeout='5s'"))
            def capture(conn,cursor,statement,parameters,execution_context,executemany):
                if 'FOR UPDATE' in statement: second_lock.set()
            event.listen(c,'before_cursor_execute',capture)
            try:
                return cs_service.generate_and_save_required_refund_cs_ticket_with_connection(c,plan.prepared_request,plan.refund_id)
            finally: event.remove(c,'before_cursor_execute',capture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(first);two=pool.submit(second)
        assert one.result(timeout=20)==two.result(timeout=20)
    with engine.connect() as c:
        assert len(links(c,g.context.user_id))==1


@pytest.mark.parametrize('mismatch',['user','payment','refund','reason','time'])
def test_service_rejects_wrong_actual_payment_refund_identity(gap_owner, mismatch):
    g=gap_owner;g.run();plan=g.seen.states[0].refund_plans[0];request=plan.prepared_request;rid=plan.refund_id
    if mismatch=='user': request=replace(request,user_id=g.context.other_id)
    elif mismatch=='payment': request=replace(request,payment_id=1)
    elif mismatch=='refund': rid=9_000_000_000_000_000_000
    elif mismatch=='reason': request=replace(request,reason='balance_complaint',refund_source='balance_complaint')
    else: request=replace(request,requested_at=request.requested_at.replace(microsecond=1))
    with engine.begin() as c:
        with pytest.raises(ValueError): cs_service.generate_and_save_required_refund_cs_ticket_with_connection(c,request,rid)
    with engine.connect() as c: assert len(links(c,g.context.user_id))==1


@pytest.mark.parametrize('source',['payment_error','balance_complaint'])
def test_cs_changes_no_economy_or_behavior_rng_in_real_owner(gap_owner,monkeypatch,source):
    g=gap_owner;outputs=[];enabled=True
    @contextmanager
    def rollback_owner():
        with engine.connect() as c:
            transaction=c.begin()
            try:
                yield c
                refund=links(c,g.context.user_id)[0]
                outputs.append((canonical_state(c,g.context.user_id),g.seen.rngs[-1].getstate(),
                    tuple(refund[k] for k in ('reason','refund_status','paid_at','requested_at','completed_at'))))
            finally:transaction.rollback()
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback_owner))
    service=owner.generate_and_save_required_refund_cs_ticket_with_connection
    monkeypatch.setattr(owner,'generate_and_save_required_refund_cs_ticket_with_connection',
        lambda **kw:service(**kw) if enabled else 701)
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source=source)
    enabled=False
    g.seen.connections.clear();g.seen.rngs.clear()
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source=source)
    assert outputs[0]==outputs[1]


def test_actual_sql_added_by_cs_contains_only_reads_locks_and_cs_insert(gap_owner,monkeypatch):
    g=gap_owner;service=owner.generate_and_save_required_refund_cs_ticket_with_connection;sql=[]
    def observe(**kw):
        c=kw['connection']
        def capture(conn,cursor,statement,parameters,execution_context,executemany):sql.append(statement)
        event.listen(c,'before_cursor_execute',capture)
        try:return service(**kw)
        finally:event.remove(c,'before_cursor_execute',capture)
    monkeypatch.setattr(owner,'generate_and_save_required_refund_cs_ticket_with_connection',observe)
    g.run()
    assert len(sql)==8 and sum(s.lstrip().startswith('SELECT ') for s in sql)==7
    assert 'FOR UPDATE' in sql[0] and 'ops.payments' in sql[0]
    assert 'FOR UPDATE' in sql[1] and 'ops.refunds' in sql[1]
    assert sql[-1].startswith('INSERT INTO ops.cs_tickets ')
    assert not any(s.lstrip().startswith(('UPDATE','DELETE','SAVEPOINT','COMMIT','ROLLBACK')) for s in sql)
    print('REQUIRED_CS_SQL='+json.dumps(sql,ensure_ascii=False))
