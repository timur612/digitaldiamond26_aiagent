import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from data.postgres import database_url, initialize

from .model import Scope

SCHEMA = """
CREATE TABLE IF NOT EXISTS teachers (
    id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS courses (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS study_groups (
    id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teaching_access (
    teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    course_id TEXT NOT NULL REFERENCES courses(id),
    group_id TEXT NOT NULL REFERENCES study_groups(id),
    PRIMARY KEY (teacher_id, course_id, group_id)
);
CREATE TABLE IF NOT EXISTS lessons (
    id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES courses(id),
    group_id TEXT NOT NULL REFERENCES study_groups(id),
    day TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
    title TEXT NOT NULL, kind TEXT NOT NULL, room TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lesson_cancellations (
    lesson_id TEXT PRIMARY KEY REFERENCES lessons(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    course_id TEXT NOT NULL REFERENCES courses(id),
    group_id TEXT NOT NULL REFERENCES study_groups(id),
    kind TEXT NOT NULL CHECK (kind IN ('lecture', 'assignment')),
    title TEXT NOT NULL, body TEXT NOT NULL, rubric TEXT, due_at TEXT,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS lessons_scope ON lessons(course_id, group_id, day);
CREATE INDEX IF NOT EXISTS documents_scope ON documents(course_id, group_id, kind);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    course_id TEXT NOT NULL REFERENCES courses(id),
    group_id TEXT NOT NULL REFERENCES study_groups(id),
    action TEXT NOT NULL CHECK (action IN ('draft', 'review')),
    payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'cancelled')),
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, format TEXT NOT NULL,
    storage_path TEXT NOT NULL, size_bytes INTEGER NOT NULL, UNIQUE (sha256, format)
);
CREATE TABLE IF NOT EXISTS material_uploads (
    document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    file_id INTEGER NOT NULL REFERENCES files(id),
    manifest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS draft_lessons (
    draft_id TEXT PRIMARY KEY REFERENCES approvals(id) ON DELETE CASCADE,
    lesson_id TEXT NOT NULL REFERENCES lessons(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS draft_lessons_lesson_idx ON draft_lessons(lesson_id);
CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY, draft_version_id TEXT NOT NULL REFERENCES approvals(id),
    file_id INTEGER NOT NULL REFERENCES files(id), kind TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS artifacts_pptx_version_idx ON artifacts(draft_version_id) WHERE kind = 'pptx';
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    payload TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, available_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_pptx_approval_idx ON jobs ((payload ->> 'approval_id')) WHERE kind = 'pptx';
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY REFERENCES approvals(id),
    assignment_id TEXT NOT NULL REFERENCES documents(id),
    submission_ref TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS announcements (
    id TEXT PRIMARY KEY REFERENCES approvals(id),
    course_id TEXT NOT NULL REFERENCES courses(id),
    group_id TEXT NOT NULL REFERENCES study_groups(id),
    title TEXT NOT NULL, body TEXT NOT NULL, event_date TEXT
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id),
    initial_draft_id TEXT REFERENCES approvals(id), lease_token TEXT, lease_until INTEGER
);
"""


class Forbidden(Exception):
    pass


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class PostgresConnection(psycopg.Connection):
    def execute(self, query, params=None, **kwargs):
        # Shared application queries use SQLite's placeholders for the local fixture backend.
        if isinstance(query, str) and params is not None:
            if isinstance(params, dict):
                query = re.sub(r"(?<!:):([a-z_][a-z_0-9]*)", r"%(\1)s", query)
            else:
                query = query.replace("?", "%s")
        return super().execute(query, params, **kwargs)


class Database:
    def __init__(self, path: str | Path | None = None):
        sqlite_path = path or os.getenv("LECTRA_DB_PATH")
        self.dsn = database_url() if sqlite_path is None else None
        self.path = Path(sqlite_path or "lectra.sqlite3") if self.dsn is None else None

    @contextmanager
    def connect(self, *, write: bool = False):
        if self.dsn:
            with PostgresConnection.connect(
                self.dsn, cursor_factory=psycopg.ClientCursor, row_factory=dict_row, connect_timeout=5,
            ) as connection:
                if not write:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                yield connection
            return
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self):
        if self.dsn:
            initialize(self.dsn)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)


def require_scope(connection, teacher_id: int, scope: Scope, *, lock: bool = False):
    query = "SELECT 1 FROM teaching_access WHERE teacher_id = ? AND course_id = ? AND group_id = ?"
    if lock and isinstance(connection, PostgresConnection):
        query = "SELECT 1 FROM course_access WHERE user_id = %s AND course_id = %s AND group_id = %s FOR KEY SHARE"
    allowed = connection.execute(query, (teacher_id, scope.course_id, scope.group_id)).fetchone()
    if allowed is None:
        raise Forbidden("Нет доступа к этой паре предмета и группы")


def teaching_pairs(db: Database, teacher_id: int, *, include_other_pairs: bool = False):
    pairs = """SELECT course_id, group_id FROM teaching_access
               UNION SELECT course_id, group_id FROM lessons
               UNION SELECT course_id, group_id FROM documents WHERE group_id IS NOT NULL""" if include_other_pairs else (
        "SELECT course_id, group_id FROM teaching_access WHERE teacher_id = :teacher"
    )
    with db.connect() as connection:
        rows = connection.execute(
            f"""WITH pairs AS ({pairs})
                SELECT courses.id AS course_id, courses.name AS course,
                       study_groups.id AS group_id, study_groups.name AS study_group,
                       teaching_access.teacher_id IS NOT NULL AS allowed
                FROM pairs JOIN courses ON courses.id = pairs.course_id
                JOIN study_groups ON study_groups.id = pairs.group_id
                LEFT JOIN teaching_access ON teaching_access.course_id = pairs.course_id
                    AND teaching_access.group_id = pairs.group_id AND teaching_access.teacher_id = :teacher
                ORDER BY course_id, group_id""",
            {"teacher": teacher_id},
        ).fetchall()
    return [dict(row) for row in rows]
