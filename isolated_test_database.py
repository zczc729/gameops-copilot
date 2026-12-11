"""Shared PostgreSQL lifecycle for pytest bootstrap and the standalone runner."""
from contextlib import contextmanager
import os
from pathlib import Path
import signal
from threading import current_thread, main_thread
from uuid import uuid4

from dotenv import dotenv_values
import psycopg
from psycopg import sql
from sqlalchemy.engine import URL

from pytest_db_safety import UnsafeTestDatabase, validate_endpoint, verify_database

PROJECT = Path(__file__).resolve().parent


@contextmanager
def defer_sigint():
    """Finish CREATE bookkeeping or cleanup before delivering Ctrl+C.

    Do not ignore the interrupt: restore and invoke the original handler after
    the protected operation. Only the main thread may install signal handlers.
    """
    if current_thread() is not main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGINT)
    pending = []

    def remember(signum, frame):
        pending[:] = [(signum, frame)]

    signal.signal(signal.SIGINT, remember)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        if pending and callable(previous):
            previous(*pending[0])
        elif pending and previous == signal.SIG_DFL:
            signal.raise_signal(signal.SIGINT)


class TemporaryDatabase:
    """Own one new DB; existing DBs are never initialized, reused, or deleted."""

    def __init__(self):
        values = dict(dotenv_values(PROJECT / ".env"))
        values.update(os.environ)
        self.database = "gameops_test_pytest_" + uuid4().hex[:16]
        self.url = URL.create(
            "postgresql+psycopg", host=values.get("POSTGRES_HOST") or "localhost",
            port=int(values.get("POSTGRES_PORT") or "5432"),
            username=values.get("POSTGRES_USER"), password=values.get("POSTGRES_PASSWORD"),
            database=self.database,
        )
        validate_endpoint(self.url, os.environ)
        self.connect_args = dict(
            host=self.url.host, port=self.url.port, user=self.url.username, password=self.url.password,
            connect_timeout=5, options="-c statement_timeout=30000",
        )
        self.created = False
        self.oid = None
        self.admin_identity = None

    def _audit_admin(self, connection):
        identity = connection.execute(
            "SELECT current_database(), current_user, inet_server_addr()::text, inet_server_port(), "
            "current_setting('server_version_num')::int, pg_is_in_recovery()"
        ).fetchone()
        if (identity is None or identity[0] != "postgres" or identity[1] != self.url.username
                or identity[3] != self.url.port or not 160000 <= identity[4] < 170000 or identity[5]):
            raise UnsafeTestDatabase("Maintenance connection is not the audited PostgreSQL 16 endpoint.")
        return identity

    def __enter__(self):
        try:
            # Maintenance DB receives only catalog reads and CREATE DATABASE.
            with psycopg.connect(dbname="postgres", autocommit=True, **self.connect_args) as admin:
                self.admin_identity = self._audit_admin(admin)
                with defer_sigint():
                    # No IF NOT EXISTS: a collision must never touch an existing DB.
                    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(self.database)))
                    self.created = True
                    self.oid = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (self.database,)).fetchone()[0]
                    print("Created isolated PostgreSQL DB: " + self.database, flush=True)
            with psycopg.connect(dbname=self.database, autocommit=True, **self.connect_args) as connection:
                for filename in ("schema.sql", "seed_master_data.sql", "seed_scenarios.sql"):
                    connection.execute((PROJECT / "db" / filename).read_text(encoding="utf-8"), prepare=False)
                    print("Applied db/" + filename, flush=True)
            verify_database(self.url)
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        if not self.created:
            return
        try:
            with defer_sigint():
                with psycopg.connect(dbname="postgres", autocommit=True, **self.connect_args) as admin:
                    if self._audit_admin(admin) != self.admin_identity:
                        raise UnsafeTestDatabase("Maintenance connection identity changed; refusing cleanup: " + self.database)
                    actual = admin.execute("SELECT oid FROM pg_database WHERE datname=%s", (self.database,)).fetchone()
                    if self.oid is None or actual != (self.oid,):
                        raise UnsafeTestDatabase("Created DB identity changed; refusing cleanup: " + self.database)
                    # No FORCE: do not terminate other processes' database sessions.
                    admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(self.database)))
                    self.created = False
                    print("Dropped isolated PostgreSQL DB: " + self.database, flush=True)
        except psycopg.Error as error:
            raise UnsafeTestDatabase(
                "Could not clean up " + self.database + " (" + type(error).__name__
                + "). No forced deletion or other database cleanup was attempted."
            ) from None
