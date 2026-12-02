import json
import time
from typing import Literal
from uuid import uuid4

from psycopg.types.json import Json

from ..db import repositories as postgres
from ..db.connection import PostgresConnection
from ..db.database import Conflict, Database, NotFound, require_scope
from .lesson_content import draft_markdown
from ..schemas import Scope
from .presentations.plan import SLIDE_PLAN_KEY
from .publications import publish
from .reviews import save_review
from .schedule import require_lesson_scope

PREVIEW_SECONDS = 24 * 60 * 60


def _view(row, lesson_id: str | None = None, *, include_slide_plan: bool = False):
    status = row["status"]
    if status == "pending" and row["expires_at"] <= time.time():
        status = "expired"
    payload = row["payload"]
    preview = json.loads(payload) if isinstance(payload, str) else {
        key: value for key, value in payload.items()
        if not key.startswith("_") or (include_slide_plan and key == SLIDE_PLAN_KEY)
    }
    if not include_slide_plan:
        preview.pop(SLIDE_PLAN_KEY, None)
    if row["action"] == "draft":
        preview.setdefault("draft_id", row["id"])
        preview.setdefault("draft_version", 1)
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
    if lesson := lesson_id or preview.get("lesson_id"):
        result["lesson_id"] = lesson
    return result


def _view_with_lesson(connection, row, *, include_slide_plan: bool = False):
    result = _view(row, include_slide_plan=include_slide_plan)
    if result["action"] == "draft":
        link = connection.execute("SELECT lesson_id FROM draft_lessons WHERE draft_id = ?",
                                  (result["preview"]["draft_id"],)).fetchone()
        if link:
            result["lesson_id"] = link["lesson_id"]
    return result


def owned_approval(connection, teacher_id: int, approval_id: str, *, write: bool = False, include_removed: bool = False):
    lock = " FOR UPDATE" if write and isinstance(connection, PostgresConnection) else ""
    visible = "" if include_removed else " AND payload ->> '_removed' IS NULL"
    row = connection.execute(
        "SELECT * FROM approvals WHERE id = ? AND teacher_id = ?" + visible + lock, (approval_id, teacher_id)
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
    submission: str | None = None, lesson_id: str | None = None,
):
    with db.connect(write=True) as connection:
        require_scope(connection, teacher_id, scope, lock=True)
        if lesson_id:
            require_lesson_scope(connection, lesson_id, scope)
            if action == "review":
                payload = {**payload, "lesson_id": lesson_id}
        row = _insert_preview(connection, teacher_id, scope, action, payload, submission=submission)
        if lesson_id and action == "draft":
            connection.execute("INSERT INTO draft_lessons (draft_id, lesson_id) VALUES (?, ?)", (row["id"], lesson_id))
        return _view(row, lesson_id)


def get_preview(db: Database, teacher_id: int, approval_id: str, *, include_slide_plan: bool = False):
    with db.connect() as connection:
        row, _ = owned_approval(connection, teacher_id, approval_id)
        return _view_with_lesson(connection, row, include_slide_plan=include_slide_plan)


def list_drafts(
    db: Database, teacher_id: int, *, draft_id: str | None = None, lesson_id: str | None = None,
    scope: Scope | None = None,
):
    with db.connect() as connection:
        if draft_id:
            row, _ = owned_approval(connection, teacher_id, draft_id)
            if row["action"] != "draft" or _view(row)["preview"]["draft_id"] != draft_id:
                raise NotFound("Черновик не найден")
        rows = connection.execute(
            """WITH versions AS (
                   SELECT a.*, coalesce(a.payload ->> 'draft_id', a.id) AS root_id,
                          CAST(coalesce(a.payload ->> 'draft_version', '1') AS integer) AS version
                   FROM approvals a JOIN teaching_access t USING (teacher_id, course_id, group_id)
                   WHERE a.teacher_id = :teacher_id AND a.action = 'draft'
                     AND a.payload ->> '_removed' IS NULL
                     AND (:course_id IS NULL OR a.course_id = :course_id AND a.group_id = :group_id)
               ), latest AS (
                   SELECT versions.*, max(version) OVER (PARTITION BY root_id) AS last_version FROM versions
               )
               SELECT latest.*, link.lesson_id FROM latest LEFT JOIN draft_lessons link ON link.draft_id = root_id
               WHERE ((:draft_id IS NULL AND version = last_version) OR root_id = :draft_id)
                 AND (:lesson_id IS NULL OR link.lesson_id IS NULL OR link.lesson_id = :lesson_id)
               ORDER BY expires_at DESC, version DESC, latest.id DESC LIMIT 100""",
            {"teacher_id": teacher_id, "draft_id": draft_id, "lesson_id": lesson_id,
             "course_id": scope.course_id if scope else None, "group_id": scope.group_id if scope else None},
        ).fetchall()
    return {"drafts": [_view(row, row["lesson_id"]) for row in rows]}


def attach_draft(db: Database, teacher_id: int, approval_id: str, lesson_id: str):
    with db.connect(write=True) as connection:
        row, scope = owned_approval(connection, teacher_id, approval_id, write=True)
        result = _view(row)
        if result["action"] != "draft" or result["preview"]["kind"] == "announcement":
            raise NotFound("Черновик не найден")
        require_lesson_scope(connection, lesson_id, scope)
        root_id = result["preview"]["draft_id"]
        connection.execute("INSERT INTO draft_lessons (draft_id, lesson_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                           (root_id, lesson_id))
        link = connection.execute("SELECT lesson_id FROM draft_lessons WHERE draft_id = ?", (root_id,)).fetchone()
        if link["lesson_id"] != lesson_id:
            raise Conflict("Черновик уже привязан к другой паре")
        if db.dsn:
            postgres.sync_draft_lesson(connection, root_id)
        return {**result, "lesson_id": lesson_id}


def remove_lesson_material(db: Database, teacher_id: int, approval_id: str, lesson_id: str):
    with db.connect(write=True) as connection:
        row, scope = owned_approval(connection, teacher_id, approval_id, write=True, include_removed=True)
        if row["action"] != "draft":
            raise NotFound("Материал пары не найден")
        require_lesson_scope(connection, lesson_id, scope)
        result = _view_with_lesson(connection, row)
        if result.get("lesson_id") != lesson_id:
            raise NotFound("Материал пары не найден")

        params = (teacher_id, result["preview"]["draft_id"])
        versions = """SELECT a.id FROM approvals a WHERE a.teacher_id = ? AND a.action = 'draft'
                      AND coalesce(a.payload ->> 'draft_id', a.id) = ?"""
        latest = connection.execute(
            versions + " ORDER BY CAST(coalesce(a.payload ->> 'draft_version', '1') AS integer) DESC LIMIT 1",
            params,
        ).fetchone()
        if latest["id"] != approval_id:
            raise Conflict("У материала появилась другая версия. Обновите список.")

        if db.dsn:
            connection.execute(
                f"""UPDATE documents SET archived_at = now()
                    WHERE archived_at IS NULL AND id IN (
                        SELECT v.document_id FROM publications p JOIN document_versions v ON v.id = p.document_version_id
                        WHERE p.approval_id IN ({versions})
                    )""",
                params,
            )
        marker = """jsonb_set(payload::jsonb, '{_removed}', 'true'::jsonb)::json""" if db.dsn else (
            """json_set(payload, '$._removed', json('true'))"""
        )
        connection.execute(
            f"""UPDATE approvals SET payload = {marker},
                    status = CASE WHEN status = 'pending' THEN 'cancelled' ELSE status END
                WHERE id IN ({versions}) AND payload ->> '_removed' IS NULL""",
            params,
        )


def list_lesson_reviews(db: Database, teacher_id: int, lesson_id: str, scope: Scope):
    with db.connect() as connection:
        require_scope(connection, teacher_id, scope)
        rows = connection.execute(
            """SELECT * FROM approvals WHERE teacher_id = ? AND course_id = ? AND group_id = ?
               AND action = 'review' AND payload ->> 'lesson_id' = ?
               ORDER BY expires_at DESC, id DESC LIMIT 100""",
            (teacher_id, scope.course_id, scope.group_id, lesson_id),
        ).fetchall()
    return [_view(row) for row in rows]


def require_editable(result: dict):
    if result["action"] != "draft" or result["status"] != "pending":
        raise Conflict("Изменять можно только открытый черновик")


def revise(db: Database, teacher_id: int, approval_id: str, *, edits: dict):
    with db.connect(write=True) as connection:
        row, scope = owned_approval(connection, teacher_id, approval_id, write=True)
        current = _view(row, include_slide_plan=True)
        require_editable(current)
        payload = current["preview"]
        kind = payload["kind"]
        if edits.keys() & {"due_at", "rubric"} and kind != "assignment":
            raise Conflict("Срок сдачи и критерии относятся к заданию")
        if "event_date" in edits and kind != "announcement":
            raise Conflict("Дата события относится к объявлению")
        if ("lesson_plan" in edits and kind != "lecture") or ("slides" in edits and kind != "presentation"):
            raise Conflict("Содержимое не соответствует виду черновика")
        if "body" in edits and (payload.get("lesson_plan") or payload.get("slides")):
            raise Conflict("Измените этапы занятия или слайды в редакторе")
        if "due_at" in edits:
            payload["deadline_origin"] = "teacher" if edits["due_at"] else None
        payload.update(edits)
        payload["body"] = draft_markdown(payload)
        if len(payload["body"]) > 16_000:
            raise Conflict("Черновик не может превышать 16000 символов")
        payload["draft_version"] += 1
        connection.execute("UPDATE approvals SET status = 'cancelled' WHERE id = ?", (approval_id,))
        return _view_with_lesson(connection, _insert_preview(connection, teacher_id, scope, "draft", payload))


def decide(db: Database, teacher_id: int, approval_id: str, *, approve: bool):
    new_status = "confirmed" if approve else "cancelled"
    with db.connect(write=True) as connection:
        row, scope = owned_approval(connection, teacher_id, approval_id, write=True)
        result = _view_with_lesson(connection, row)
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
        return _view_with_lesson(connection, updated)
