"""Scoped receipts from actual INSERT results; no SQL, IDs inferred from time, or balance calculation."""
from contextlib import contextmanager
from typing import Iterator, Sequence

from sqlalchemy.engine import Connection


_RECEIPT_KEY = "gameops_resource_transaction_receipts"


@contextmanager
def capture_resource_transaction_ids(connection: Connection) -> Iterator[list[int]]:
    """Only the delegated Repository writes can provide IDs during this operation.

    A caller must keep the original Connection and root transaction and discard
    receipts on failure/rollback. Arbitrary SQL and other Connections cannot
    manufacture a receipt. Consumers still verify all rows at the batch time.
    """
    info = connection.info
    if _RECEIPT_KEY in info:
        raise RuntimeError("resource transaction receipt capture cannot be nested")
    ids: list[int] = []
    info[_RECEIPT_KEY] = ids
    try:
        yield ids
    finally:
        info.pop(_RECEIPT_KEY, None)


def record_resource_transaction_ids(connection: Connection, ids: Sequence[int]) -> None:
    info = connection.info
    receipts = info.get(_RECEIPT_KEY) if isinstance(info, dict) else None
    if receipts is not None:
        for transaction_id in ids:
            if isinstance(transaction_id, bool) or not isinstance(transaction_id, int) or transaction_id <= 0:
                raise RuntimeError("resource transaction receipt requires an actual positive INSERT ID")
            receipts.append(transaction_id)


def resource_transaction_capture_active(connection: Connection) -> bool:
    return isinstance(connection.info, dict) and _RECEIPT_KEY in connection.info
