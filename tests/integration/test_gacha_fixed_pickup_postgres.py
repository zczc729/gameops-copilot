"""Real Service: candidate validation precedes every pull/cost write."""
from contextlib import contextmanager
from datetime import datetime
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import event,text

from src.database import engine
from src.generation_config import GAME_TIMEZONE
from src.repositories.master_data_repository import fetch_character_configs_by_id
from src.services import gacha_service as service

AT=datetime(2026,9,30,10,tzinfo=GAME_TIMEZONE)


class RecordedRandom(random.Random):
    def __init__(self):super().__init__(42);self.groups=[]
    def choices(self,population,weights=None,**kwargs):
        self.groups.append((list(population),list(weights)))
        return super().choices(population,weights=weights,**kwargs)


@pytest.fixture
def case(postgres_sample,monkeypatch):
    uid=postgres_sample[0]
    with engine.begin() as c:
        c.execute(text("""INSERT INTO ops.user_characters(user_id,character_id,acquired_at,
            acquisition_source,breakthrough_level,power_contribution)
            SELECT :uid,ch.character_id,ch.released_at,'historical',0,300 FROM ops.characters ch
            WHERE NOT EXISTS(SELECT 1 FROM ops.user_characters u WHERE u.user_id=:uid AND u.character_id=ch.character_id)"""),dict(uid=uid))
        c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'diamond',10,'initial_balance',:at)"),dict(uid=uid,at=AT))
    monkeypatch.setattr(service,'determine_gacha_pull_count',Mock(return_value=1))
    g=SimpleNamespace(uid=uid,chars=fetch_character_configs_by_id(),rng=RecordedRandom())
    g.run=lambda c:service.generate_and_save_gacha_pull_results_with_connection(c,uid,None,AT,'ADENA_PICKUP','normal',g.chars,g.rng)
    return g


def snapshot(c,uid):
    return {table:c.execute(text('SELECT to_jsonb(t)::text FROM ops.'+table+' t WHERE user_id=:uid ORDER BY 1'),dict(uid=uid)).scalars().all()
        for table in ['users','user_characters','user_resources','resource_transactions','gacha_pulls','growth_events']}


def set_levels(c,uid,mode):
    if mode=='common_exhausted':expression='CASE WHEN character_id=1 THEN 6 ELSE 0 END'
    elif mode=='pickup_excluded':expression='CASE WHEN character_id=8 THEN 6 ELSE 0 END'
    elif mode=='adena_only':expression='CASE WHEN character_id=8 THEN 0 ELSE 6 END'
    elif mode=='all_exhausted':expression='6'
    elif mode=='mid_sequence':expression='CASE WHEN character_id=8 THEN 0 WHEN character_id=1 THEN 5 ELSE 6 END'
    else:expression='0'
    c.execute(text('UPDATE ops.user_characters SET breakthrough_level='+expression+' WHERE user_id=:uid'),dict(uid=uid))


@contextmanager
def trace(c):
    sql=[];controls=[]
    def execute(conn,cursor,statement,parameters,execution_context,executemany):sql.append(statement)
    def commit(conn):controls.append('commit')
    def rollback(conn):controls.append('rollback')
    hooks=[('before_cursor_execute',execute),('commit',commit),('rollback',rollback)]
    for name,hook in hooks:event.listen(c,name,hook)
    try:yield sql,controls
    finally:
        for name,hook in hooks:event.remove(c,name,hook)


@pytest.mark.parametrize('mode',['normal','common_exhausted','pickup_excluded'])
def test_real_service_uses_fixed_pickup_weights_and_existing_ticket_ledger(case,mode):
    g=case
    with engine.begin() as c:
        set_levels(c,g.uid,mode)
        before=dict(c.execute(text('SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid'),dict(uid=g.uid)).all())
        transaction=c.get_transaction()
        with trace(c) as (sql,controls):results,ids,power=g.run(c)
        assert controls==[] and c.get_transaction() is transaction and not c.in_nested_transaction()
        assert len(results)==len(ids)==1
        groups,weights=g.rng.groups[0]
        if mode=='pickup_excluded':assert 'pickup_5' not in groups and results[0]['character_id']!=8
        else:assert weights[groups.index('pickup_5')]/sum(weights)==.03
        after=dict(c.execute(text('SELECT resource_type,balance FROM ops.user_resources WHERE user_id=:uid'),dict(uid=g.uid)).all())
        assert after['gacha_ticket']==before['gacha_ticket']-1
        assert after['diamond']==before['diamond'] and after['growth_material']==before['growth_material']
        assert c.execute(text("SELECT count(*) FROM ops.resource_transactions WHERE user_id=:uid AND transaction_type='gacha_cost' AND reference_id=:gid AND amount_delta=-1"),dict(uid=g.uid,gid=ids[0])).scalar_one()==1
        assert not any('SAVEPOINT' in statement for statement in sql)


@pytest.mark.parametrize('mode',['adena_only','all_exhausted','mid_sequence'])
def test_unavailable_candidate_set_has_no_db_writes_even_when_error_is_caught(case,monkeypatch,mode):
    g=case
    if mode=='mid_sequence':service.determine_gacha_pull_count.return_value=2
    with engine.begin() as c:
        set_levels(c,g.uid,mode);before=snapshot(c,g.uid);transaction=c.get_transaction()
        with trace(c) as (sql,controls):
            with pytest.raises(ValueError):g.run(c)
        assert controls==[] and c.get_transaction() is transaction and transaction.is_active
        assert not any(s.lstrip().startswith(('INSERT','UPDATE','DELETE')) for s in sql)
        assert snapshot(c,g.uid)==before
        assert len(g.rng.groups)==(1 if mode=='mid_sequence' else 0)


@pytest.mark.parametrize('mode',['adena_only','all_exhausted'])
def test_unavailable_summon_propagates_and_rolls_back_entire_outer_transaction(case,mode):
    g=case
    with engine.begin() as c:set_levels(c,g.uid,mode)
    with engine.connect() as c:before=snapshot(c,g.uid)
    with pytest.raises(ValueError):
        with engine.begin() as c:
            c.execute(text("INSERT INTO ops.resource_transactions(user_id,resource_type,amount_delta,transaction_type,occurred_at) VALUES(:uid,'gold',1,'admin_adjustment',:at)"),dict(uid=g.uid,at=AT))
            g.run(c)
    with engine.connect() as c:assert snapshot(c,g.uid)==before
