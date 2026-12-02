import json
import logging
import re

from app.rag import retrieval as rag
from app.rag.indexing import vector_index
from app.rag.indexing.embeddings import VECTOR, embed

from ..db import repositories as postgres
from ..db.connection import PostgresConnection
from ..db.database import SQLITE_ACTIVE_DOCUMENT, Database, NotFound, require_scope
from ..schemas import CourseSource, Retrieval, RetrievalResult, Scope
from .schedule import list_lessons

LOG = logging.getLogger(__name__)
MIN_SCORE = 0.24
NO_EVIDENCE = "В материалах курса не нашлось совпадений. Попробуйте уточнить тему или название."
SEARCH_UNAVAILABLE = "Поиск по материалам курса временно недоступен."
SQLITE_SHARED_DOCUMENT = """EXISTS (
    SELECT 1 FROM material_uploads m WHERE m.document_id = d.id AND json_type(m.manifest, '$.group') = 'null'
)"""


def set_rag_reader(connection: PostgresConnection, teacher_id: int, scope: Scope | None):
    # The role and identity last only for this read transaction.
    connection.execute("SET LOCAL ROLE lectra_rag_reader")
    connection.execute(
        """SELECT set_config('lectra.teacher_id', %s, true),
                  set_config('lectra.course_id', %s, true),
                  set_config('lectra.group_id', %s, true)""",
        (str(teacher_id), scope.course_id if scope else "", scope.group_id if scope else ""),
    )


def study_words(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


def infer_lesson(db, teacher_id, scope, text):
    context = re.search(r"^\s*контекст\s*:\s*([^\n]+)", text, re.IGNORECASE | re.MULTILINE)
    normalized = study_words(context[1] if context else text)
    current = re.match(r"(?:текущ\w+ )?((?:лекция|семинар) \d+)\b", normalized)
    if current:
        normalized = current[1]

    def matches(*names):
        return any(f" {name} " in f" {normalized} " for name in names if len(name) >= 8)

    lessons = []
    for lesson in list_lessons(db, teacher_id, scope=scope):
        title = study_words(lesson["title"])
        numbered = re.match(r"(?:лекция|семинар) \d+\b", title)
        if matches(title, numbered[0] if numbered else ""):
            lessons.append(lesson)
    if lessons:
        return lessons[0] if len(lessons) == 1 else None

    with db.connect() as connection:
        require_scope(connection, teacher_id, scope)
        set_rag_reader(connection, teacher_id, scope)
        materials = connection.execute(
            """SELECT d.title, d.taught_on::text AS day,
                      v.structured->'manifest'->>'seminar' AS seminar,
                      v.structured->'manifest'->>'lecture' AS lecture
               FROM current_document_versions v JOIN documents d ON d.id = v.document_id
               WHERE d.course_id = %s AND (d.group_id IS NULL OR d.group_id = %s) AND d.taught_on IS NOT NULL""",
            (scope.course_id, scope.group_id),
        ).fetchall()
    matches_by_date = {}
    for row in materials:
        aliases = [study_words(row["title"])]
        aliases.extend(f"{label} {row[key]}" for key, label in (("seminar", "семинар"), ("lecture", "лекция"))
                       if row[key])
        if matches(*aliases):
            matches_by_date.setdefault(row["day"], {"title": row["title"], "day": row["day"]})
    return next(iter(matches_by_date.values())) if len(matches_by_date) == 1 else None


def search_course(
    db: Database, teacher_id: int, request: Retrieval, *, query: str, include_rubric: bool = False,
    **search_options,
):
    if db.dsn:
        with db.connect() as connection:
            require_scope(connection, teacher_id, request.scope)
            set_rag_reader(connection, teacher_id, request.scope)
            try:
                sources = rag.search(connection, request.scope.course_id, query, request.limit,
                                     group=request.scope.group_id, kind=request.kind, **search_options)
            except vector_index.IndexUnavailable:
                LOG.exception("Hybrid retrieval failed")
                return search_result([], unavailable=True)
            if include_rubric:
                for source in sources:
                    source["rubric"] = rubric_json(connection, source)
        return search_result(sources)
    query_vector = VECTOR.unpack(embed(query))

    def score(blob: bytes) -> float:
        return round(sum(a * b for a, b in zip(query_vector, VECTOR.unpack(blob))), 6)

    with db.connect() as connection:
        require_scope(connection, teacher_id, request.scope)
        connection.create_function("similarity", 1, score, deterministic=True)
        rows = connection.execute(
            f"""WITH scoped AS MATERIALIZED (
                   SELECT id, course_id, CASE WHEN {SQLITE_SHARED_DOCUMENT} THEN NULL ELSE group_id END AS group_id,
                          kind, title, body, due_at, similarity(embedding) AS score, rubric
                   FROM documents d
                   WHERE course_id = ? AND (group_id = ? OR {SQLITE_SHARED_DOCUMENT})
                     AND (? IS NULL OR kind = ?) AND length(trim(body)) > 0 AND {SQLITE_ACTIVE_DOCUMENT}
               )
               SELECT * FROM scoped WHERE score >= ? ORDER BY score DESC, id LIMIT ?""",
            (request.scope.course_id, request.scope.group_id, request.kind, request.kind, MIN_SCORE, request.limit),
        ).fetchall()
    sources = [dict(row, citation_id=row["id"]) for row in rows]
    if not include_rubric:
        for source in sources:
            del source["rubric"]
    return search_result(sources)


def search_result(sources: list[dict], *, unavailable: bool = False):
    empty_status = "unavailable" if unavailable else "no_evidence"
    return RetrievalResult(status="ok" if sources else empty_status, sources=sources).model_dump(exclude_unset=True)


def source_excerpt(source: dict, limit: int):
    data = dict(source)
    fragment = data.pop("fragment", None) or data["body"]
    body = data.pop("parent_context", None) or fragment
    position = body.find(fragment[:limit])
    start = max(0, min(position - max(0, (limit - len(fragment)) // 2), len(body) - limit))
    return {**data, "body": body[start:start + limit], "truncated": len(body) > limit}


def source_by_id(db: Database, teacher_id: int, source_id: str, *, scope: Scope | None = None):
    with db.connect() as connection:
        if db.dsn:
            set_rag_reader(connection, teacher_id, scope)
            source = rag.get_source(connection, teacher_id, source_id)
            if source is None:
                raise NotFound("Источник не найден")
            source["rubric"] = rubric_json(connection, source) if source.pop("is_current") else None
            return CourseSource.model_validate(source).model_dump(exclude_unset=True)
        row = connection.execute(
            f"""SELECT d.id, d.course_id, CASE WHEN {SQLITE_SHARED_DOCUMENT} THEN NULL ELSE d.group_id END AS group_id,
                       d.kind, d.title, d.body, d.rubric, d.due_at
                FROM documents d WHERE d.id = :source AND (:course IS NULL OR d.course_id = :course)
                  AND {SQLITE_ACTIVE_DOCUMENT} AND EXISTS (
                      SELECT 1 FROM teaching_access t WHERE t.teacher_id = :teacher AND t.course_id = d.course_id
                        AND (t.group_id = d.group_id OR {SQLITE_SHARED_DOCUMENT})
                        AND (:group_id IS NULL OR t.group_id = :group_id)
                  )""",
            {"source": source_id, "teacher": teacher_id, "course": scope.course_id if scope else None,
             "group_id": scope.group_id if scope else None},
        ).fetchone()
    if row is None:
        raise NotFound("Источник не найден")
    return CourseSource.model_validate(dict(row, citation_id=row["id"])).model_dump(exclude_unset=True)


def rubric_json(connection, source: dict):
    if source["kind"] != "assignment":
        return None
    _, rubric = postgres.assignment_rubric(connection, source["document_id"])
    return json.dumps(rubric, ensure_ascii=False) if rubric else None
