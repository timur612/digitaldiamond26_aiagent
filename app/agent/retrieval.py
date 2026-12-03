from app.backend.db.database import Database, require_scope
from app.backend.schemas import Retrieval
from app.backend.services.retrieval import infer_lesson, search_course, search_result
from app.backend.services.schedule import get_lesson
from app.rag.indexing.vector_index import enabled as hybrid_enabled

from .gateway import LLM
from .progress import report_search
from .query_planner import make_plan, needs_cutoff


@report_search()
def retrieval(
    db: Database, teacher_id: int, request: Retrieval, *, include_rubric: bool = False,
    model=LLM, instructions="", lesson=None, draft_title=None,
):
    query = request.query
    search_options = {}
    if db.dsn and hybrid_enabled():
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
    return search_course(db, teacher_id, request, query=query, include_rubric=include_rubric, **search_options)
