"""Select and verify PostgreSQL before child conftests and test module imports."""
import atexit
from contextlib import ExitStack
import sys

import pytest

from pytest_db_safety import UnsafeTestDatabase, bootstrap_database

_database_cleanup = ExitStack()


def _close_test_database():
    try:
        _database_cleanup.close()
    except BaseException as error:
        # Do not print driver DSNs/credentials, including during exit handling.
        print("Pytest database cleanup failed (" + type(error).__name__ + ").", file=sys.stderr)
        raise
    else:
        atexit.unregister(_close_test_database)


# Covers initial conftest loading failures before pytest_configure is reached.
atexit.register(_close_test_database)

try:
    _test_database = bootstrap_database(_database_cleanup)
except BaseException as error:
    _close_test_database()
    if isinstance(error, (UnsafeTestDatabase, RuntimeError, ValueError)):
        raise pytest.UsageError(str(error)) from None
    # psycopg exceptions can contain DSNs. Preserve interrupts and SystemExit.
    if isinstance(error, Exception):
        raise pytest.UsageError("PostgreSQL test bootstrap failed (" + type(error).__name__ + ").") from None
    raise


def pytest_configure(config):
    # Runs even after collection/test/hook failures and KeyboardInterrupt.
    # Dispose the engine before the shared lifecycle drops its newly created DB.
    config.add_cleanup(_close_test_database)


def pytest_report_header(config):
    return "Verified isolated PostgreSQL DB: " + _test_database
