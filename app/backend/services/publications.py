import json
import sqlite3

from app.rag.indexing.embeddings import embed

from ..db import repositories as postgres
from ..db.connection import PostgresConnection
from ..schemas import Scope


def index_document(
    connection: sqlite3.Connection | PostgresConnection, *, document_id: str, course_id: str, group_id: str,
    kind: str, title: str, body: str, rubric: str | None = None, due_at: str | None = None,
):
    if isinstance(connection, PostgresConnection):
        return postgres.index_document(connection, document_id, course_id, group_id, kind, title, body, rubric, due_at)
    connection.execute(
        """INSERT INTO documents (id, course_id, group_id, kind, title, body, rubric, due_at, embedding)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (document_id, course_id, group_id, kind, title, body, rubric, due_at, embed(f"{title}\n{title}\n{body}")),
    )


def publish(connection: sqlite3.Connection | PostgresConnection, approval_id: str, scope: Scope, payload: dict):
    is_announcement = payload["kind"] == "announcement"
    document_version = None
    if not is_announcement:
        document_version = index_document(
            connection, document_id=approval_id, course_id=scope.course_id, group_id=scope.group_id,
            kind="lecture" if payload["kind"] == "presentation" else payload["kind"],
            title=payload["title"], body=payload["body"], due_at=payload["due_at"],
            rubric=json.dumps(payload["rubric"], ensure_ascii=False) if payload["rubric"] else None,
        )
    if isinstance(connection, PostgresConnection):
        connection.execute(
            "INSERT INTO publications (id, approval_id, document_version_id) VALUES (%s, %s, %s)",
            (approval_id, approval_id, document_version),
        )
        if document_version is not None:
            postgres.sync_draft_lesson(connection, payload.get("draft_id", approval_id))
    if is_announcement:
        connection.execute(
            """INSERT INTO announcements (id, course_id, group_id, title, body, event_date)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (approval_id, scope.course_id, scope.group_id, payload["title"], payload["body"], payload.get("event_date")),
        )
