from datetime import date, datetime

from ..db import Database, require_scope
from ..model import Schedule, Scope


def schedule(db: Database, teacher_id: int, request: Schedule):
    return {"lessons": list_lessons(
        db, teacher_id, start=request.start, end=request.end, scope=request.scope,
    )}


def list_lessons(
    db: Database, teacher_id: int, *, start: date | None = None, end: date | None = None,
    course_id: str | None = None, group_id: str | None = None,
    after: datetime | None = None, limit: int = -1, scope: Scope | None = None,
):
    with db.connect() as connection:
        if scope:
            require_scope(connection, teacher_id, scope)
            course_id, group_id = scope.course_id, scope.group_id
        time_comparison = "start_time >= :after_time" if db.dsn else "time(start_time) >= time(:after_time)"
        rows = connection.execute(
            f"""SELECT lessons.*, courses.name AS course, study_groups.name AS study_group
                FROM lessons
                JOIN teaching_access USING (course_id, group_id)
                JOIN courses ON courses.id = lessons.course_id
                JOIN study_groups ON study_groups.id = lessons.group_id
                WHERE teaching_access.teacher_id = :teacher_id
                    AND (:start IS NULL OR day >= :start) AND (:end IS NULL OR day <= :end)
                    AND (:course_id IS NULL OR lessons.course_id = :course_id)
                    AND (:group_id IS NULL OR lessons.group_id = :group_id)
                    AND (:after_day IS NULL OR day > :after_day
                         OR (day = :after_day AND {time_comparison}))
                ORDER BY day, start_time, lessons.id LIMIT :limit""",
            {
                "teacher_id": teacher_id, "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None, "course_id": course_id, "group_id": group_id,
                "after_day": after.date().isoformat() if after else None,
                "after_time": after.time().isoformat() if after else None,
                "limit": None if db.dsn and limit == -1 else limit,
            },
        ).fetchall()
    if db.dsn:
        for row in rows:
            row["day"] = row["day"].isoformat()
            for field in ("start_time", "end_time"):
                value = row[field]
                row[field] = value.isoformat(
                    timespec="auto" if value.second or value.microsecond else "minutes"
                )
    return [dict(row) for row in rows]
