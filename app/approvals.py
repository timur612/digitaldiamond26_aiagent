import json
import sqlite3
import time
from typing import Literal
from uuid import uuid4

from .db import Conflict, Database, NotFound, require_scope
from .model import Scope
from .tools.draft import publish
from .tools.review import save_review

PREVIEW_SECONDS = 24 * 60 * 60


def _view(row: sqlite3.Row):
    status = row["status"]
    if status == "pending" and row["expires_at"] <= time.time():
        status = "expired"
    preview = json.loads(row["payload"])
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


def _owned_approval(connection: sqlite3.Connection, teacher_id: int, approval_id: str):
    row = connection.execute(
        "SELECT * FROM approvals WHERE id = ? AND teacher_id = ?", (approval_id, teacher_id)
    ).fetchone()
    if row is None:
        raise NotFound("Предпросмотр не найден")
    scope = Scope(course_id=row["course_id"], group_id=row["group_id"])
    require_scope(connection, teacher_id, scope)
    return row, scope


def _insert_preview(connection, teacher_id, scope, action, payload):
    return connection.execute(
        """INSERT INTO approvals (id, teacher_id, course_id, group_id, action, payload, status, expires_at)
           VALUES (?, ?, ?, ?, ?, ?, 'pending', ?) RETURNING *""",
        (uuid4().hex, teacher_id, scope.course_id, scope.group_id, action,
         json.dumps(payload, ensure_ascii=False), int(time.time()) + PREVIEW_SECONDS),
    ).fetchone()


def create_preview(db: Database, teacher_id: int, scope: Scope, action: Literal["review", "draft"], payload: dict):
    with db.connect(write=True) as connection:
        require_scope(connection, teacher_id, scope)
        return _view(_insert_preview(connection, teacher_id, scope, action, payload))


def get_preview(db: Database, teacher_id: int, approval_id: str):
    with db.connect() as connection:
        row, _ = _owned_approval(connection, teacher_id, approval_id)
        return _view(row)


def require_editable(result: dict):
    if result["action"] != "draft" or result["status"] != "pending":
        raise Conflict("Изменять можно только открытый черновик")


def revise(db: Database, teacher_id: int, approval_id: str, *, body: str | None, due_at: str | None):
    with db.connect(write=True) as connection:
        row, scope = _owned_approval(connection, teacher_id, approval_id)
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
        row, scope = _owned_approval(connection, teacher_id, approval_id)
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
            else:
                save_review(connection, approval_id, result["preview"])
        updated = connection.execute(
            "UPDATE approvals SET status = ? WHERE id = ? RETURNING *", (new_status, approval_id)
        ).fetchone()
        return _view(updated)
