"""Real acquired character/Party/Stage and owner CS, independent refund cause."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json

import pytest
from sqlalchemy import event,text
from sqlalchemy.exc import DBAPIError

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.generators import stage_attempt_generator as stage
from src.services import cs_service,data_generation_service as owner,stage_attempt_service as storage
from src.services.gacha_service import save_new_gacha_pull_result
from test_analysis_period_payment_postgres import context,record,fixed_sessions,canonical_state,assert_ledger,set_payer


class PartyDraw:
    def __init__(self,rng,include):self.rng,self.include=rng,include
    def random(self):self.rng.random();return 0 if self.include else .999999
    def __getattr__(self,name):return getattr(self.rng,name)


@pytest.fixture
def episode(context,monkeypatch):
    at=datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)
    acquired=datetime(2026,9,26,10,tzinfo=GAME_TIMEZONE)
    with engine.begin() as c:
        save_new_gacha_pull_result(c,context.user_id,None,acquired,'ADENA_PICKUP','free',0,8,300,'free_gacha')
        c.execute(text('UPDATE ops.users SET current_stage_id=1 WHERE user_id=:uid'),dict(uid=context.user_id))
    context.arguments['mission_policy_enabled']=True
    g=SimpleNamespace(context=context,at=at,include=True,states=[],sessions=[record(context,at,30)])
    fixed_sessions(context,monkeypatch,g.sessions)
    party=storage.generate_stage_session_party
    monkeypatch.setattr(storage,'generate_stage_session_party',lambda **kw:party(**{**kw,'rng':PartyDraw(kw['rng'],g.include)}))
    monkeypatch.setattr(stage,'select_stage_id_for_attempt',Mock(return_value=1))
    monkeypatch.setattr(stage,'determine_stage_attempt_count',Mock(return_value=3))
    monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=False))
    monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(return_value='win'))
    monkeypatch.setattr(stage,'determine_stage_attempt_duration',Mock(return_value=60))
    timing=stage.generate_stage_attempt_timing
    monkeypatch.setattr(stage,'generate_stage_attempt_timing',lambda **kw:timing(**{**kw,'rng':SimpleNamespace(randint=lambda lo,hi:lo)}))
    monkeypatch.setattr(stage,'determine_post_loss_action',Mock(return_value='immediate_retry'))
    monkeypatch.setattr(owner,'generate_and_save_daily_growth_action_with_connection',Mock(return_value=None))
    monkeypatch.setattr(owner,'generate_and_save_gacha_pull_results_with_connection',Mock(return_value=None))
    g.trial=Mock(return_value=True);monkeypatch.setattr(cs_service,'should_generate_incident_c_cs',g.trial)
    observe=owner._observe_analysis_incident_c
    def watch(c,state,*args):
        g.rng=c.rng
        if not any(s is state for s in g.states):g.states.append(state)
        return observe(c,state,*args)
    monkeypatch.setattr(owner,'_observe_analysis_incident_c',watch)
    g.run=lambda:owner.generate_and_save_user_analysis_period(**context.arguments)
    return g


def general(c,uid):
    return c.execute(text("SELECT * FROM ops.cs_tickets WHERE user_id=:uid AND category='balance' AND related_payment_id IS NULL"),dict(uid=uid)).mappings().all()


@pytest.mark.parametrize('incremental',[False,True])
@pytest.mark.parametrize('outcome',['win','loss'])
@pytest.mark.parametrize('positive',[False,True])
def test_real_owner_first_normal_party_battle_once_for_both_execution_paths(episode,monkeypatch,incremental,outcome,positive):
    g=episode;g.context.arguments['mission_policy_enabled']=incremental;g.trial.return_value=positive
    monkeypatch.setattr(stage,'determine_stage_battle_result',Mock(return_value=outcome))
    g.run();g.trial.assert_called_once_with(1729)
    assert g.states[0].balance_cs_checked
    with engine.connect() as c:
        first=c.execute(text("SELECT a.stage_id,a.ended_at FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid AND a.attempted_at>=:at ORDER BY a.ended_at LIMIT 1"),dict(uid=g.context.user_id,at=g.at)).one()
        cs=general(c,g.context.user_id)
        assert len(cs)==int(positive)
        if positive:
            assert cs[0]['created_at']==first.ended_at==g.at+timedelta(minutes=1)
            assert cs[0]['related_stage_id']==first.stage_id==1 and cs[0]['status']=='open'
            assert g.states[0].balance_cs_ticket_id==cs[0]['cs_ticket_id']
        assert c.execute(text('SELECT count(*) FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'),dict(uid=g.context.user_id)).scalar_one()==0
        assert_ledger(c,g.context.user_id)


@pytest.mark.parametrize('control',['not_owned','not_selected','before_release','interrupted'])
def test_no_qualifying_actual_experience_never_draws(episode,monkeypatch,control):
    g=episode
    if control=='not_owned':
        with engine.begin() as c:c.execute(text('DELETE FROM ops.user_characters WHERE user_id=:uid AND character_id=8'),dict(uid=g.context.user_id))
    if control=='not_selected':g.include=False
    if control=='before_release':g.sessions[:]=[record(g.context,g.at.replace(day=25),30)]
    if control=='interrupted':
        monkeypatch.setattr(stage,'should_generate_crash',Mock(return_value=True))
        monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='stop_playing_same_day'))
    g.run();g.trial.assert_not_called()
    with engine.connect() as c:assert general(c,g.context.user_id)==[]


def test_initial_crash_does_not_qualify_but_next_normal_battle_does(episode,monkeypatch):
    g=episode
    crash=Mock(side_effect=[True]+[False]*30)
    monkeypatch.setattr(stage,'should_generate_crash',crash)
    monkeypatch.setattr(owner,'select_post_crash_behavior',Mock(return_value='stop_playing_same_day'))
    g.sessions.append(record(g.context,g.at+timedelta(days=1),30))
    g.run();g.trial.assert_called_once()
    with engine.connect() as c:
        cs,=general(c,g.context.user_id)
        assert cs['created_at']==g.at+timedelta(days=1,minutes=1)


@pytest.mark.parametrize('after',[False,True])
def test_same_user_general_and_required_refund_cs_are_distinct_causes(episode,monkeypatch,after):
    g=episode;set_payer(g.context,'high',seed=1729)
    prepare=owner.prepare_refund_request
    monkeypatch.setattr(owner,'prepare_refund_request',lambda **kw:replace(prepare(**kw),
        requested_at=kw['context'].paid_at+timedelta(seconds=300 if after else 30),
        review_status='requested',completion_candidate_at=None))
    monkeypatch.setattr(owner,'should_generate_additional_refund',Mock(return_value=False))
    owner.generate_and_save_user_analysis_period(**g.context.arguments,required_refund_source='balance_complaint')
    g.trial.assert_called_once()
    with engine.connect() as c:
        cs=c.execute(text("SELECT * FROM ops.cs_tickets WHERE user_id=:uid AND category='balance' ORDER BY created_at"),dict(uid=g.context.user_id)).mappings().all()
        assert len(cs)==2
        generic,=general(c,g.context.user_id)
        required,=[r for r in cs if r['related_payment_id'] is not None]
        assert (generic['created_at']<required['created_at']) is after
        assert generic['related_stage_id']==1 and required['related_stage_id'] is None
        refund=c.execute(text('SELECT r.* FROM ops.refunds r JOIN ops.payments p USING(payment_id) WHERE p.user_id=:uid'),dict(uid=g.context.user_id)).mappings().one()
        assert refund['payment_id']==required['related_payment_id'] and refund['requested_at']==required['created_at']
        assert_ledger(c,g.context.user_id)


def test_cs_constraint_error_rolls_back_all_user_owner_writes(episode,monkeypatch):
    g=episode;insert=cs_service.insert_incident_c_cs_ticket
    monkeypatch.setattr(cs_service,'insert_incident_c_cs_ticket',lambda c,r:insert(c,{**r,'status':'invalid'}))
    with engine.connect() as c:before=canonical_state(c,g.context.user_id)
    with pytest.raises(DBAPIError) as error:g.run()
    assert error.value.orig.sqlstate=='23514'
    with engine.connect() as c:
        assert canonical_state(c,g.context.user_id)==before and general(c,g.context.user_id)==[]


@pytest.mark.parametrize('mismatch',['user','nonfirst','time','unpersisted'])
def test_service_revalidates_actual_user_first_battle_and_time(episode,mismatch):
    g=episode;g.run()
    with engine.connect() as c:
        battles=c.execute(text('SELECT a.stage_attempt_id,a.ended_at FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid AND a.attempted_at>=:at ORDER BY a.ended_at'),dict(uid=g.context.user_id,at=g.at)).all()
    uid=g.context.user_id;aid,at=battles[0]
    if mismatch=='user':uid=g.context.other_id
    if mismatch=='nonfirst':aid,at=battles[1]
    if mismatch=='time':at-=timedelta(microseconds=1)
    if mismatch=='unpersisted':aid=9_000_000_000_000_000_000
    with engine.begin() as c:
        with pytest.raises(ValueError):cs_service.generate_and_save_incident_c_cs_ticket_with_connection(c,uid,aid,at,1729)
    assert g.trial.call_count==1


def test_existing_general_cs_returns_same_id_without_another_draw(episode):
    g=episode;g.run()
    with engine.begin() as c:
        cs,=general(c,g.context.user_id)
        aid=c.execute(text('SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid AND a.ended_at=:at'),dict(uid=g.context.user_id,at=cs['created_at'])).scalar_one()
        for _ in range(2):
            assert cs_service.generate_and_save_incident_c_cs_ticket_with_connection(c,g.context.user_id,aid,cs['created_at'],1729)==cs['cs_ticket_id']
    assert g.trial.call_count==1


@pytest.mark.parametrize('positive',[True,False])
def test_normal_experiences_across_sessions_and_dates_do_not_redraw(episode,positive):
    g=episode;g.trial.return_value=positive
    g.sessions.append(record(g.context,g.at+timedelta(days=1),30))
    g.run();g.trial.assert_called_once()
    with engine.connect() as c:
        assert len(general(c,g.context.user_id))==int(positive)


def test_concurrent_direct_calls_return_one_general_cs(episode):
    g=episode;g.run()
    with engine.begin() as c:
        cs,=general(c,g.context.user_id)
        at=cs['created_at']
        aid=c.execute(text('SELECT a.stage_attempt_id FROM ops.stage_attempts a JOIN ops.sessions s USING(session_id) WHERE s.user_id=:uid AND a.ended_at=:at'),dict(uid=g.context.user_id,at=at)).scalar_one()
        c.execute(text('DELETE FROM ops.cs_tickets WHERE cs_ticket_id=:id'),dict(id=cs['cs_ticket_id']))
    inserted=Event();waiting=Event()
    def first():
        with engine.begin() as c:
            result=cs_service.generate_and_save_incident_c_cs_ticket_with_connection(c,g.context.user_id,aid,at,1729)
            inserted.set();assert waiting.wait(10);return result
    def second():
        assert inserted.wait(10)
        with engine.begin() as c:
            c.execute(text("SET LOCAL lock_timeout='5s'"))
            def capture(conn,cursor,statement,parameters,execution_context,executemany):
                if 'FOR UPDATE' in statement:waiting.set()
            event.listen(c,'before_cursor_execute',capture)
            try:return cs_service.generate_and_save_incident_c_cs_ticket_with_connection(c,g.context.user_id,aid,at,1729)
            finally:event.remove(c,'before_cursor_execute',capture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        one=pool.submit(first);two=pool.submit(second)
        assert one.result(timeout=20)==two.result(timeout=20)
    assert g.trial.call_count==2  # original owner + one new committed CS after test-only deletion
    with engine.connect() as c:assert len(general(c,g.context.user_id))==1


def test_general_cs_has_no_economic_or_behavior_rng_effect(episode,monkeypatch):
    g=episode;outputs=[];active=True;save=owner.generate_and_save_incident_c_cs_ticket_with_connection
    @contextmanager
    def rollback():
        with engine.connect() as c:
            transaction=c.begin()
            try:
                yield c;outputs.append((canonical_state(c,g.context.user_id),g.rng.getstate()))
            finally:transaction.rollback()
    monkeypatch.setattr(owner,'engine',SimpleNamespace(begin=rollback))
    monkeypatch.setattr(owner,'generate_and_save_incident_c_cs_ticket_with_connection',lambda **kw:save(**kw) if active else None)
    g.run();active=False;g.run()
    assert outputs[0]==outputs[1]


def test_actual_general_cs_sql_has_only_user_lock_reads_and_cs_insert(episode,monkeypatch):
    g=episode;save=owner.generate_and_save_incident_c_cs_ticket_with_connection;sql=[]
    def trace(**kw):
        c=kw['connection']
        def capture(conn,cursor,statement,parameters,execution_context,executemany):sql.append(statement)
        event.listen(c,'before_cursor_execute',capture)
        try:return save(**kw)
        finally:event.remove(c,'before_cursor_execute',capture)
    monkeypatch.setattr(owner,'generate_and_save_incident_c_cs_ticket_with_connection',trace)
    g.run()
    assert len(sql)==4 and 'FOR UPDATE' in sql[0] and 'ops.users' in sql[0]
    assert sql[-1].startswith('INSERT INTO ops.cs_tickets ')
    assert not any(s.lstrip().startswith(('UPDATE','DELETE','SAVEPOINT','COMMIT','ROLLBACK')) for s in sql)
    assert not any('ops.refunds' in s or 'ops.payments' in s for s in sql)
    print('GENERAL_BALANCE_CS_SQL='+json.dumps(sql,ensure_ascii=False))
