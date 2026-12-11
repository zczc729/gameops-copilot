"""Real subprocess probes for cleanup before and after pytest configuration."""
import os
from pathlib import Path
import re
import subprocess
import sys

import psycopg
import pytest

from isolated_test_database import TemporaryDatabase
from src.config import settings

PROJECT = Path(__file__).resolve().parents[1]


def database_exists(database):
    url = settings.database_url
    with psycopg.connect(
        host=url.host, port=url.port, user=url.username, password=url.password,
        dbname="postgres", connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=5000",
    ) as connection:
        return connection.execute("SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname=%s)", (database,)).fetchone()[0]


def run_probe(tmp_path, source, database=None, plugin=None):
    path = tmp_path / "test_probe.py"
    path.write_text(source, encoding="utf-8")
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    env.pop("POSTGRES_DB", None)
    if database:
        env["POSTGRES_DB"] = database
    command = [sys.executable, "-m", "pytest", "--confcutdir=" + str(PROJECT),
               "-c", "/dev/null", "--rootdir=" + str(PROJECT), "-p", "conftest", "-s", "-q"]
    if plugin:
        (tmp_path / "probe_plugin.py").write_text(plugin, encoding="utf-8")
        env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), str(PROJECT), env.get("PYTHONPATH", "")])
        command += ["-p", "probe_plugin"]
    return subprocess.run(command + [str(path)], cwd=str(PROJECT), env=env,
                          capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("source,code", [
    ("def test_ok():\n    from src.database import engine\n    import os\n    with engine.connect() as c:\n        assert c.exec_driver_sql('SELECT current_database()').scalar_one() == os.environ['POSTGRES_DB']\n", 0),
    ("def test_failure():\n    assert False, 'intentional cleanup probe'\n", 1),
    ("raise RuntimeError('intentional collection error')\n", 2),
    ("from src.database import engine\nleaked = engine.connect()\nraise RuntimeError('collection error with checked-out connection')\n", 2),
    ("def test_interrupt():\n    import os, signal\n    os.kill(os.getpid(), signal.SIGINT)\n", 2),
])
def test_automatic_database_is_removed_after_pytest_exit(tmp_path, source, code):
    result = run_probe(tmp_path, source)
    output = result.stdout + result.stderr
    assert result.returncode == code, output
    created = re.findall(r"Created isolated PostgreSQL DB: (gameops_test_pytest_[a-f0-9]+)", output)
    dropped = re.findall(r"Dropped isolated PostgreSQL DB: (gameops_test_pytest_[a-f0-9]+)", output)
    assert len(created) == 1 and dropped == created, output
    assert not database_exists(created[0])


def test_two_automatic_invocations_get_different_databases(tmp_path):
    databases = []
    for _ in range(2):
        result = run_probe(tmp_path, "def test_ok(): pass\n")
        assert result.returncode == 0, result.stdout + result.stderr
        database = re.search(r"Created isolated PostgreSQL DB: (\w+)", result.stdout).group(1)
        databases.append(database)
        assert not database_exists(database)
    assert databases[0] != databases[1]


def test_explicit_isolated_database_is_preserved(tmp_path):
    with TemporaryDatabase() as temporary:
        result = run_probe(tmp_path, "def test_ok(): pass\n", database=temporary.database)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Created isolated PostgreSQL DB:" not in result.stdout
        assert "Dropped isolated PostgreSQL DB:" not in result.stdout
        assert database_exists(temporary.database)
    assert not database_exists(temporary.database)


def test_initial_configuration_exception_uses_exit_cleanup(tmp_path):
    result = run_probe(tmp_path, "def test_never_runs(): assert False\n",
                       plugin="def pytest_configure(config):\n    from src.database import engine\n    config.leaked_connection = engine.connect()\n    raise RuntimeError('intentional configuration probe')\n")
    output = result.stdout + result.stderr
    assert result.returncode == 3, output
    created = re.findall(r"Created isolated PostgreSQL DB: (\w+)", output)
    assert len(created) == 1, output
    assert "Dropped isolated PostgreSQL DB: " + created[0] in output
    assert not database_exists(created[0])
