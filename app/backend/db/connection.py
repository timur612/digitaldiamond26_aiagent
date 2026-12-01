import os
import re
import time

import psycopg
from psycopg.rows import dict_row

from app import DATA_DIR


class PostgresConnection(psycopg.Connection):
    def execute(self, query, params=None, **kwargs):
        # Shared application queries use SQLite's placeholders for the local fixture backend.
        if isinstance(query, str) and params is not None:
            if isinstance(params, dict):
                query = re.sub(r"(?<!:):([a-z_][a-z_0-9]*)", r"%(\1)s", query)
            else:
                query = query.replace("?", "%s")
        return super().execute(query, params, **kwargs)


def database_url() -> str | None:
    return os.getenv("LECTRA_DATABASE_URL") or os.getenv("DATABASE_URL")


def connect(dsn: str, *, connection_class=psycopg.Connection, connect_timeout=5, **kwargs):
    if connect_timeout is not None:
        kwargs["connect_timeout"] = connect_timeout
    return connection_class.connect(dsn, row_factory=dict_row, **kwargs)


def initialize(dsn: str, *, setup_checkpoints=None):

    with connect(dsn, autocommit=True) as connection:
        # A waiting transaction would block the saver's CREATE INDEX CONCURRENTLY.
        deadline = time.monotonic() + 30
        while not connection.execute(
            "SELECT pg_try_advisory_lock(1279607636, hashtext(current_schema())) AS acquired"
        ).fetchone()["acquired"]:
            if time.monotonic() >= deadline:
                raise psycopg.OperationalError("Timed out waiting for PostgreSQL schema initialization")
            time.sleep(0.1)
        with connection.transaction():
            connection.execute((DATA_DIR / "schema.sql").read_text(encoding="utf-8"))
        if setup_checkpoints is not None:
            setup_checkpoints(connection)
