"""Read/lock real free-summon facts; no wallet qualification or resource writes."""
from datetime import datetime
from sqlalchemy import text


def fetch_free_gacha_context_for_update(connection, user_id, session_id, at):
    """Validate actual ownership/time/state in the caller's existing transaction.

    Read the already settled prefix, without closing a source or changing any
    timestamp. Future acquisition/growth/pull/ledger state cannot feed this action.
    """
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in (user_id, session_id)):
        raise ValueError('free gacha requires positive user/session IDs')
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise ValueError('free gacha time must be aware')
    transaction = connection.get_transaction()
    if transaction is None or not transaction.is_active:
        raise RuntimeError('free gacha requires an active caller transaction')
    power = connection.execute(text('SELECT current_power FROM ops.users WHERE user_id=:uid FOR UPDATE'),
                               dict(uid=user_id)).scalar_one()
    session = connection.execute(text('''SELECT started_at,ended_at,end_reason FROM ops.sessions
        WHERE user_id=:uid AND session_id=:sid FOR UPDATE'''), dict(uid=user_id, sid=session_id)).one_or_none()
    if (session is None or session.end_reason != 'logout' or session.ended_at is None
            or not session.started_at < session.ended_at or not session.started_at <= at <= session.ended_at):
        raise ValueError('free gacha requires a valid normal Session/time')
    latest = connection.execute(text('''SELECT greatest(
        (SELECT max(occurred_at) FROM ops.resource_transactions WHERE user_id=:uid),
        (SELECT max(occurred_at) FROM ops.growth_events WHERE user_id=:uid),
        (SELECT max(pulled_at) FROM ops.gacha_pulls WHERE user_id=:uid),
        (SELECT max(acquired_at) FROM ops.user_characters WHERE user_id=:uid))'''), dict(uid=user_id)).scalar_one()
    if latest is not None and latest > at:
        raise ValueError('free gacha cannot use future economic/character state')
    return int(power)
