import time
from contextlib import contextmanager
from uuid import uuid4

from . import approvals
from ..db.database import Conflict, Database, NotFound


def create_conversation(db: Database, teacher_id: int, approval_id: str | None):
    if approval_id:
        approval = approvals.get_preview(db, teacher_id, approval_id)
        if approval["action"] != "draft":
            raise Conflict("К диалогу можно привязать черновик материала или задания")
    thread_id = uuid4().hex
    with db.connect(write=True) as connection:
        connection.execute(
            "INSERT INTO conversations (id, teacher_id, initial_draft_id) VALUES (?, ?, ?)",
            (thread_id, teacher_id, approval_id),
        )
    return thread_id


def delete_conversation(db: Database, teacher_id: int, thread_id: str, delete_checkpoint):
    with conversation_turn(db, teacher_id, thread_id):
        delete_checkpoint(thread_id)
        with db.connect(write=True) as connection:
            connection.execute("DELETE FROM conversations WHERE id = ? AND teacher_id = ?", (thread_id, teacher_id))


@contextmanager
def conversation_turn(db: Database, teacher_id: int, thread_id: str):
    token = uuid4().hex
    with db.connect(write=True) as connection:
        lock = " FOR UPDATE" if db.dsn else ""
        row = connection.execute(
            "SELECT initial_draft_id, lease_until FROM conversations WHERE id = ? AND teacher_id = ?" + lock,
            (thread_id, teacher_id),
        ).fetchone()
        if row is None:
            raise NotFound("Диалог не найден")
        now = int(time.time())
        if row["lease_until"] and row["lease_until"] > now:
            raise Conflict("Предыдущая реплика ещё обрабатывается")
        connection.execute(
            "UPDATE conversations SET lease_token = ?, lease_until = ? WHERE id = ?",
            (token, now + 300, thread_id),
        )
    try:
        yield row["initial_draft_id"]
    finally:
        with db.connect(write=True) as connection:
            connection.execute(
                """UPDATE conversations SET lease_token = NULL, lease_until = NULL
                   WHERE id = ? AND lease_token = ?""",
                (thread_id, token),
            )
