import sqlite3
from collections.abc import Callable
from datetime import datetime
from typing import Annotated
from uuid import UUID
from zipfile import BadZipFile

import pymupdf
from docx.opc.exceptions import PackageNotFoundError as DocxPackageError
from fastapi import Depends, FastAPI, HTTPException, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langchain_core.runnables import RunnableConfig
from lxml.etree import XMLSyntaxError
from openpyxl.utils.exceptions import InvalidFileException
from pptx.exc import PackageNotFoundError as PptxPackageError
from psycopg import Error as PostgresError
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.agent.draft import revise_content
from app.agent.gateway import LLM, ModelError
from app.agent.intent import choose_action, load_examples
from app.agent.state import TurnContext
from app.observability import observe_agent
from app.rag.ingestion.pipeline import max_file_mb

from .. import auth
from ..db.database import Conflict, Database, Forbidden, NotFound, teaching_pairs
from ..schemas import (
    AgentRequest, ConversationResponse, ConversationStart, ConversationTurn, CourseSource, IntentRequest, LessonFields,
    Login, NewLesson, PreviewRevision, Scope,
)
from ..services import approvals, documents, exports
from ..services.calendar_export import export_plan
from ..services.conversations import conversation_turn, create_conversation, delete_conversation
from ..services.materials import (
    InvalidMaterial, MaterialInput, list_materials, material_file, original_material, remove_material, upload_material,
)
from ..services.retrieval import source_by_id
from ..services.reviews import lesson_assignments
from ..services.schedule import add_lesson, cancel_lesson, edit_lesson, get_lesson, list_lessons
from .agent_stream import accepts_events, agent_stream

bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
PathID = Annotated[str, Path(min_length=1, max_length=100)]
DATABASE_ERRORS = (sqlite3.Error, PostgresError)
ERROR_STATUS = {Forbidden: 403, NotFound: 404, Conflict: 409, ModelError: 502,
                **dict.fromkeys(DATABASE_ERRORS, 503)}


def error_details(exc: Exception):
    for kind, status in ERROR_STATUS.items():
        if isinstance(exc, kind):
            return status, "База данных недоступна" if kind in DATABASE_ERRORS else str(exc)
    return None


def unauthorized(message: str):
    return HTTPException(401, message, headers={"WWW-Authenticate": "Bearer"})


def docx_response(data: bytes, title: str):
    return Response(data, media_type=documents.DOCX_MEDIA_TYPE, headers={
        "Content-Disposition": documents.filename_header(title), "Cache-Control": "no-store",
    })


async def material_form(request: Request, limit_mb: int):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "multipart/form-data":
        raise HTTPException(415, "Отправьте файл и метаданные в multipart/form-data.")
    limit = limit_mb * 1024 * 1024 + 128 * 1024
    size_error = HTTPException(413, f"Файл превышает лимит {limit_mb} МБ.")
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > limit:
        raise size_error

    async def limited_stream():
        length = 0
        async for part in request.stream():
            length += len(part)
            if length > limit:
                raise size_error
            yield part

    try:
        return await MultiPartParser(
            request.headers, limited_stream(), max_files=1, max_fields=1, max_part_size=64 * 1024,
        ).parse()
    except MultiPartException as exc:
        raise HTTPException(400, "Загрузите один файл и одну запись метаданных.") from exc


def register_routes(
    app: FastAPI, db: Database, model: Callable[[], LLM], graph, *,
    agent_config: Callable[[], RunnableConfig] | None,
    current_time: Callable[[], datetime],
) -> None:
    async def application_error(_: Request, exc: Exception):
        status, detail = error_details(exc)
        return JSONResponse({"detail": detail}, status_code=status)

    for error in ERROR_STATUS:
        app.add_exception_handler(error, application_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        errors = [{"loc": item["loc"], "msg": item["msg"], "type": item["type"]} for item in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    def current_teacher(credentials: Credentials):
        if credentials is None:
            raise unauthorized("Требуется вход")
        teacher = auth.teacher_for_token(db, credentials.credentials)
        if teacher is None:
            raise unauthorized("Сессия недействительна или истекла")
        return dict(teacher)

    @app.post("/auth/login")
    def login(body: Login, response: Response):
        token = auth.login(db, body.username, body.password)
        if token is None:
            raise unauthorized("Неверный логин или пароль")
        response.headers["Cache-Control"] = "no-store"
        return {"access_token": token, "token_type": "bearer", "expires_in": auth.SESSION_SECONDS}

    @app.post("/auth/logout", status_code=204, dependencies=[Depends(current_teacher)])
    def logout(credentials: Credentials):
        with db.connect(write=True) as connection:
            connection.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (auth.token_hash(credentials.credentials),)
            )

    @app.get("/me")
    def me(teacher: dict = Depends(current_teacher)):
        pairs = teaching_pairs(db, teacher["id"])
        return {"username": teacher["username"], "now": current_time().isoformat(), "teaching": [
            {key: value for key, value in pair.items() if key != "allowed"} for pair in pairs
        ]}

    @app.get("/materials")
    def materials(scope: Annotated[Scope, Depends()], teacher: dict = Depends(current_teacher)):
        return list_materials(db, teacher["id"], scope)

    @app.get("/materials/{document_id}/download")
    def download_material(document_id: PathID, scope: Annotated[Scope, Depends()], teacher: dict = Depends(current_teacher)):
        path, filename = material_file(db, teacher["id"], scope, document_id)
        return FileResponse(path, filename=filename, headers={"Cache-Control": "no-store"})

    @app.get("/materials/{document_id}/docx")
    def export_material_docx(document_id: PathID, scope: Annotated[Scope, Depends()], teacher: dict = Depends(current_teacher)):
        material = original_material(db, teacher["id"], scope, document_id, with_body=True)
        if material is None:
            raise NotFound("Оригинал файла недоступен")
        try:
            data, title = documents.material_docx(material["path"], material["filename"], material["body"])
        except (BadZipFile, DocxPackageError, PptxPackageError, InvalidFileException, XMLSyntaxError,
                pymupdf.FileDataError, OSError, ValueError) as exc:
            raise HTTPException(422, "Не удалось преобразовать материал в DOCX.") from exc
        return docx_response(data, title)

    @app.delete("/materials/{document_id}", status_code=204)
    def delete_material(document_id: PathID, scope: Annotated[Scope, Depends()], teacher: dict = Depends(current_teacher)):
        remove_material(db, teacher["id"], scope, document_id)

    @app.get("/materials/{document_id}/calendar")
    def calendar_plan(document_id: PathID, scope: Annotated[Scope, Depends()], teacher: dict = Depends(current_teacher)):
        try:
            data = export_plan(db, teacher["id"], scope, document_id)
        except InvalidMaterial as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(data, media_type="text/calendar",
                        headers={"Content-Disposition": 'attachment; filename="calendar-plan.ics"',
                                 "Cache-Control": "no-store"})

    @app.post("/materials", status_code=201)
    async def add_material(request: Request, teacher: dict = Depends(current_teacher)):
        limit = max_file_mb()
        form = await material_form(request, limit)
        try:
            file, metadata = form.get("file"), form.get("metadata")
            if not isinstance(file, UploadFile) or not file.filename or not isinstance(metadata, str):
                raise HTTPException(400, "Укажите файл и его метаданные.")
            if not file.size:
                raise HTTPException(422, "Файл пуст.")
            if file.size > limit * 1024 * 1024:
                raise HTTPException(413, f"Файл превышает лимит {limit} МБ.")
            try:
                data = MaterialInput.model_validate_json(metadata)
                return await run_in_threadpool(upload_material, db, teacher["id"], data, file.filename, file.file)
            except ValidationError as exc:
                raise HTTPException(422, exc.errors(include_url=False, include_context=False, include_input=False)) from exc
            except InvalidMaterial as exc:
                raise HTTPException(422, str(exc)) from exc
        finally:
            await form.close()

    @app.post("/agent")
    def run_agent(body: AgentRequest, request: Request, teacher: dict = Depends(current_teacher)):
        def compute():
            config = agent_config() if agent_config else None
            with observe_agent(app.state.agent_tracer, body.action, config) as config:
                state = graph.invoke({"request": body, "teacher_id": teacher["id"]}, config=config)
            return state["result"]

        return agent_stream(compute, error_details) if accepts_events(request) else compute()

    @app.post("/agent/intent", dependencies=[Depends(current_teacher)])
    def suggest_action(body: IntentRequest):
        action = choose_action(model(), body.text, load_examples())
        return {"action": action or "clarify"}

    @app.get("/sources/{source_id}", response_model=CourseSource, response_model_exclude_unset=True)
    def get_source(
        source_id: Annotated[str, Path(min_length=1, max_length=100)],
        response: Response,
        teacher: dict = Depends(current_teacher),
    ):
        response.headers["Cache-Control"] = "no-store"
        return source_by_id(db, teacher["id"], source_id)

    @app.post("/conversations", status_code=201)
    def start_conversation(body: ConversationStart | None = None, teacher: dict = Depends(current_teacher)):
        approval_id = body.approval_id.hex if body and body.approval_id else None
        return {"thread_id": create_conversation(db, teacher["id"], approval_id)}

    @app.delete("/conversations/{thread_id}", status_code=204)
    def remove_conversation(thread_id: UUID, teacher: dict = Depends(current_teacher)):
        delete_conversation(db, teacher["id"], thread_id.hex, app.state.conversation_graph.checkpointer.delete_thread)

    @app.post("/conversations/{thread_id}/turns", response_model=ConversationResponse, response_model_exclude_unset=True)
    def send_turn(thread_id: UUID, body: ConversationTurn, request: Request, teacher: dict = Depends(current_teacher)):
        def compute():
            with conversation_turn(db, teacher["id"], thread_id.hex) as initial_draft_id:
                config = agent_config() if agent_config else {}
                config = {**config, "configurable": {**config.get("configurable", {}), "thread_id": thread_id.hex}}
                with observe_agent(app.state.agent_tracer, "conversation", config) as config:
                    state = app.state.conversation_graph.invoke(
                        {"trigger": True}, config=config, durability="sync",
                        context=TurnContext(teacher["id"], body, current_time(), initial_draft_id),
                    )
                return state["response"]

        return agent_stream(compute, error_details) if accepts_events(request) else compute()

    @app.get("/approvals/{approval_id}")
    def get_preview(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return approvals.get_preview(db, teacher["id"], approval_id.hex)

    @app.get("/drafts")
    def list_drafts(teacher: dict = Depends(current_teacher)):
        return approvals.list_drafts(db, teacher["id"])

    @app.get("/drafts/{draft_id}/versions")
    def list_draft_versions(draft_id: UUID, teacher: dict = Depends(current_teacher)):
        return approvals.list_drafts(db, teacher["id"], draft_id=draft_id.hex)

    @app.get("/courses/{course_id}/lessons")
    def course_lessons(course_id: PathID, teacher: dict = Depends(current_teacher)):
        if not any(pair["course_id"] == course_id for pair in teaching_pairs(db, teacher["id"])):
            raise Forbidden("Нет доступа к дисциплине")
        return {"lessons": list_lessons(db, teacher["id"], course_id=course_id)}

    @app.post("/lessons", status_code=201)
    def create_schedule_lesson(body: NewLesson, teacher: dict = Depends(current_teacher)):
        return add_lesson(db, teacher["id"], body)

    @app.patch("/lessons/{lesson_id}")
    def update_schedule_lesson(lesson_id: PathID, body: LessonFields, teacher: dict = Depends(current_teacher)):
        return edit_lesson(db, teacher["id"], lesson_id, body)

    @app.delete("/lessons/{lesson_id}", status_code=204)
    def cancel_schedule_lesson(lesson_id: PathID, teacher: dict = Depends(current_teacher)):
        cancel_lesson(db, teacher["id"], lesson_id)
    @app.get("/lessons/{lesson_id}/drafts")
    def lesson_drafts(lesson_id: PathID, teacher: dict = Depends(current_teacher)):
        lesson = get_lesson(db, teacher["id"], lesson_id)
        scope = Scope(course_id=lesson["course_id"], group_id=lesson["group_id"])
        return approvals.list_drafts(db, teacher["id"], scope=scope, lesson_id=lesson_id)

    @app.post("/lessons/{lesson_id}/drafts/{approval_id}")
    def attach_draft(lesson_id: PathID, approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return approvals.attach_draft(db, teacher["id"], approval_id.hex, lesson_id)

    @app.delete("/lessons/{lesson_id}/drafts/{approval_id}", status_code=204)
    def remove_lesson_material(lesson_id: PathID, approval_id: UUID, teacher: dict = Depends(current_teacher)):
        approvals.remove_lesson_material(db, teacher["id"], approval_id.hex, lesson_id)

    @app.get("/lessons/{lesson_id}/reviews")
    def lesson_reviews(lesson_id: PathID, teacher: dict = Depends(current_teacher)):
        lesson = get_lesson(db, teacher["id"], lesson_id)
        scope = Scope(course_id=lesson["course_id"], group_id=lesson["group_id"])
        return {"assignments": lesson_assignments(db, teacher["id"], lesson_id, scope),
                "reviews": approvals.list_lesson_reviews(db, teacher["id"], lesson_id, scope)}

    @app.patch("/approvals/{approval_id}")
    def revise_preview(approval_id: UUID, changes: PreviewRevision, teacher: dict = Depends(current_teacher)):
        current = approvals.get_preview(db, teacher["id"], approval_id.hex, include_slide_plan=bool(changes.instructions))
        approvals.require_editable(current)
        edits = changes.model_dump(mode="json", exclude_unset=True, exclude={"instructions"})
        if changes.instructions:
            edits.update(revise_content(current["preview"], changes.instructions, model))
        return approvals.revise(db, teacher["id"], approval_id.hex, edits=edits)

    @app.post("/approvals/{approval_id}/confirm")
    def confirm(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return approvals.decide(db, teacher["id"], approval_id.hex, approve=True)

    @app.post("/approvals/{approval_id}/cancel")
    def cancel(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return approvals.decide(db, teacher["id"], approval_id.hex, approve=False)

    @app.post("/approvals/{approval_id}/export", status_code=202)
    def start_export(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return exports.export_job(db, teacher["id"], approval_id.hex, enqueue=True)

    @app.get("/approvals/{approval_id}/export")
    def export_status(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        return exports.export_job(db, teacher["id"], approval_id.hex)

    @app.get("/approvals/{approval_id}/export/download")
    def download_export(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        path, filename = exports.export_file(db, teacher["id"], approval_id.hex)
        return FileResponse(path, media_type=exports.PPTX_MEDIA_TYPE, filename=filename,
                            headers={"Cache-Control": "no-store"})

    @app.get("/approvals/{approval_id}/export/docx")
    def export_approval_docx(approval_id: UUID, teacher: dict = Depends(current_teacher)):
        result = approvals.get_preview(db, teacher["id"], approval_id.hex)
        return docx_response(*documents.approval_docx(result))
