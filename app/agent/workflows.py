from ..approvals import create_preview
from ..db import Database
from ..model import Draft, Retrieval
from ..tools.draft import prepare_draft
from ..tools.retrieval import retrieval, source_excerpt
from ..tools.schedule import get_lesson


def prepare_preview(
    db: Database, teacher_id: int, request: Draft, model, *,
    sources: list[dict] | None = None, lesson_outline: bool = True, repair_output: bool = True,
):
    lesson = get_lesson(db, teacher_id, request.lesson_id, scope=request.scope) if request.lesson_id else None
    if request.kind == "announcement":
        sources = []
    elif sources is None or (lesson and not sources):
        query = lesson["title"] if lesson else f"{request.title} {request.instructions}"
        search = Retrieval(action="retrieval", scope=request.scope, query=query[:200], limit=5)
        sources = retrieval(db, teacher_id, search, include_rubric=True)["sources"]
    evidence = {"lesson": lesson, "sources": [source_excerpt(source, 2_400) for source in sources[:5]]}
    payload = prepare_draft(request, model, evidence=evidence, lesson_outline=lesson_outline, repair_output=repair_output)
    return create_preview(db, teacher_id, request.scope, "draft", payload, lesson_id=request.lesson_id)
