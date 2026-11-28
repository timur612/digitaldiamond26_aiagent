import os
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

BASE = Path(__file__).resolve().parent


def database_url() -> str | None:
    return os.getenv("LECTRA_DATABASE_URL") or os.getenv("DATABASE_URL")


def connect(dsn: str, **kwargs):
    return psycopg.connect(dsn, row_factory=dict_row, connect_timeout=5, **kwargs)


def initialize(dsn: str):
    from langgraph.checkpoint.postgres import PostgresSaver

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
            connection.execute((BASE / "schema.sql").read_text(encoding="utf-8"))
        PostgresSaver(connection).setup()
