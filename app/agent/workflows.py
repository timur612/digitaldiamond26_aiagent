from data.vector_index import enabled as hybrid_enabled

from ..approvals import create_preview
from ..db import Database
from ..model import Draft, Retrieval
from ..tools.draft import prepare_draft
from ..tools.retrieval import retrieval, source_excerpt
from ..tools.schedule import get_lesson
from .query_planner import needs_cutoff


def prepare_preview(
    db: Database, teacher_id: int, request: Draft, model, *,
    sources: list[dict] | None = None, repair_output: bool = True,
):
    lesson = get_lesson(db, teacher_id, request.lesson_id, scope=request.scope) if request.lesson_id else None
    hybrid = db.dsn and hybrid_enabled()
    if request.kind == "announcement":
        sources = []
    elif sources is None or (lesson and not sources and not hybrid):
        query = lesson["title"] if lesson else request.title
        if not hybrid and not lesson:
            query = f"{request.title} {request.instructions}"
        search = Retrieval(action="retrieval", scope=request.scope, query=query[:200], lesson_id=request.lesson_id, limit=5)
        sources = retrieval(db, teacher_id, search, include_rubric=True, model=model,
                            instructions=request.instructions, lesson=lesson, draft_title=request.title)["sources"]
    evidence = {"lesson": lesson, "sources": [source_excerpt(source, 2_400) for source in sources[:5]]}
    if hybrid and needs_cutoff(request.instructions):
        evidence["coverage"] = ("Используй тему текущего занятия и подтверждённые в источниках пройденные темы. "
                                "Если нужной предпосылки нет в материалах, обозначь, что её нужно уточнить.")
    payload = prepare_draft(request, model, evidence=evidence, repair_output=repair_output)
    return create_preview(db, teacher_id, request.scope, "draft", payload, lesson_id=request.lesson_id)
