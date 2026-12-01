import json
import logging
import re
import sqlite3
import struct

from data import rag, vector_index
from data.embeddings import feature_vector

from .. import postgres
from ..agent.gateway import LLM
from ..agent.query_planner import make_plan, needs_cutoff
from ..db import Database, NotFound, PostgresConnection, require_scope
from ..model import CourseSource, Retrieval, RetrievalResult, Scope
from .schedule import get_lesson, list_lessons

LOG = logging.getLogger(__name__)
VECTOR = struct.Struct("<512f")
MIN_SCORE = 0.24
NO_EVIDENCE = "В материалах курса не нашлось совпадений. Попробуйте уточнить тему или название."
SEARCH_UNAVAILABLE = "Поиск по материалам курса временно недоступен."


def embed(value: str) -> bytes:
    return VECTOR.pack(*feature_vector(value))


def set_rag_reader(connection: PostgresConnection, teacher_id: int, scope: Scope | None):
    # The role and identity last only for this read transaction.
    connection.execute("SET LOCAL ROLE lectra_rag_reader")
    connection.execute(
        """SELECT set_config('lectra.teacher_id', %s, true),
                  set_config('lectra.course_id', %s, true),
                  set_config('lectra.group_id', %s, true)""",
        (str(teacher_id), scope.course_id if scope else "", scope.group_id if scope else ""),
    )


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


def retrieval(db: Database, teacher_id: int, request: Retrieval, *, include_rubric: bool = False,
              model=LLM, instructions="", lesson=None, draft_title=None):
    if db.dsn:
        search_options = {}
        if vector_index.enabled():
            with db.connect() as connection:
                require_scope(connection, teacher_id, request.scope)
            if request.lesson_id and not lesson:
                lesson = get_lesson(db, teacher_id, request.lesson_id, scope=request.scope)
            full_request = instructions or request.instructions or request.query
            explicit_cutoff = needs_cutoff(full_request)
            if not lesson and explicit_cutoff:
                lesson = infer_lesson(db, teacher_id, request.scope, full_request)
            query = request.query[:400]
            if lesson and needs_cutoff(query):
                query = lesson["title"]
            plan = make_plan(query, instructions=full_request, lesson=lesson, draft_title=draft_title, model=model)
            if not lesson and plan.restrict_to_covered:
                if not explicit_cutoff:
                    lesson = infer_lesson(db, teacher_id, request.scope, full_request)
                if not lesson:
                    return search_result([])
            boundary = lesson if plan.restrict_to_covered else None
            search_options = {
                "strategy": plan.strategy, "queries": plan.queries,
                "cutoff": boundary["day"] if boundary else None,
                "start_time": boundary.get("start_time") if boundary else None,
            }
        else:
            query = request.query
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
    query = VECTOR.unpack(embed(request.query))

    def score(blob: bytes) -> float:
        return round(sum(a * b for a, b in zip(query, VECTOR.unpack(blob))), 6)

    with db.connect() as connection:
        require_scope(connection, teacher_id, request.scope)
        connection.create_function("similarity", 1, score, deterministic=True)
        rows = connection.execute(
            """WITH scoped AS MATERIALIZED (
                   SELECT id, course_id, group_id, kind, title, body, due_at, similarity(embedding) AS score, rubric
                   FROM documents
                   WHERE course_id = ? AND group_id = ? AND (? IS NULL OR kind = ?) AND length(trim(body)) > 0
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
        query = (
            """SELECT id, documents.course_id, documents.group_id, kind, title, body, rubric, due_at
               FROM documents JOIN teaching_access USING (course_id, group_id)
               WHERE teaching_access.teacher_id = ? AND id = ?"""
        )
        params = (teacher_id, source_id)
        if scope is not None:
            query += " AND documents.course_id = ? AND documents.group_id = ?"
            params += (scope.course_id, scope.group_id)
        row = connection.execute(query, params).fetchone()
    if row is None:
        raise NotFound("Источник не найден")
    return CourseSource.model_validate(dict(row, citation_id=row["id"])).model_dump(exclude_unset=True)


def rubric_json(connection, source: dict):
    if source["kind"] != "assignment":
        return None
    _, rubric = postgres.assignment_rubric(connection, source["document_id"])
    return json.dumps(rubric, ensure_ascii=False) if rubric else None
