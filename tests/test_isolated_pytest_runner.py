"""Exercise the shared lifecycle's failure boundaries without changing any DB."""
import signal
from types import SimpleNamespace
from unittest.mock import MagicMock

import psycopg
import pytest

import isolated_test_database as lifecycle
from pytest_db_safety import UnsafeTestDatabase
from scripts import run_isolated_pytest as runner

DATABASE = "gameops_test_pytest_" + "a" * 16


def fake_database(monkeypatch, scenario):
    monkeypatch.setattr(lifecycle, "dotenv_values", lambda path: {})
    for key, value in {"POSTGRES_HOST": "localhost", "POSTGRES_PORT": "5432",
                       "POSTGRES_USER": "gameops_admin", "POSTGRES_PASSWORD": "test"}.items():
        monkeypatch.setenv(key, value)
    for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(lifecycle, "uuid4", lambda: SimpleNamespace(hex="a" * 32))
    admin, seed = MagicMock(), MagicMock()
    calls = []
    oid_reads = 0

    def execute(statement, params=None):
        nonlocal oid_reads
        statement = statement if isinstance(statement, str) else statement.as_string()
        calls.append(statement)
        if statement.startswith("SELECT current_database"):
            return SimpleNamespace(fetchone=lambda: ("postgres", "gameops_admin", "127.0.0.1", 5432, 160014, False))
        if statement.startswith("CREATE DATABASE"):
            if scenario == "collision":
                raise psycopg.errors.DuplicateDatabase()
            if scenario == "create_interrupt":
                signal.raise_signal(signal.SIGINT)
        if statement.startswith("DROP DATABASE") and scenario == "cleanup_interrupt":
            signal.raise_signal(signal.SIGINT)
        if statement.startswith("SELECT oid"):
            oid_reads += 1
            if scenario == "missing_oid":
                raise psycopg.OperationalError("secret DSN")
            return SimpleNamespace(fetchone=lambda: (999 if scenario == "replaced" and oid_reads == 2 else 123,))

    admin.execute.side_effect = execute
    if scenario == "seed_failure":
        seed.execute.side_effect = psycopg.errors.SyntaxError()
    elif scenario == "seed_interrupt":
        seed.execute.side_effect = KeyboardInterrupt()

    def connect(**kwargs):
        context = MagicMock()
        context.__enter__.return_value = admin if kwargs["dbname"] == "postgres" else seed
        return context

    monkeypatch.setattr(lifecycle.psycopg, "connect", connect)
    verify = MagicMock()
    if scenario == "verification_failure":
        verify.side_effect = UnsafeTestDatabase("preflight probe")
    monkeypatch.setattr(lifecycle, "verify_database", verify)
    return calls, verify


@pytest.mark.parametrize("scenario", [
    "success", "pytest_failure", "seed_failure", "collision", "replaced",
    "seed_interrupt", "create_interrupt", "cleanup_interrupt", "verification_failure",
])
def test_runner_only_drops_its_own_created_database(monkeypatch, scenario):
    calls, verify = fake_database(monkeypatch, scenario)
    monkeypatch.setattr(runner.sys, "argv", ["run_isolated_pytest.py", "--", "-q", "tests/test_schema.py"])
    run = MagicMock(return_value=SimpleNamespace(returncode=1 if scenario == "pytest_failure" else 0))
    monkeypatch.setattr(runner.subprocess, "run", run)
    previous_handler = signal.getsignal(signal.SIGINT)
    error = {
        "collision": psycopg.errors.DuplicateDatabase, "seed_failure": psycopg.errors.SyntaxError,
        "replaced": UnsafeTestDatabase, "seed_interrupt": KeyboardInterrupt,
        "create_interrupt": KeyboardInterrupt, "cleanup_interrupt": KeyboardInterrupt,
        "verification_failure": UnsafeTestDatabase,
    }.get(scenario)
    if error:
        with pytest.raises(error):
            runner.main()
    else:
        assert runner.main() == (1 if scenario == "pytest_failure" else 0)

    assert signal.getsignal(signal.SIGINT) == previous_handler
    drops = [statement for statement in calls if statement.startswith("DROP DATABASE")]
    assert drops == ([] if scenario in ("collision", "replaced") else ['DROP DATABASE "' + DATABASE + '"'])
    assert not any("FORCE" in statement or "ALTER" in statement for statement in calls)
    if scenario in ("collision", "seed_failure", "seed_interrupt", "create_interrupt", "verification_failure"):
        run.assert_not_called()
    else:
        verify.assert_called_once()
        assert run.call_args.kwargs["env"]["POSTGRES_DB"] == DATABASE


def test_shared_cleanup_is_idempotent(monkeypatch):
    calls, _ = fake_database(monkeypatch, "success")
    with lifecycle.TemporaryDatabase() as temporary:
        assert temporary.created
    temporary.close()
    assert not temporary.created
    assert sum(statement.startswith("DROP DATABASE") for statement in calls) == 1


def test_missing_creation_oid_never_guesses_ownership(monkeypatch):
    calls, _ = fake_database(monkeypatch, "missing_oid")
    with pytest.raises((UnsafeTestDatabase, psycopg.Error)):
        with lifecycle.TemporaryDatabase():
            pytest.fail("Unverified ownership must not be used")
    assert not any(statement.startswith("DROP DATABASE") for statement in calls)


def test_runner_interrupt_still_closes_database(monkeypatch):
    calls, _ = fake_database(monkeypatch, "success")
    monkeypatch.setattr(runner.sys, "argv", ["run_isolated_pytest.py", "--", "-q", "tests/test_schema.py"])
    monkeypatch.setattr(runner.subprocess, "run", MagicMock(side_effect=KeyboardInterrupt()))
    assert runner.main() == 2
    assert sum(statement.startswith("DROP DATABASE") for statement in calls) == 1
