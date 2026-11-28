import json
import time
from typing import Literal
from uuid import uuid4

from psycopg.types.json import Json

from . import postgres
from .db import Conflict, Database, NotFound, PostgresConnection, require_scope
from .model import Scope
from .tools.draft import publish
from .tools.review import save_review

PREVIEW_SECONDS = 24 * 60 * 60


def _view(row):
    status = row["status"]
    if status == "pending" and row["expires_at"] <= time.time():
        status = "expired"
    payload = row["payload"]
    preview = json.loads(payload) if isinstance(payload, str) else {
        key: value for key, value in payload.items() if not key.startswith("_")
    }
    result = {
        "approval_id": row["id"], "action": row["action"], "status": status,
        "scope": {"course_id": row["course_id"], "group_id": row["group_id"]},
        "preview": preview, "expires_at": row["expires_at"],
        "can_confirm": status == "pending" and (
            row["action"] != "draft" or preview["kind"] != "assignment" or bool(preview.get("due_at"))
        ),
    }
    if status == "confirmed":
        result["publication_id" if row["action"] == "draft" else "review_id"] = row["id"]
    return result


def _owned_approval(connection, teacher_id: int, approval_id: str, *, write: bool = False):
    lock = " FOR UPDATE" if write and isinstance(connection, PostgresConnection) else ""
    row = connection.execute(
        "SELECT * FROM approvals WHERE id = ? AND teacher_id = ?" + lock, (approval_id, teacher_id)
    ).fetchone()
    if row is None:
        raise NotFound("Предпросмотр не найден")
    scope = Scope(course_id=row["course_id"], group_id=row["group_id"])
    require_scope(connection, teacher_id, scope, lock=write)
    return row, scope


def _insert_preview(connection, teacher_id, scope, action, payload, *, submission=None):
    preview_id = uuid4().hex
    expires_at = int(time.time()) + PREVIEW_SECONDS
    if isinstance(connection, PostgresConnection):
        draft_version = None
        if action == "draft":
            draft_version = postgres.create_draft_version(connection, preview_id, teacher_id, scope, payload)
        else:
            payload = dict(payload)
            if payload.get("_rubric_version_id") is None:
                payload["_rubric_version_id"], _ = postgres.assignment_rubric(connection, payload["assignment_id"])
            payload["_submission_id"] = postgres.save_submission(
                connection, payload["assignment_id"], payload["submission_ref"], submission,
            )
        return connection.execute(
            """INSERT INTO approvals (id, teacher_id, course_id, group_id, draft_version_id,
                                      action, payload, status, expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s) RETURNING *""",
            (preview_id, teacher_id, scope.course_id, scope.group_id, draft_version, action, Json(payload), expires_at),
        ).fetchone()
    return connection.execute(
        """INSERT INTO approvals (id, teacher_id, course_id, group_id, action, payload, status, expires_at)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', ?) RETURNING *""",
        (preview_id, teacher_id, scope.course_id, scope.group_id, action,
         json.dumps(payload, ensure_ascii=False), expires_at),
    ).fetchone()


def create_preview(
    db: Database, teacher_id: int, scope: Scope, action: Literal["review", "draft"], payload: dict, *,
    submission: str | None = None,
):
    with db.connect(write=True) as connection:
        require_scope(connection, teacher_id, scope, lock=True)
        return _view(_insert_preview(connection, teacher_id, scope, action, payload, submission=submission))


def get_preview(db: Database, teacher_id: int, approval_id: str):
    with db.connect() as connection:
        row, _ = _owned_approval(connection, teacher_id, approval_id)
        return _view(row)


def require_editable(result: dict):
    if result["action"] != "draft" or result["status"] != "pending":
        raise Conflict("Изменять можно только открытый черновик")


def revise(db: Database, teacher_id: int, approval_id: str, *, body: str | None, due_at: str | None):
    with db.connect(write=True) as connection:
        row, scope = _owned_approval(connection, teacher_id, approval_id, write=True)
        current = _view(row)
        require_editable(current)
        payload = current["preview"]
        if due_at is not None:
            if payload["kind"] != "assignment":
                raise Conflict("Срок сдачи относится к заданию")
            payload.update(due_at=due_at, deadline_origin="teacher")
        if body is not None:
            payload["body"] = body
        payload["draft_version"] = payload.get("draft_version", 1) + 1
        payload.setdefault("draft_id", approval_id)
        connection.execute("UPDATE approvals SET status = 'cancelled' WHERE id = ?", (approval_id,))
        return _view(_insert_preview(connection, teacher_id, scope, "draft", payload))


def decide(db: Database, teacher_id: int, approval_id: str, *, approve: bool):
    new_status = "confirmed" if approve else "cancelled"
    with db.connect(write=True) as connection:
        row, scope = _owned_approval(connection, teacher_id, approval_id, write=True)
        result = _view(row)
        if result["status"] == new_status:
            return result
        if result["status"] != "pending":
            raise Conflict("Предпросмотр уже закрыт или истёк")
        if approve:
            if not result["can_confirm"]:
                raise Conflict("Сначала укажите срок сдачи")
            if row["action"] == "draft":
                publish(connection, approval_id, scope, result["preview"])
            elif db.dsn:
                postgres.save_review(connection, approval_id, teacher_id, row["payload"])
            else:
                save_review(connection, approval_id, result["preview"])
        updated = connection.execute(
            "UPDATE approvals SET status = ? WHERE id = ? RETURNING *", (new_status, approval_id)
        ).fetchone()
        return _view(updated)
