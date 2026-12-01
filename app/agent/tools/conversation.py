from datetime import date, timedelta
from sqlite3 import Error as SQLiteError
from typing import Literal

from langchain_core.tools import tool
from langgraph.prebuilt import ToolRuntime
from psycopg import Error as PostgresError

from app.backend.db.database import Database, NotFound
from app.backend.schemas import Draft, DraftKind, Identifier, PlanMinutes, Retrieval, Scope, Text, Title
from app.backend.services.retrieval import search_result, source_by_id
from app.backend.services.schedule import get_lesson as lesson_by_id, list_lessons, with_duration
from app.rag.indexing.vector_index import enabled as hybrid_enabled

from ..dialogue import deadline_from, normalize, scope_of
from ..query_planner import needs_cutoff
from ..retrieval import retrieval
from ..state import TurnContext

SCHEDULE_LIMIT = 50
ConversationRuntime = ToolRuntime[TurnContext, dict]


def matching_pairs(pairs, course_id=None, group=None):
    group = normalize(group) if group else None
    return [
        pair for pair in pairs
        if (course_id is None or pair["course_id"] == course_id)
        and (group is None or group in (normalize(pair["study_group"]), normalize(pair["group_id"])))
    ]


def scope_question(pairs):
    names = ", ".join(f"{pair['course']} · {pair['study_group']}" for pair in pairs)
    return {"status": "clarify", "question": f"Какую дисциплину и группу выбрать ({names})?"}


def mentioned_pairs(runtime: ConversationRuntime):
    mentioned = runtime.state["mentioned_scopes"]
    return [pair for pair in runtime.state["allowed_pairs"] if not mentioned or scope_of(pair) in mentioned]


def select_scope(runtime: ConversationRuntime, course_id: str, group: str | None):
    matches = matching_pairs(mentioned_pairs(runtime), course_id, group)
    active = runtime.state.get("study_context", {}).get("scope")
    scopes = [scope_of(pair) for pair in matches]
    if active in scopes:
        return active, None
    if len(scopes) == 1:
        return scopes[0], None
    if matches:
        return None, scope_question(matches)
    return None, {"status": "error", "error": "Доступная пара курса и группы не найдена"}


def context_scope(runtime: ConversationRuntime):
    active = runtime.state.get("study_context", {}).get("scope")
    if active is None and runtime.state["mentioned_scopes"]:
        return None, scope_question(mentioned_pairs(runtime))
    return Scope.model_validate(active) if active else None, None


def create_conversation_tools(db: Database, model):
    @tool
    def get_schedule(
        runtime: ConversationRuntime,
        period: Literal["today", "tomorrow", "week", "next_week", "nearest", "all"] = "today",
        group: Identifier | None = None, course_id: Identifier | None = None, on_date: str | None = None,
    ) -> dict:
        """Расписание занятий: дата, время, аудитория, тема и длительность. Дедлайнов заданий здесь нет.

        period задаёт сегодня, завтра, текущую или следующую неделю, ближайшее занятие или все даты.
        on_date в формате YYYY-MM-DD имеет приоритет над period. group — название или ID группы.
        """
        mentioned = runtime.state["mentioned_scopes"]
        pairs = matching_pairs(mentioned_pairs(runtime), course_id, group)
        groups = {pair["group_id"] for pair in pairs}
        courses = {pair["course_id"] for pair in pairs}
        if group and len(groups) > 1:
            return {"status": "clarify", "question": "По какой дисциплине посмотреть расписание этой группы?"}
        if (group or course_id) and not pairs:
            return {"status": "error", "error": "Доступная пара курса и группы не найдена"}
        if mentioned and len(groups) > 1 and len(courses) > 1:
            return scope_question(pairs)
        if mentioned:
            course_id = next(iter(courses)) if len(courses) == 1 else course_id
        group_id = next(iter(groups)) if (group or mentioned) and len(groups) == 1 else None
        clock = runtime.context.clock
        today = clock.date()
        start = end = after = None
        limit = SCHEDULE_LIMIT + 1
        if on_date is not None:
            try:
                start = end = date.fromisoformat(on_date)
            except ValueError:
                return {"status": "error", "error": "Дата должна быть в формате YYYY-MM-DD"}
        elif period in ("today", "tomorrow"):
            start = end = today + timedelta(days=int(period == "tomorrow"))
        elif period in ("week", "next_week"):
            start = today - timedelta(days=today.weekday()) + timedelta(weeks=int(period == "next_week"))
            end = start + timedelta(days=6)
        elif period == "nearest":
            after, limit = clock, 1
        lessons = list_lessons(
            db, runtime.context.teacher_id, start=start, end=end, after=after, limit=limit,
            course_id=course_id, group_id=group_id,
        )
        return {"status": "ok", "timezone": "Asia/Yakutsk",
                "lessons": [with_duration(lesson) for lesson in lessons[:SCHEDULE_LIMIT]],
                "has_more": len(lessons) > SCHEDULE_LIMIT}

    @tool
    def get_courses(runtime: ConversationRuntime, group: Identifier | None = None) -> dict:
        """Список доступных преподавателю дисциплин, их ID и групп. Используй, чтобы определить course_id.

        При необходимости укажи название или ID группы. Используй этот инструмент для выбора курса, а search_course — для материалов.
        """
        courses = {}
        for pair in matching_pairs(runtime.state["allowed_pairs"], group=group):
            course = courses.setdefault(pair["course_id"], {"id": pair["course_id"], "name": pair["course"], "groups": []})
            course["groups"].append({"id": pair["group_id"], "name": pair["study_group"]})
        return {"status": "ok", "courses": list(courses.values())}

    @tool
    def get_lesson(runtime: ConversationRuntime, lesson_id: Identifier) -> dict:
        """Открыть конкретное занятие по lesson_id из расписания. Возвращает тему, время и длительность."""
        scope, error = context_scope(runtime)
        if error:
            return error
        try:
            lesson = lesson_by_id(db, runtime.context.teacher_id, lesson_id, scope=scope)
        except NotFound:
            return {"status": "not_found", "error": "Занятие не найдено"}
        return {"status": "ok", "lessons": [lesson], "scope": scope_of(lesson)}

    @tool
    def search_course(
        runtime: ConversationRuntime, course_id: Identifier, query: Text, top_k: int = 5,
        group: Identifier | None = None, kind: Literal["lecture", "assignment"] | None = None,
        lesson_id: Identifier | None = None,
    ) -> dict:
        """Поиск требований, критериев, дедлайнов и учебных материалов внутри курса.

        Укажи course_id из get_courses или get_schedule, ключевые слова или название материала в query.
        Если в курсе несколько групп, укажи нужную группу. kind ограничивает поиск лекциями или заданиями.
        Для конкретного занятия передай lesson_id из расписания. Поиск учтёт его тему и дату.
        """
        scope, error = select_scope(runtime, course_id, group)
        if error:
            return error
        instructions = runtime.state["draft_instructions"]
        context = runtime.state["study_context"]
        if not lesson_id and context.get("scope") == scope and (
            needs_cutoff(instructions) or runtime.state["route"] in {"lesson_preparation", "presentation"}
        ):
            lesson_id = context.get("lesson_id")
        request = Retrieval(action="retrieval", scope=scope, query=query, kind=kind,
                            limit=max(1, min(top_k, 10)), lesson_id=lesson_id)
        try:
            result = retrieval(db, runtime.context.teacher_id, request, include_rubric=True,
                               model=model, instructions=instructions)
        except NotFound:
            return {"status": "not_found", "error": "Занятие не найдено"}
        except (PostgresError, SQLiteError):
            result = search_result([], unavailable=True)
        context_key = {"lesson_id": lesson_id} if db.dsn and hybrid_enabled() else {}
        return {"scope": scope, "query": query, "kind": kind, "limit": request.limit, **context_key, **result}

    def open_source(runtime: ConversationRuntime, source_id: str, *, assignment: bool = False):
        scope, error = context_scope(runtime)
        if error:
            return error
        try:
            source = source_by_id(db, runtime.context.teacher_id, source_id, scope=scope)
            if assignment and source["kind"] != "assignment":
                raise NotFound("Задание не найдено")
        except NotFound:
            return {"status": "not_found", "error": "Задание не найдено" if assignment else "Источник не найден"}
        except (PostgresError, SQLiteError):
            return search_result([], unavailable=True)
        result = {"status": "ok", "source": source}
        if scope:
            result["scope"] = scope.model_dump()
        elif source["group_id"] is not None:
            result["scope"] = scope_of(source)
        return result

    @tool
    def get_source(runtime: ConversationRuntime, source_id: Identifier) -> dict:
        """Получить точный фрагмент учебного материала по citation_id из результатов поиска."""
        return open_source(runtime, source_id)

    @tool
    def get_assignment(runtime: ConversationRuntime, assignment_id: Identifier) -> dict:
        """Открыть задание по ID задания из поиска и получить требования, критерии и срок сдачи."""
        return open_source(runtime, assignment_id, assignment=True)

    @tool
    def save_draft(
        runtime: ConversationRuntime, course_id: Identifier, kind: DraftKind,
        title: Title, group: Identifier | None = None, lesson_id: Identifier | None = None,
        plan_minutes: PlanMinutes | None = None,
    ) -> dict:
        """Подготовить предпросмотр нового учебного материала, задания или объявления.

        Укажи курс, группу, вид и заголовок черновика. Для материала конкретной пары возьми lesson_id из расписания
        и сначала найди материалы по теме через search_course. Для плана без занятия укажи plan_minutes, если длительность известна.
        """
        scope, error = select_scope(runtime, course_id, group)
        if error:
            return error
        ctx = runtime.context
        instructions = runtime.state["draft_instructions"]
        request = Draft(
            action="draft", scope=scope, kind=kind, title=title, instructions=instructions,
            lesson_id=lesson_id, plan_minutes=plan_minutes if kind == "lecture" else None,
            due_at=deadline_from(instructions, ctx.clock) if kind == "assignment" else None,
        )
        return {"status": "ok", "scope": scope, "request": request.model_dump(mode="json")}

    prepare_draft = save_draft.model_copy(update={"name": "prepare_draft"})
    return [get_schedule, get_courses, get_lesson, search_course, get_source, get_assignment, save_draft, prepare_draft]
