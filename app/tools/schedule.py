from ..db import Database, require_scope
from ..model import Schedule


def schedule(db: Database, teacher_id: int, request: Schedule):
    filters = ""
    params = [teacher_id, request.start.isoformat(), request.end.isoformat()]
    with db.connect() as connection:
        if request.scope:
            require_scope(connection, teacher_id, request.scope)
            filters = "AND lessons.course_id = ? AND lessons.group_id = ?"
            params.extend((request.scope.course_id, request.scope.group_id))
        rows = connection.execute(
            f"""SELECT lessons.*, courses.name AS course, study_groups.name AS study_group
                FROM lessons
                JOIN teaching_access USING (course_id, group_id)
                JOIN courses ON courses.id = lessons.course_id
                JOIN study_groups ON study_groups.id = lessons.group_id
                WHERE teaching_access.teacher_id = ? AND day BETWEEN ? AND ? {filters}
                ORDER BY day, start_time, lessons.id""",
            params,
        ).fetchall()
    return {"lessons": [dict(row) for row in rows]}
