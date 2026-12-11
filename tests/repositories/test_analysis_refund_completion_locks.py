from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

from src.repositories import refund_repository as repository


@pytest.fixture
def connection():
    connection = Mock(spec=Connection)
    connection.in_transaction.return_value = True
    connection.get_execution_options.return_value = {}
    connection.connection.driver_connection.autocommit = False
    connection.get_isolation_level.return_value = 'READ COMMITTED'
    first, second = Mock(), Mock()
    first.scalar_one_or_none.return_value = 42
    second.mappings.return_value.one_or_none.return_value = dict(
        payment_id=501, amount_krw=600, requested_at=datetime(2026, 9, 26, tzinfo=timezone.utc),
        reason='purchase_regret', status='approved', completed_at=None)
    connection.execute.side_effect = [first, second]
    connection.payment_result = first
    connection.refund_result = second
    return connection


def sql(query):
    return str(query.compile(dialect=postgresql.dialect()))


def test_payment_is_locked_before_refund_and_no_transaction_control_is_owned(connection):
    row = repository.fetch_analysis_refund_request_for_update(connection, 42, 501, 601)
    queries = [sql(call.args[0]) for call in connection.execute.call_args_list]
    assert len(queries) == 2
    assert 'FROM ops.payments' in queries[0] and queries[0].endswith('FOR UPDATE')
    assert 'FROM ops.refunds' in queries[1] and queries[1].endswith('FOR UPDATE')
    assert row['payment_id'] == 501
    connection.begin.assert_not_called()
    connection.begin_nested.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


@pytest.mark.parametrize('case', ['no_transaction', 'autocommit', 'driver_autocommit', 'repeatable_read', 'serializable'])
def test_unsupported_transaction_cannot_release_locks_or_read_a_stale_snapshot(connection, case):
    if case == 'no_transaction':
        connection.in_transaction.return_value = False
    elif case == 'autocommit':
        connection.get_execution_options.return_value = {'isolation_level': 'AUTOCOMMIT'}
    elif case == 'driver_autocommit':
        connection.connection.driver_connection.autocommit = True
    else:
        connection.get_isolation_level.return_value = case.replace('_', ' ').upper()
    with pytest.raises((ValueError, RuntimeError)):
        repository.fetch_analysis_refund_request_for_update(connection, 42, 501, 601)
    connection.execute.assert_not_called()


@pytest.mark.parametrize('case', ['missing_payment', 'wrong_owner', 'missing_refund', 'wrong_payment'])
def test_actual_identity_is_checked_under_locks(connection, case):
    first, second = connection.payment_result, connection.refund_result
    if case in {'missing_payment', 'wrong_owner'}:
        first.scalar_one_or_none.return_value = None if case == 'missing_payment' else 99
    elif case == 'missing_refund':
        second.mappings.return_value.one_or_none.return_value = None
    else:
        second.mappings.return_value.one_or_none.return_value['payment_id'] = 502
    with pytest.raises(ValueError):
        repository.fetch_analysis_refund_request_for_update(connection, 42, 501, 601)


def test_balances_lock_in_resource_order_deduplicate_and_default_missing_rows_to_zero(connection):
    connection.execute.side_effect = None
    connection.execute.return_value.mappings.return_value.all.return_value = [
        dict(resource_type='diamond', balance=60), dict(resource_type='gold', balance=50)]
    balances = repository.fetch_refund_resource_balances_for_update(
        connection, 42, ['gold', 'growth_material', 'diamond', 'gold', 'gacha_ticket'])
    assert balances == dict(diamond=60, gacha_ticket=0, gold=50, growth_material=0)
    query = connection.execute.call_args.args[0]
    compiled = query.compile(dialect=postgresql.dialect())
    assert 'ORDER BY ops.user_resources.resource_type FOR UPDATE' in str(compiled)
    assert ['diamond', 'gacha_ticket', 'gold', 'growth_material'] in compiled.params.values()


def test_empty_revoke_does_not_lock_or_query_any_resource(connection):
    assert repository.fetch_refund_resource_balances_for_update(connection, 42, []) == {}
    connection.execute.assert_not_called()
