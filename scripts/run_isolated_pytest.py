"""Run pytest in a newly created, seeded PostgreSQL DB and drop only that DB.

Usage: gameops/bin/python scripts/run_isolated_pytest.py -- -s -vv tests/...
Requires the project's audited local PostgreSQL 16 endpoint and CREATEDB rights.
Never initializes, migrates, clears, or drops an existing database.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import psycopg
from isolated_test_database import TemporaryDatabase


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args().pytest_args
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        parser.error("Pass pytest arguments after -- (for example: -- -q tests/repositories/test_refund_repository.py)")

    with TemporaryDatabase() as temporary:
        child_env = dict(os.environ, POSTGRES_DB=temporary.database)
        try:
            result = subprocess.run([sys.executable, "-m", "pytest"] + args, cwd=str(PROJECT), env=child_env)
            return result.returncode
        except KeyboardInterrupt:
            return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except psycopg.Error as error:
        # Driver messages may contain credentials or connection strings.
        print("Isolated pytest DB operation failed (" + type(error).__name__ + ").", file=sys.stderr)
        sys.exit(1)
