"""D2 ordering and sealed input/INSERT receipt contracts, without balances or SQL."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from src.models.analysis_refund_models import PlannedAnalysisRefund
from src.models.refund_models import PreparedRefundRequest
from src.repositories.resource_transaction_receipts import capture_resource_transaction_ids, record_resource_transaction_ids
from src.services import data_generation_service as owner

AT=datetime(2026,9,30,12,tzinfo=timezone.utc)
KEY=owner._AnalysisEconomicEventKey
KINDS=("payment","reward","mission","growth","stamina")


@pytest.mark.parametrize("kind",KINDS)
def test_closed_same_time_selector_runs_original_timeline_before_refund(kind):
    position=owner._AnalysisEconomicExecutionPosition(known_before=AT+timedelta(microseconds=1))
    assert owner._select_next_analysis_economic_event(position,KEY(AT,kind,0,None),KEY(AT,"refund_completion",1,None))=="timeline"
    position.last_processed_key=KEY(AT,kind,0,None)
    assert owner._select_next_analysis_economic_event(position,None,KEY(AT,"refund_completion",1,None))=="refund_completion"


@pytest.mark.parametrize("left,right",[(a,b) for a in KINDS for b in KINDS])
def test_timeline_tie_order_follows_only_existing_priorities(left,right):
    position=owner._AnalysisEconomicExecutionPosition(KEY(AT,left,1,None),AT+timedelta(seconds=1))
    actual=owner._select_next_analysis_economic_event(position,KEY(AT,right,1,None),None)
    assert actual==("timeline" if KINDS.index(left)<KINDS.index(right) else "wait")


@pytest.mark.parametrize("previous,next_sequence,expected",[(1,2,"refund_completion"),(2,1,"wait"),(1,1,"wait")])
def test_completions_use_logical_sequence_not_db_ids(previous,next_sequence,expected):
    position=owner._AnalysisEconomicExecutionPosition(KEY(AT,"refund_completion",previous,None),AT+timedelta(seconds=1))
    assert owner._select_next_analysis_economic_event(position,None,KEY(AT,"refund_completion",next_sequence,None))==expected
    assert owner._select_next_analysis_economic_event(position,KEY(AT,"payment",10,None),None)=="wait"


@pytest.fixture
def batch(monkeypatch):
    connection=Mock(spec=Connection);connection.info={};connection.in_transaction.return_value=True
    context=SimpleNamespace(connection=connection,user_profile=SimpleNamespace(user_id=42))
    plan=PlannedAnalysisRefund(PreparedRefundRequest(42,1,"additional","purchase_regret",100,AT-timedelta(hours=1),"approved",AT),1,refund_id=99)
    runtime=owner._AnalysisEconomicRuntime(connection,42,previous_end=AT-timedelta(seconds=1))
    runtime.position.known_before=AT+timedelta(seconds=1)
    runtime.pending_completions=(plan,)
    guard=Mock(return_value=None);rows=Mock(return_value=[])
    monkeypatch.setattr(owner,"_check_analysis_refund_gap_ledger_safety",guard)
    monkeypatch.setattr(owner,"fetch_analysis_batch_resource_rows",rows)
    return SimpleNamespace(context=context,runtime=runtime,plan=plan,guard=guard,rows=rows)


@pytest.mark.parametrize("proof",[None,AT-timedelta(microseconds=1),AT])
def test_unclosed_time_does_not_query_or_execute_any_part_of_batch(batch,proof):
    g=batch;g.runtime.position.known_before=proof
    assert owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan])=="d2_input_open"
    g.guard.assert_not_called();g.rows.assert_not_called()
    assert g.runtime.same_time_batch is None and not g.plan.completion_attempted


def test_preexisting_equal_time_ledger_remains_blocked_before_receipts_exist(batch):
    g=batch;g.guard.return_value="request_only_database_frontier"
    assert owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan])==g.guard.return_value
    assert g.runtime.same_time_batch is None
    g.guard.assert_called_once();g.rows.assert_not_called()


def test_receipts_keep_actual_ids_and_reject_unowned_rows_instead_of_adopting_them(batch):
    g=batch;key=KEY(AT,"mission",0,None)
    assert owner._open_analysis_economic_batch(g.context,g.runtime,AT,(key,),[g.plan]) is None
    g.rows.return_value=[dict(resource_transaction_id=71,occurred_at=AT,transaction_type="daily_mission_reward")]
    owner._record_analysis_economic_batch_receipt(g.context,g.runtime,key,[71])
    assert g.runtime.same_time_batch.receipts==[(key,(71,))]
    g.rows.return_value.append(dict(resource_transaction_id=72,occurred_at=AT,transaction_type="admin_adjustment"))
    with pytest.raises(RuntimeError,match="unowned"):
        owner._check_analysis_economic_batch_receipts(g.context,g.runtime)
    assert g.runtime.same_time_batch.receipts==[(key,(71,))]


@pytest.mark.parametrize("problem",["missing","future","different-event","root-transaction"])
def test_invalid_receipts_or_changed_transaction_never_authorize_completion(batch,problem):
    g=batch;key=KEY(AT,"payment",1,None)
    owner._open_analysis_economic_batch(g.context,g.runtime,AT,(key,),[g.plan])
    if problem!="missing":g.rows.return_value=[dict(resource_transaction_id=9,occurred_at=AT+timedelta(microseconds=problem=="future"),
        transaction_type="stage_reward" if problem=="different-event" else "payment_grant")]
    if problem=="root-transaction":g.context.connection.get_transaction.return_value=object()
    with pytest.raises(RuntimeError):owner._record_analysis_economic_batch_receipt(g.context,g.runtime,key,[9])
    assert not g.plan.completion_attempted


def test_late_plan_cannot_reopen_sealed_batch_even_with_higher_sequence(batch):
    g=batch
    owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan])
    late=PlannedAnalysisRefund(g.plan.prepared_request,2,refund_id=8)
    with pytest.raises(RuntimeError,match="late input"):
        owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan,late])


def test_receipt_capture_is_scoped_independent_and_cleans_up_on_failure():
    first,second=SimpleNamespace(info={}),SimpleNamespace(info={})
    with pytest.raises(ValueError):
        with capture_resource_transaction_ids(first) as ids:
            record_resource_transaction_ids(first,[3,7])
            record_resource_transaction_ids(second,[8])
            assert ids==[3,7]
            with pytest.raises(RuntimeError,match="nested"):
                with capture_resource_transaction_ids(first):pass
            raise ValueError("caller rolls back")
    assert not first.info and not second.info
    record_resource_transaction_ids(first,[99])
    assert ids==[3,7]


@pytest.mark.parametrize("priority",[0,1,3])
def test_partially_published_same_time_input_does_not_query_or_start_batch(batch,priority):
    g=batch
    g.runtime.timeline_cursor=SimpleNamespace(input_closed=False,published_through=(AT,priority))
    assert owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan])=="d2_input_open"
    assert g.runtime.same_time_batch is None
    g.guard.assert_not_called()


@pytest.mark.parametrize("keys",[(KEY(AT,"growth",0,None),KEY(AT,"payment",1,None)),
    (KEY(AT,"payment",1,None),KEY(AT,"payment",1,None)),(KEY(AT,"daily_recovery",0,None),)])
def test_batch_cannot_invent_input_order_duplicates_or_daily_priority(batch,keys):
    with pytest.raises(ValueError,match="unique ordered"):
        owner._open_analysis_economic_batch(batch.context,batch.runtime,AT,keys,[batch.plan])
    batch.guard.assert_not_called()


def test_source_proof_cannot_disappear_after_first_same_time_event(batch):
    g=batch;key=KEY(AT,"mission",0,None)
    owner._open_analysis_economic_batch(g.context,g.runtime,AT,(key,),[g.plan])
    g.rows.return_value=[dict(resource_transaction_id=71,occurred_at=AT,transaction_type="daily_mission_reward")]
    owner._record_analysis_economic_batch_receipt(g.context,g.runtime,key,[71])
    g.runtime.position.known_before=None
    with pytest.raises(RuntimeError,match="source proof changed"):
        owner._open_analysis_economic_batch(g.context,g.runtime,AT,(),[g.plan])


def test_receipt_cleanup_does_not_mask_original_failure_when_connection_is_closed():
    class ClosingConnection:
        def __init__(self):self.closed=False;self.original_info={}
        @property
        def info(self):
            if self.closed:raise RuntimeError("connection is closed")
            return self.original_info
    connection=ClosingConnection()
    with pytest.raises(ValueError,match="original failure"):
        with capture_resource_transaction_ids(connection):
            connection.closed=True
            raise ValueError("original failure")
    assert connection.original_info=={}


def test_zero_effect_previous_delivery_cannot_authorize_a_late_unsealed_completion(batch):
    g=batch;g.plan.plan_sequence=2
    state=owner._AnalysisPeriodState(refund_plans=[g.plan],next_refund_plan_sequence=3)
    state.economic_runtime=g.runtime
    g.runtime.source_boundaries={"closed_gap":AT+timedelta(seconds=1)}
    g.runtime.input_closed=True
    g.runtime.position.last_processed_key=KEY(AT,"refund_completion",1,None)
    assert owner._advance_analysis_economy(g.context,state,g.runtime)=="wait"
    assert g.runtime.wait_reason=="request_only_unowned_same_time_position"
    g.guard.assert_not_called();g.rows.assert_not_called()
    assert not g.plan.completion_attempted
