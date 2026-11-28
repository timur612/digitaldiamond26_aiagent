import json
import sqlite3
import struct

from data import rag
from data.embeddings import feature_vector

from .. import postgres
from ..db import Database, NotFound, PostgresConnection, require_scope
from ..model import Retrieval

VECTOR = struct.Struct("<512f")
MIN_SCORE = 0.24


def embed(value: str) -> bytes:
    return VECTOR.pack(*feature_vector(value))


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


def retrieval(db: Database, teacher_id: int, request: Retrieval, *, include_rubric: bool = False):
    if db.dsn:
        with db.connect() as connection:
            require_scope(connection, teacher_id, request.scope)
            sources = rag.search(connection, request.scope.course_id, request.query, request.limit,
                                 group=request.scope.group_id, kind=request.kind)
            if include_rubric:
                for source in sources:
                    source["rubric"] = rubric_json(connection, source)
        return {"sources": sources}
    query = VECTOR.unpack(embed(request.query))

    def score(blob: bytes) -> float:
        return round(sum(a * b for a, b in zip(query, VECTOR.unpack(blob))), 6)

    with db.connect() as connection:
        require_scope(connection, teacher_id, request.scope)
        connection.create_function("similarity", 1, score, deterministic=True)
        rows = connection.execute(
            """WITH scoped AS MATERIALIZED (
                   SELECT id, kind, title, body, due_at, similarity(embedding) AS score, rubric
                   FROM documents
                   WHERE course_id = ? AND group_id = ? AND (? IS NULL OR kind = ?)
               )
               SELECT * FROM scoped WHERE score >= ? ORDER BY score DESC, id LIMIT ?""",
            (request.scope.course_id, request.scope.group_id, request.kind, request.kind, MIN_SCORE, request.limit),
        ).fetchall()
    sources = [dict(row) for row in rows]
    if not include_rubric:
        for source in sources:
            del source["rubric"]
    return {"sources": sources}


def source_by_id(db: Database, teacher_id: int, source_id: str):
    with db.connect() as connection:
        if db.dsn:
            source = rag.get_source(connection, teacher_id, source_id)
            if source is None:
                raise NotFound("Источник не найден")
            source["rubric"] = rubric_json(connection, source)
            return source
        row = connection.execute(
            """SELECT id, documents.course_id, documents.group_id, kind, title, body, rubric, due_at
               FROM documents JOIN teaching_access USING (course_id, group_id)
               WHERE teaching_access.teacher_id = ? AND id = ?""",
            (teacher_id, source_id),
        ).fetchone()
    if row is None:
        raise NotFound("Источник не найден")
    return dict(row)


def rubric_json(connection, source: dict):
    if source["kind"] != "assignment":
        return None
    _, rubric = postgres.assignment_rubric(connection, source["document_id"])
    return json.dumps(rubric, ensure_ascii=False) if rubric else None
