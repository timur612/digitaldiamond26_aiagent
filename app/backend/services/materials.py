import hashlib
import json
import os
import shutil
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, BinaryIO, Literal
from zipfile import BadZipFile

import pymupdf
from docx.opc.exceptions import PackageNotFoundError as DocxPackageError
from lxml.etree import XMLSyntaxError
from pptx.exc import PackageNotFoundError as PptxPackageError
from pydantic import Field, HttpUrl, StringConstraints, field_validator

from app import DATA_DIR
from app.rag.indexing import vector_index
from app.rag.indexing.embeddings import embed
from app.rag.ingestion.pipeline import (
    DOCUMENT_TYPES, Engine, file_revision, index_semantics, max_file_mb, snapshot, store_version,
)
from app.rag.ingestion.structure import Block, chunk_groups

from ..db.database import Database, Forbidden, NotFound, require_scope
from ..schemas import Identifier, Scope, Title
from .material_index import index_material
from .retrieval import set_rag_reader

EXTENSIONS = {".pdf", ".pptx", ".docx", ".txt", ".xlsx"}
NUMBER = Annotated[int, Field(ge=1)]
MANIFEST_TEXT = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class MaterialInput(Scope):
    shared: bool = False
    id: Identifier
    title: Title
    type: Identifier
    education_level: Literal["spo", "bachelor", "master"]
    program_code: Identifier | None = None
    program_profile: Title | None = None
    semester: NUMBER | None = None
    notes: MANIFEST_TEXT | None = None
    language: Annotated[str, StringConstraints(pattern=r"^[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$", max_length=20)]
    topic_tags: list[Identifier] = Field(default_factory=list, max_length=50)
    lecture: NUMBER | None = None
    seminar: NUMBER | None = None
    taught_on: date | None = None
    access: Literal["teacher_only_pending_review", "draft_teacher_review"] = "teacher_only_pending_review"
    source_family_id: Identifier | None = None
    derived_from: Identifier | None = None
    authority: Identifier | None = None
    url: HttpUrl | None = None

    @field_validator("type")
    @classmethod
    def document_type(cls, value):
        if value not in DOCUMENT_TYPES:
            raise ValueError("Выберите тип материала из списка")
        return value

    @field_validator("topic_tags")
    @classmethod
    def unique_tags(cls, values):
        return list(dict.fromkeys(values))


class InvalidMaterial(ValueError):
    pass


PG_FILES = """
    FROM current_document_versions v JOIN documents d ON d.id = v.document_id
    JOIN files f ON f.id = v.file_id
"""
PG_FILE_SCOPE = "d.course_id = %s AND (d.group_id IS NULL OR d.group_id = %s) AND d.archived_at IS NULL"
SQLITE_FILES = """
    FROM material_uploads m JOIN documents d ON d.id = m.document_id JOIN files f ON f.id = m.file_id
"""
SQLITE_SHARED = "json_type(m.manifest, '$.group') = 'null'"
SQLITE_FILE_SCOPE = f"d.course_id = ? AND (d.group_id = ? OR {SQLITE_SHARED})"

PG_MATERIALS = f"""
    SELECT d.id, d.title, d.group_id, v.version, coalesce(v.structured->'manifest', '{{}}'::jsonb) AS manifest,
           coalesce(v.structured->'manifest'->>'path', d.relative_path) AS filename,
           ltrim(f.format, '.') AS format, d.taught_on,
           (SELECT 'chunk-' || id FROM chunks WHERE document_version_id = v.id ORDER BY ordinal LIMIT 1) AS citation_id,
           v.created_at, j.indexed_at, j.version_id AS index_job
    {PG_FILES}
    LEFT JOIN material_vector_jobs j ON j.version_id = v.id
    WHERE {PG_FILE_SCOPE}
"""
SQLITE_MATERIALS = f"""
    SELECT d.id, CASE WHEN length(trim(d.body)) > 0 THEN d.id END AS citation_id,
           d.title, CASE WHEN {SQLITE_SHARED} THEN NULL ELSE d.group_id END AS group_id,
           m.version, m.manifest, ltrim(f.format, '.') AS format,
           json_extract(m.manifest, '$.path') AS filename, json_extract(m.manifest, '$.taught_on') AS taught_on
    {SQLITE_FILES} WHERE {SQLITE_FILE_SCOPE}
"""


def material_record(row):
    result = dict(row)
    result.pop("created_at", None)
    if isinstance(result["manifest"], str):
        result["manifest"] = json.loads(result["manifest"])
    indexed = result.pop("indexed_at", None)
    queued = result.pop("index_job", None)
    result["index_status"] = ("no_text" if not result["citation_id"] else "indexed" if indexed else
                              "pending" if queued and vector_index.enabled() else "searchable")
    return result


def list_materials(db: Database, teacher_id: int, scope: Scope):
    with db.connect() as connection:
        require_scope(connection, teacher_id, scope)
        if db.dsn:
            set_rag_reader(connection, teacher_id, scope)
            sql = PG_MATERIALS + " ORDER BY v.created_at DESC, d.id"
        else:
            sql = SQLITE_MATERIALS + " ORDER BY m.rowid DESC"
        rows = connection.execute(sql, (scope.course_id, scope.group_id)).fetchall()
    return {"materials": [material_record(row) for row in rows], "max_file_mb": max_file_mb()}


def material_file(db: Database, teacher_id: int, scope: Scope, document_id: str, *, calendar: bool = False):
    row = original_material(db, teacher_id, scope, document_id)
    if row and (not calendar or row["format"] == ".xlsx" and row["type"] == "calendar_plan"):
        return row["path"], row["filename"]
    raise NotFound("Календарно-тематический план не найден" if calendar else "Оригинал файла недоступен")


def original_material(db: Database, teacher_id: int, scope: Scope, document_id: str, *, with_body: bool = False):
    with db.connect() as connection:
        require_scope(connection, teacher_id, scope)
        body = (", v.body" if db.dsn else ", d.body") if with_body else ""
        if db.dsn:
            sql = f"""SELECT f.storage_path, f.format, v.structured->'manifest'->>'type' AS type,
                             coalesce(v.structured->'manifest'->>'path', d.relative_path) AS filename {body}
                      {PG_FILES} WHERE {PG_FILE_SCOPE} AND d.id = %s"""
        else:
            sql = f"""SELECT f.storage_path, f.format, m.manifest ->> 'type' AS type,
                             m.manifest ->> 'path' AS filename {body}
                      {SQLITE_FILES} WHERE {SQLITE_FILE_SCOPE} AND d.id = ?"""
        row = connection.execute(sql, (scope.course_id, scope.group_id, document_id)).fetchone()
    if row:
        path = Path(row["storage_path"])
        if path.is_file():
            filename = Path((row["filename"] or path.name).replace("\\", "/")).name or path.name
            return dict(row, path=path, filename=filename)


def remove_material(db: Database, teacher_id: int, scope: Scope, document_id: str):
    with db.connect(write=True) as connection:
        require_scope(connection, teacher_id, scope, lock=True)
        params = (scope.course_id, scope.group_id, document_id)
        if db.dsn:
            row = connection.execute(
                f"SELECT d.group_id {PG_FILES} WHERE {PG_FILE_SCOPE} AND d.id = %s FOR UPDATE OF d", params,
            ).fetchone()
        else:
            row = connection.execute(SQLITE_MATERIALS + " AND d.id = ?", params).fetchone()
        if row is None:
            raise NotFound("Материал не найден")
        if row["group_id"] is None:
            require_material_scope(connection, db, teacher_id, scope, shared=True, lock=True, operation="удаления")
        if db.dsn:
            connection.execute("UPDATE documents SET archived_at = now() WHERE id = ?", (document_id,))
        else:
            connection.execute("DELETE FROM documents WHERE id = ?", (document_id,))


def require_material_scope(connection, db: Database, teacher_id: int, scope: Scope, *, shared: bool,
                           lock: bool = False, operation: str = "загрузки"):
    require_scope(connection, teacher_id, scope, lock=lock)
    if not shared:
        return
    groups = "SELECT course_id, group_id FROM course_offerings" if db.dsn else """
        SELECT course_id, group_id FROM teaching_access
        UNION SELECT course_id, group_id FROM lessons
        UNION SELECT course_id, group_id FROM documents
    """
    rows = connection.execute(
        f"SELECT group_id FROM ({groups}) AS groups WHERE course_id = ? ORDER BY group_id", (scope.course_id,),
    ).fetchall()
    try:
        for row in rows:
            if row["group_id"] != scope.group_id:
                require_scope(connection, teacher_id, Scope(course_id=scope.course_id, group_id=row["group_id"]), lock=lock)
    except Forbidden as exc:
        raise Forbidden(f"Для {operation} общего материала нужен доступ ко всем группам дисциплины") from exc


def calendar_date(connection, scope, data):
    numbers = {kind: str(number) for kind, number in (("Лекция", data.lecture), ("Семинар", data.seminar)) if number}
    if data.taught_on or not numbers:
        return data.taught_on.isoformat() if data.taught_on else None
    rows = connection.execute(
        """SELECT DISTINCT loc->>'lesson_kind' AS kind, loc->>'lesson_number' AS number, loc->>'lesson_day' AS day
           FROM current_document_versions v JOIN documents d ON d.id = v.document_id
           JOIN chunks c ON c.document_version_id = v.id
           CROSS JOIN LATERAL jsonb_array_elements(c.provenance->'blocks') AS loc
           WHERE d.course_id = %s AND (d.group_id IS NULL OR d.group_id = %s) AND d.archived_at IS NULL
             AND v.structured->'manifest'->>'type' = 'calendar_plan' AND loc->>'lesson_day' IS NOT NULL""",
        (scope.course_id, None if data.shared else scope.group_id),
    ).fetchall()
    dates = {kind: {row["day"] for row in rows if row["kind"] == kind and row["number"] == number}
             for kind, number in numbers.items()}
    return max(next(iter(days)) for days in dates.values()) if all(len(days) == 1 for days in dates.values()) else None


def store_mock(connection, scope, key, digest, archive, size, metadata, body):
    doc_id = f"upload-{key}"
    kind = "assignment" if metadata["type"] == "assignment" else "lecture"
    title = metadata["title"]
    connection.execute(
        """INSERT INTO documents (id, course_id, group_id, kind, title, body, embedding) VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, title = excluded.title,
               body = excluded.body, embedding = excluded.embedding""",
        (doc_id, scope.course_id, scope.group_id, kind, title, body, embed(f"{title}\n{title}\n{body}")),
    )
    file_id = connection.execute(
        """INSERT INTO files (sha256, format, storage_path, size_bytes) VALUES (?, ?, ?, ?)
           ON CONFLICT(sha256, format) DO UPDATE SET storage_path = excluded.storage_path RETURNING id""",
        (digest, archive.suffix, str(archive), size),
    ).fetchone()["id"]
    connection.execute(
        """INSERT INTO material_uploads (document_id, version, file_id, manifest) VALUES (?, 1, ?, ?)
           ON CONFLICT(document_id) DO UPDATE SET version = material_uploads.version + 1,
               file_id = excluded.file_id, manifest = excluded.manifest
           WHERE material_uploads.file_id <> excluded.file_id OR material_uploads.manifest <> excluded.manifest""",
        (doc_id, file_id, json.dumps(metadata, ensure_ascii=False, sort_keys=True)),
    )
    return connection.execute(SQLITE_MATERIALS + " AND d.id = ?", (scope.course_id, scope.group_id, doc_id)).fetchone()


def upload_material(db: Database, teacher_id: int, data: MaterialInput, filename: str, file: BinaryIO):
    scope = Scope(course_id=data.course_id, group_id=data.group_id)
    with db.connect() as connection:
        require_material_scope(connection, db, teacher_id, scope, shared=data.shared)
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    suffix = Path(name).suffix.lower()
    if suffix not in EXTENSIONS:
        raise InvalidMaterial("Выберите PDF, PPTX, DOCX, TXT или XLSX для календарного плана.")
    if suffix == ".xlsx" and data.type != "calendar_plan":
        raise InvalidMaterial("Для XLSX выберите тип «Календарный план».")
    if len(name) > 255 or any(ord(char) < 32 for char in name):
        raise InvalidMaterial("Укажите допустимое имя файла длиной до 255 символов.")

    engine = Engine(use_tokenizer=bool(db.dsn))
    with TemporaryDirectory() as root:
        path = Path(root) / f"source{suffix}"
        with path.open("wb") as target:
            shutil.copyfileobj(file, target)
        try:
            parsed = engine.parse(path, data.type)
        except (BadZipFile, DocxPackageError, PptxPackageError, XMLSyntaxError, KeyError, ValueError, pymupdf.FileDataError) as exc:
            raise InvalidMaterial("Не удалось прочитать файл. Проверьте его формат и содержимое.") from exc
        body, structured, fragments = parsed
        if not fragments and body.strip():
            fragments = list(chunk_groups([Block(body)], document_type=data.type, count=engine.count))
            parsed = body, structured, fragments
        store = Path(os.getenv("LECTRA_MATERIAL_PATH", DATA_DIR / "storage" / "originals")).resolve()
        digest, archive, signature = snapshot(path, store)
        group = None if data.shared else scope.group_id
        key = hashlib.sha256(f"{scope.course_id}\0{group or ''}\0{data.id}".encode()).hexdigest()
        relative = f"uploads/{key}"
        with db.connect(write=True) as connection:
            require_material_scope(connection, db, teacher_id, scope, shared=data.shared, lock=True)
            course = connection.execute("SELECT name FROM courses WHERE id = ?", (scope.course_id,)).fetchone()
            metadata = data.model_dump(mode="json", exclude_none=True, exclude={"group_id", "shared"})
            metadata.update(schema_version="1.0", group=group, course_title=course["name"],
                            format=suffix[1:], path=name, classification_source="human",
                            source_family_id=data.source_family_id or data.derived_from or data.id)
            if not db.dsn:
                row = store_mock(connection, scope, key, digest, archive, signature[0], metadata, parsed[0])
            else:
                if day := calendar_date(connection, scope, data):
                    metadata["taught_on"] = day
                revision = file_revision(engine, suffix, metadata)
                _, version_id = store_version(connection, scope.course_id, relative, path, digest, archive,
                                              signature, revision, parsed, metadata, allow_empty=True, restore_archived=True)
                index_semantics(connection, version_id)
                if fragments:
                    connection.execute(
                        """INSERT INTO material_vector_jobs (version_id, retry_at)
                           VALUES (%s, now() + interval '1 minute') ON CONFLICT DO NOTHING""", (version_id,),
                    )
                row = connection.execute(PG_MATERIALS + " AND v.id = %s",
                                         (scope.course_id, scope.group_id, version_id)).fetchone()
    result = material_record(row)
    if result["index_status"] == "pending" and index_material(db, version_id):
        result["index_status"] = "indexed"
    return result
