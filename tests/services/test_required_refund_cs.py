"""Required CS has no probability, delay or dependency on refund completion."""
import random
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.generation_config import GAME_TIMEZONE
from src.models.refund_models import RefundPaymentContext, PreparedRefundRequest
from src.generators.cs_generator import generate_required_refund_cs_ticket_record
from src.services import cs_service as service
from test_analysis_refund_request_save import saving


@pytest.fixture
def cs_case(monkeypatch):
    at = datetime(2026, 9, 30, 10, tzinfo=GAME_TIMEZONE)
    context = RefundPaymentContext(42, 501, 1, 1200, at, 'succeeded', 'diamond',
        'DIAMOND_SMALL', 'low', {'diamond': 100}, 1200, 0, {})
    request = PreparedRefundRequest(42, 501, 'payment_error', 'payment_error', 1200,
        at + timedelta(minutes=1), 'approved', at + timedelta(hours=2))
    saved = dict(payment_id=501, requested_at=request.requested_at, reason=request.reason,
                 amount_krw=1200, status='approved', completed_at=None)
    locked = Mock(return_value=saved)
    fetch = Mock(return_value=context)
    find = Mock(return_value=None)
    insert = Mock(return_value=701)
    for name, value in [('fetch_analysis_refund_request_for_update', locked),
        ('fetch_refund_payment_context', fetch), ('find_required_refund_cs_ticket', find),
        ('insert_required_refund_cs_ticket', insert)]:
        monkeypatch.setattr(service, name, value)
    case = SimpleNamespace(context=context, request=request, saved=saved, connection=Mock(spec=Connection),
        locked=locked, fetch=fetch, find=find, insert=insert)
    case.run = lambda: service.generate_and_save_required_refund_cs_ticket_with_connection(
        case.connection, case.request, 601)
    return case


@pytest.mark.parametrize('reason,category', [('payment_error','payment'), ('balance_complaint','balance')])
def test_record_uses_actual_payment_and_request_time_without_rng(cs_case, reason, category):
    c = cs_case
    before = random.getstate()
    record = generate_required_refund_cs_ticket_record(c.context, reason, c.request.requested_at)
    assert record['category'] == category and record['status'] == 'open'
    assert record['created_at'] == c.request.requested_at >= c.context.paid_at
    assert record['related_payment_id'] == 501 and record['user_id'] == 42
    assert record['related_stage_id'] is record['related_crash_event_id'] is None
    assert c.context.product_code in record['content'] and '1200원' in record['content']
    assert record['subject'].strip() and len(record['subject']) <= 200
    assert 'completed' not in record['content'] and 'approved' not in record['content']
    assert random.getstate() == before


@pytest.mark.parametrize('invalid', ['reason','user','payment','naive','before'])
def test_generator_rejects_invalid_causal_inputs(cs_case, invalid):
    c = cs_case; context = c.context; at = c.request.requested_at; reason = c.request.reason
    if invalid == 'reason': reason = 'purchase_regret'
    if invalid == 'user': context = replace(context, user_id=True)
    if invalid == 'payment': context = replace(context, payment_id=0)
    if invalid == 'naive': at = at.replace(tzinfo=None)
    if invalid == 'before': at = context.paid_at - timedelta(microseconds=1)
    with pytest.raises(ValueError): generate_required_refund_cs_ticket_record(context, reason, at)


@pytest.mark.parametrize('status', ['requested','approved','rejected','completed'])
def test_service_uses_saved_facts_in_every_refund_state_and_never_controls_transaction(cs_case, status):
    c = cs_case; c.saved['status'] = status
    assert c.run() == 701
    c.locked.assert_called_once_with(c.connection, 42, 501, 601)
    c.fetch.assert_called_once_with(c.connection, 42, 501)
    c.find.assert_called_once_with(c.connection, 42, 501, 'payment', c.request.requested_at)
    c.insert.assert_called_once()
    assert c.insert.call_args.args[1]['created_at'] == c.saved['requested_at']
    assert c.connection.mock_calls == []


@pytest.mark.parametrize('field,value', [('reason','purchase_regret'),('amount_krw',100),
    ('requested_at',datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE))])
def test_service_rejects_a_different_saved_request_before_cs(cs_case, field, value):
    c = cs_case; c.saved[field] = value
    with pytest.raises(ValueError, match='actual saved'): c.run()
    c.find.assert_not_called(); c.insert.assert_not_called()


@pytest.mark.parametrize('change', [dict(payment_status='failed'),dict(product_type='monthly'),dict(payer_profile='non_payer')])
def test_service_reuses_existing_payment_eligibility(cs_case, change):
    c = cs_case; c.fetch.return_value = replace(c.context, **change)
    with pytest.raises(ValueError, match='conditions'): c.run()
    c.find.assert_not_called(); c.insert.assert_not_called()


@pytest.mark.parametrize('profile,product,allowed', [('middle','ADENA_GACHA_PACK',True),
    ('high','ADENA_GACHA_PACK',True),('low','ADENA_GACHA_PACK',False),('middle','OTHER_PACK',False)])
def test_balance_cs_preserves_required_product_and_payer_conditions(cs_case,profile,product,allowed):
    c=cs_case
    c.request=replace(c.request,refund_source='balance_complaint',reason='balance_complaint')
    c.saved['reason']='balance_complaint'
    c.fetch.return_value=replace(c.context,payer_profile=profile,product_type='gacha_pack',product_code=product)
    if allowed:
        assert c.run()==701
        assert c.insert.call_args.args[1]['category']=='balance'
    else:
        with pytest.raises(ValueError,match='conditions'):c.run()
        c.insert.assert_not_called()


def test_additional_request_is_rejected_before_any_query(cs_case):
    c = cs_case; c.request = replace(c.request, refund_source='additional', reason='purchase_regret')
    with pytest.raises(ValueError, match='required refund'): c.run()
    c.locked.assert_not_called(); c.insert.assert_not_called()


def test_existing_cs_returns_original_id_without_insert(cs_case):
    c = cs_case; c.find.return_value = 777
    assert c.run() == 777
    c.insert.assert_not_called()


def test_cs_error_propagates_without_internal_rollback(cs_case):
    c = cs_case; c.insert.side_effect = RuntimeError('CS failure')
    with pytest.raises(RuntimeError, match='CS failure'): c.run()
    assert c.connection.mock_calls == []


def test_owner_saves_request_before_cs_and_caches_success(saving):
    g = saving; trace = []
    g.service.side_effect = lambda **kw: trace.append('refund') or 601
    def cs(**kw):
        assert g.plan.refund_id == g.state.required_refund_id == kw['refund_id'] == 601
        assert kw['connection'] is g.context.connection
        trace.append('cs'); return 701
    g.cs_service.side_effect = cs
    assert g.save() == g.save() == 601
    assert trace == ['refund','cs'] and g.state.required_refund_cs_ticket_id == 701


def test_owner_request_failure_never_creates_cs(saving):
    g = saving; g.service.side_effect = RuntimeError('request failure')
    with pytest.raises(RuntimeError, match='request failure'): g.save()
    g.cs_service.assert_not_called()
    assert g.state.required_refund_cs_ticket_id is g.plan.refund_id is None


def test_owner_cs_failure_has_no_success_cache_and_propagates(saving):
    g = saving; g.cs_service.side_effect = RuntimeError('CS failure')
    with pytest.raises(RuntimeError, match='CS failure'): g.save()
    assert g.state.required_refund_cs_ticket_id is None
    assert g.plan.refund_id == 601  # All memory is provisional; failed owner State is discarded.


def test_owner_additional_refund_does_not_call_required_cs(saving):
    g = saving; g.plan.is_required = False
    assert g.save() == 601
    g.cs_service.assert_not_called()


def test_owner_before_request_has_no_cs_or_probability_trial(saving):
    g = saving
    assert g.save(g.plan.prepared_request.requested_at-timedelta(microseconds=1)) is None
    g.cs_service.assert_not_called(); g.service.assert_not_called()
