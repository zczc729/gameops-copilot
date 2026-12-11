"""격리 PostgreSQL fixture에서 CS 저장·제약조건·rollback을 검증한다."""
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from src.database import engine
from src.db_tables import cs_tickets
from src.generators.cs_generator import generate_crash_cs_ticket_record
from src.repositories.cs_repository import insert_crash_cs_ticket
from src.services.cs_service import generate_and_save_crash_cs_ticket_with_connection


@pytest.fixture
def postgres_cs_context(postgres_sample):
    user_id = postgres_sample[0]
    crashed_at = datetime(2026, 9, 30, 12, tzinfo=timezone.utc)
    with engine.begin() as connection:
        session_id = connection.execute(text("""
            INSERT INTO ops.sessions (user_id, game_version_id, platform, started_at, ended_at, end_reason)
            VALUES (:uid, 1, 'ios', :start, :end, 'crash') RETURNING session_id
        """), dict(uid=user_id, start=crashed_at - timedelta(minutes=5), end=crashed_at)).scalar_one()
        crash_id = connection.execute(text("""
            INSERT INTO ops.crash_events (user_id, session_id, game_version_id, occurred_at, crash_code)
            VALUES (:uid, :sid, 1, :crash, 'CS_TEST') RETURNING crash_event_id
        """), dict(uid=user_id, sid=session_id, crash=crashed_at)).scalar_one()
    record = generate_crash_cs_ticket_record(user_id, crash_id, 3, crashed_at, random.Random(1729))
    return SimpleNamespace(user_id=user_id, crash_id=crash_id, crashed_at=crashed_at, record=record)


def test_postgres_cs_columns_checks_and_foreign_keys(postgres_cs_context):
    inspector = inspect(engine)
    columns = {column['name']: column for column in inspector.get_columns('cs_tickets', schema='ops')}
    assert set(columns) == set(cs_tickets.c.keys()) == {
        'cs_ticket_id', 'user_id', 'created_at', 'category', 'subject', 'content', 'status',
        'related_stage_id', 'related_payment_id', 'related_crash_event_id',
    }
    assert {name: str(column['type']) for name, column in columns.items()} == {
        'cs_ticket_id': 'BIGINT', 'user_id': 'BIGINT', 'created_at': 'TIMESTAMP',
        'category': 'VARCHAR(30)', 'subject': 'VARCHAR(200)', 'content': 'TEXT',
        'status': 'VARCHAR(20)', 'related_stage_id': 'SMALLINT',
        'related_payment_id': 'BIGINT', 'related_crash_event_id': 'BIGINT',
    }
    assert columns['created_at']['type'].timezone is True
    assert columns['cs_ticket_id']['identity'] is not None
    assert {name for name, column in columns.items() if column['nullable']} == {
        'related_stage_id', 'related_payment_id', 'related_crash_event_id',
    }
    checks = {item['name'] for item in inspector.get_check_constraints('cs_tickets', schema='ops')}
    assert checks == {'ck_cs_tickets_category', 'ck_cs_tickets_status', 'ck_cs_tickets_subject', 'ck_cs_tickets_content'}
    foreign_keys = {tuple(item['constrained_columns']):
                    (item['referred_schema'], item['referred_table'], tuple(item['referred_columns']))
                    for item in inspector.get_foreign_keys('cs_tickets', schema='ops')}
    assert foreign_keys == {
        ('user_id',): ('ops', 'users', ('user_id',)),
        ('related_stage_id',): ('ops', 'stages', ('stage_id',)),
        ('related_payment_id',): ('ops', 'payments', ('payment_id',)),
        ('related_crash_event_id',): ('ops', 'crash_events', ('crash_event_id',)),
    }
    with engine.connect() as connection:
        assert 160000 <= int(connection.execute(text('SHOW server_version_num')).scalar_one()) < 170000


def test_postgres_cs_repository_commits_exact_record_and_references(postgres_cs_context):
    context = postgres_cs_context
    with engine.begin() as connection:
        ticket_id = insert_crash_cs_ticket(connection, context.record)
        assert connection.in_transaction()
    with engine.connect() as connection:
        saved = dict(connection.execute(text('SELECT * FROM ops.cs_tickets WHERE cs_ticket_id=:id'),
                                        {'id': ticket_id}).mappings().one())
        assert saved == {'cs_ticket_id': ticket_id, **context.record}
        linked = connection.execute(text("""
            SELECT c.user_id, u.user_id AS owner, s.stage_id, c.crash_event_id, c.occurred_at
            FROM ops.cs_tickets t JOIN ops.users u ON u.user_id=t.user_id
            JOIN ops.crash_events c ON c.crash_event_id=t.related_crash_event_id
            JOIN ops.stages s ON s.stage_id=t.related_stage_id WHERE t.cs_ticket_id=:id
        """), {'id': ticket_id}).mappings().one()
        assert linked['user_id'] == linked['owner'] == context.user_id
        assert linked['stage_id'] == 3
        assert linked['crash_event_id'] == context.crash_id
        assert 60 <= (saved['created_at'] - linked['occurred_at']).total_seconds() <= 86400


@pytest.mark.parametrize('probability, count', [(0.0, 0), (1.0, 1)])
def test_postgres_real_cs_service_probability_endpoints(postgres_cs_context, probability, count):
    context = postgres_cs_context
    with engine.begin() as connection:
        result = generate_and_save_crash_cs_ticket_with_connection(
            connection, context.user_id, context.crash_id, 3, context.crashed_at, probability, random.Random(42),
        )
        assert connection.in_transaction()
    assert (result is None) == (count == 0)
    with engine.connect() as connection:
        tickets = connection.execute(text('SELECT * FROM ops.cs_tickets WHERE user_id=:uid'),
                                     {'uid': context.user_id}).mappings().all()
        assert len(tickets) == count
        if count:
            ticket = tickets[0]
            assert ticket['cs_ticket_id'] == result
            assert ticket['related_crash_event_id'] == context.crash_id
            assert ticket['related_stage_id'] == 3
            assert ticket['category'] == 'crash' and ticket['status'] == 'open'
            assert ticket['subject'].strip() and ticket['content'].strip()
            assert ticket['related_payment_id'] is None
            assert 60 <= (ticket['created_at'] - context.crashed_at).total_seconds() <= 86400


@pytest.mark.parametrize('field, value, constraint, state', [
    ('user_id', -1, 'fk_cs_tickets_user', '23503'),
    ('related_crash_event_id', -1, 'fk_cs_tickets_crash_event', '23503'),
    ('related_stage_id', -1, 'fk_cs_tickets_stage', '23503'),
    ('category', 'invalid', 'ck_cs_tickets_category', '23514'),
    ('status', 'invalid', 'ck_cs_tickets_status', '23514'),
    ('subject', '', 'ck_cs_tickets_subject', '23514'),
    ('subject', '   ', 'ck_cs_tickets_subject', '23514'),
    ('content', '', 'ck_cs_tickets_content', '23514'),
    ('content', '   ', 'ck_cs_tickets_content', '23514'),
    ('subject', 'x' * 201, None, '22001'),
    ('user_id', None, None, '23502'),
    ('created_at', None, None, '23502'),
    ('category', None, None, '23502'),
    ('subject', None, None, '23502'),
    ('content', None, None, '23502'),
    ('status', None, None, '23502'),
])
def test_postgres_cs_rejects_invalid_record_and_rolls_back_prior_insert(
    postgres_cs_context, field, value, constraint, state,
):
    context = postgres_cs_context
    with pytest.raises((IntegrityError, DataError)) as error:
        with engine.begin() as connection:
            # A valid earlier INSERT must also disappear when the later INSERT fails.
            ticket_id = insert_crash_cs_ticket(connection, context.record)
            assert connection.execute(text('SELECT COUNT(*) FROM ops.cs_tickets WHERE cs_ticket_id=:id'),
                                      {'id': ticket_id}).scalar_one() == 1
            insert_crash_cs_ticket(connection, {**context.record, field: value})
    assert error.value.orig.sqlstate == state
    if constraint:
        assert error.value.orig.diag.constraint_name == constraint
    with engine.connect() as connection:
        assert connection.execute(text('SELECT COUNT(*) FROM ops.cs_tickets WHERE user_id=:uid'),
                                  {'uid': context.user_id}).scalar_one() == 0
