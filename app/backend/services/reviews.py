import json
import sqlite3

from pydantic import TypeAdapter, ValidationError

from ..db import repositories as postgres
from ..db.database import SQLITE_ACTIVE_DOCUMENT, Conflict, Database, NotFound, require_scope
from ..schemas import Review, Rubric, Scope
from .schedule import require_lesson_scope

RubricJSON = TypeAdapter(Rubric)
ASSIGNMENT_LESSON_JOIN = """
    LEFT JOIN approvals p ON p.id = d.id AND p.action = 'draft'
    LEFT JOIN draft_lessons link ON link.draft_id = coalesce(p.payload ->> 'draft_id', p.id)
"""


def lesson_assignments(db: Database, teacher_id: int, lesson_id: str, scope: Scope):
    with db.connect() as connection:
        require_scope(connection, teacher_id, scope)
        require_lesson_scope(connection, lesson_id, scope)
        due = "a.due_at" if db.dsn else "d.due_at"
        assignments = "JOIN assignments a ON a.id = d.id" if db.dsn else ""
        active = "d.archived_at IS NULL" if db.dsn else SQLITE_ACTIVE_DOCUMENT
        rows = connection.execute(
            f"""SELECT d.id, d.title, {due} AS due_at, link.lesson_id
                FROM documents d {assignments} {ASSIGNMENT_LESSON_JOIN}
                WHERE d.kind = 'assignment' AND d.course_id = :course_id AND d.group_id = :group_id
                  AND {active} AND (link.lesson_id IS NULL OR link.lesson_id = :lesson_id)
                ORDER BY link.lesson_id IS NULL, d.title, d.id""",
            {"course_id": scope.course_id, "group_id": scope.group_id, "lesson_id": lesson_id},
        ).fetchall()
    return [dict(row) for row in rows]


def review_assignment(db: Database, teacher_id: int, request: Review):
    rubric_version = None
    with db.connect() as connection:
        require_scope(connection, teacher_id, request.scope)
        params = (request.assignment_id, request.scope.course_id, request.scope.group_id)
        if request.lesson_id:
            require_lesson_scope(connection, request.lesson_id, request.scope)
            linked = connection.execute(
                f"""SELECT link.lesson_id FROM documents d {ASSIGNMENT_LESSON_JOIN}
                    WHERE d.id = ? AND d.course_id = ? AND d.group_id = ? AND d.kind = 'assignment'""",
                params,
            ).fetchone()
            if linked and linked["lesson_id"] not in (None, request.lesson_id):
                raise NotFound("Задание не найдено для этой пары")
        if db.dsn:
            assignment = connection.execute(
                """SELECT d.title, v.body FROM documents d
                   JOIN current_document_versions v ON v.document_id = d.id
                   JOIN assignments a ON a.id = d.id
                   WHERE d.id = %s AND d.course_id = %s AND d.group_id = %s AND d.archived_at IS NULL""",
                params,
            ).fetchone()
            rubric_version, rubric = postgres.assignment_rubric(connection, request.assignment_id) if assignment else (None, None)
        else:
            assignment = connection.execute(
                f"""SELECT title, body, rubric FROM documents d
                    WHERE id = ? AND course_id = ? AND group_id = ? AND kind = 'assignment'
                      AND {SQLITE_ACTIVE_DOCUMENT}""",
                params,
            ).fetchone()
    if assignment is None:
        raise NotFound("Задание не найдено")
    try:
        if db.dsn:
            rubric = RubricJSON.validate_python(rubric) if rubric else None
        else:
            rubric = RubricJSON.validate_json(assignment["rubric"]) if assignment["rubric"] else None
    except ValidationError as exc:
        raise Conflict("Некорректная шкала оценивания задания") from exc
    if not rubric:
        raise Conflict("Добавьте критерии оценивания к заданию")
    return assignment, rubric_version, rubric


def save_review(connection: sqlite3.Connection, approval_id: str, payload: dict):
    connection.execute(
        "INSERT INTO reviews (id, assignment_id, submission_ref, payload) VALUES (?, ?, ?, ?)",
        (approval_id, payload["assignment_id"], payload["submission_ref"], json.dumps(payload, ensure_ascii=False)),
    )
