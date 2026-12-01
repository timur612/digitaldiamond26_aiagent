"""Load course files into PostgreSQL and search their indexed fragments."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from datetime import date

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
from psycopg.types.json import Jsonb

from data import vector_index
from data.embeddings import semantic_model
from data.native import docx_blocks, pptx_blocks, xlsx_blocks
from data.postgres import BASE, connect, database_url, initialize
from data.rag import active_versions, backfill_parents, insert_chunks, insert_semantic, search, vector_index_for
from data.structure import approximate_tokens, chunk_groups, markdown_blocks, render_blocks

FORMATS = {".pdf", ".docx", ".pptx", ".epub", ".md", ".txt", ".html", ".htm",
           ".xlsx", ".png", ".jpg", ".jpeg", ".tiff", ".tif"}
DOCUMENT_TYPES = {
    "slides", "lecture", "lecture_notes", "seminar", "research_paper", "journal_issue",
    "textbook", "methodology", "calendar_plan", "curriculum", "syllabus", "assignment",
    "rubric", "educational_program", "reference", "dataset",
}
LOG = logging.getLogger("course-rag")


def manifest_files(folder, manifest):
    catalog = json.loads(manifest.read_text(encoding="utf-8-sig"))
    course = catalog["course_id"]
    documents = {}
    seen = set()
    for row in catalog["documents"]:
        path = (folder / row["path"]).resolve()
        if not path.is_relative_to(folder) or path in documents or row["id"] in seen:
            raise ValueError(f"Invalid or duplicate manifest entry: {row['path']}")
        if row.get("classification_source") != "human" or row.get("type") not in DOCUMENT_TYPES:
            raise ValueError(f"Explicit document type required: {row['path']}")
        if path.suffix.lower() not in FORMATS or row.get("format", path.suffix[1:].lower()) != path.suffix[1:].lower():
            raise ValueError(f"Unsupported manifest format: {row['path']}")
        if not path.is_file():
            raise ValueError(f"Missing manifest file: {row['path']}")
        documents[path] = row
        seen.add(row["id"])
    days = {}
    for path, row in documents.items():
        if row["type"] != "calendar_plan" or path.suffix.lower() != ".xlsx":
            continue
        for block in xlsx_blocks(path, calendar=True):
            if block.kind == "calendar_event" and {"lesson_day", "lesson_number"} <= block.locations[0].keys():
                location = block.locations[0]
                key = (location["lesson_kind"], location["lesson_number"])
                if key in days and days[key] != location["lesson_day"]:
                    raise ValueError(f"Conflicting calendar dates for {key}")
                days[key] = location["lesson_day"]
    for path, row in documents.items():
        dates = [days.get((kind, row[field])) for kind, field in (("Семинар", "seminar"), ("Лекция", "lecture"))
                 if isinstance(row.get(field), int)]
        taught_on = row.get("taught_on") or (max(dates) if dates and all(dates) else None)
        metadata = {**{key: value for key, value in catalog.items() if key != "documents"}, **row,
                    "course_title": catalog.get("course_title", course),
                    "group": row.get("group", catalog.get("group")), "taught_on": taught_on}
        yield course, path.relative_to(folder).as_posix(), path, metadata


def files_by_course(root):
    for course in sorted(root.iterdir()):
        if not course.is_dir() or course.is_symlink() or course.name.startswith("."):
            continue
        manifest = course / "manifest.json"
        if manifest.is_file():
            yield from manifest_files(course, manifest)
            continue
        for path in sorted(course.rglob("*")):
            relative = path.relative_to(course)
            if any(part.startswith((".", "~$")) for part in relative.parts):
                continue
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if root in p.parents):
                continue
            if path.is_file():
                yield course.name, relative.as_posix(), path, {}


def signature(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


def max_file_mb():
    return int(os.getenv("MAX_FILE_MB", "200"))


def snapshot(path, store):
    """Archive by SHA-256, rejecting files that change while being copied."""
    before = signature(path)
    limit = max_file_mb() * 1024 * 1024
    if not 0 < before[0] <= limit:
        raise ValueError("Empty file or exceeds MAX_FILE_MB")
    store.mkdir(parents=True, exist_ok=True)
    sha256 = hashlib.sha256()
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=store, delete=False) as dst, path.open("rb") as src:
            temp = Path(dst.name)
            total = 0
            while block := src.read(1024 * 1024):
                total += len(block)
                if total > limit:
                    raise ValueError("File exceeds MAX_FILE_MB")
                sha256.update(block)
                dst.write(block)
        if before != signature(path) or total != before[0]:
            raise RuntimeError("File changed during copying")
        digest = sha256.hexdigest()
        dest = store / digest[:2] / (digest + path.suffix.lower())
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            os.replace(temp, dest)
        return digest, dest, before
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class Engine:
    def __init__(self, *, ocr=False, use_tokenizer=True):
        self.ocr = ocr
        self.use_tokenizer = use_tokenizer
        self.count = vector_index.token_count if use_tokenizer else approximate_tokens
        self._converter = None

    def revision(self, suffix):
        parser = suffix[1:] if suffix in {".md", ".txt", ".docx", ".pptx", ".xlsx"} or (
            suffix == ".pdf" and not self.ocr
        ) else "docling"
        tokens = vector_index.MODEL_REVISION[:8] if self.use_tokenizer and vector_index.enabled() else "approx"
        default = f"{parser}-parent-child-v1-{tokens}"
        return os.getenv("PIPELINE_REVISION") or default

    def parse(self, path, document_type=""):
        suffix = path.suffix.lower()
        document_type = document_type or ("slides" if suffix == ".pptx" else "")
        options = {"document_type": document_type, "count": self.count}
        if suffix in {".txt", ".md"}:
            blocks = list(markdown_blocks(path.read_text(encoding="utf-8-sig")))
            return render_blocks(blocks), {}, list(chunk_groups(blocks, **options))
        if suffix in {".docx", ".pptx", ".xlsx"}:
            loader = {".docx": docx_blocks, ".pptx": pptx_blocks, ".xlsx": xlsx_blocks}[suffix]
            blocks = list(loader(path, calendar=document_type == "calendar_plan") if suffix == ".xlsx" else loader(path))
            return render_blocks(blocks), {}, list(chunk_groups(blocks, **options))
        if suffix == ".pdf" and not self.ocr:
            from data.pdf_layout import read_pdf

            body, metadata, fragments = read_pdf(path, **options)
            missing = metadata["pages_without_text"]
            if missing and fragments:
                LOG.warning("PDF pages without text: %s. Run with --ocr to include scanned pages.", missing)
            return body, metadata, fragments
        return self.parse_with_docling(path, **options)

    def parse_with_docling(self, path, **options):
        try:
            from docling.chunking import HierarchicalChunker
            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions, TesseractCliOcrOptions
            from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
        except ModuleNotFoundError as exc:
            raise RuntimeError("Install docling for OCR and formats other than PDF, Markdown and text") from exc
        if self._converter is None:
            opts = PdfPipelineOptions(do_ocr=True, do_table_structure=True)
            opts.ocr_options = TesseractCliOcrOptions(lang=["rus", "eng"])
            self._converter = DocumentConverter(format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=opts),
                InputFormat.IMAGE: ImageFormatOption(pipeline_options=opts),
            })
        result = self._converter.convert(path)
        if result.status.value != "success":
            raise RuntimeError(f"Docling conversion status: {result.status.value}; {result.errors}")
        document = result.document
        fragments = []
        for chunk in HierarchicalChunker().chunk(dl_doc=document):
            pages = tuple(sorted({p.page_no for item in chunk.meta.doc_items for p in (item.prov or [])}))
            provenance = chunk.meta.model_dump(mode="json")
            blocks = (replace(block, pages=pages, locations=(provenance,)) for block in markdown_blocks(chunk.text))
            fragments.extend(chunk_groups(blocks, initial_headings=chunk.meta.headings or (), **options))
        return document.export_to_markdown().replace("\x00", ""), document.export_to_dict(), fragments


def current_version(connection, course, relative):
    return connection.execute(
        """SELECT v.id, v.version, v.pipeline_revision, f.sha256
           FROM documents d JOIN current_document_versions v ON v.document_id = d.id
           JOIN files f ON v.file_id = f.id
           WHERE d.course_id = %s AND d.relative_path = %s AND d.archived_at IS NULL""",
        (course, relative),
    ).fetchone()


def matches(version, digest, revision):
    return version and version["sha256"] == digest and version["pipeline_revision"] == revision


def store_version(connection, course, relative, path, digest, archive, sig, revision, parsed, metadata, *, allow_empty=False):
    title = metadata.get("title") or path.stem
    group = metadata.get("group")
    kind = "assignment" if metadata.get("type") == "assignment" else "lecture"
    taught_on = metadata.get("taught_on")
    body, structured, fragments = parsed
    if metadata:
        structured = {**structured, "manifest": metadata}
    if not fragments and not allow_empty:
        raise ValueError("No indexable text. For scanned PDFs, retry with --ocr.")
    with connection.transaction():
        connection.execute("INSERT INTO courses (id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                           (course, metadata.get("course_title", course)))
        if group:
            connection.execute("INSERT INTO groups (id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (group, group))
            connection.execute("INSERT INTO course_offerings (course_id, group_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                               (course, group))
        connection.execute(
            """INSERT INTO documents (course_id, group_id, kind, title, relative_path, taught_on)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (course_id, relative_path) DO NOTHING""",
            (course, group, kind, title, relative, taught_on),
        )
        doc = connection.execute(
            "SELECT id FROM documents WHERE course_id = %s AND relative_path = %s FOR UPDATE",
            (course, relative),
        ).fetchone()
        if signature(path) != sig:
            raise RuntimeError("Source changed before indexing")
        active = current_version(connection, course, relative)
        if matches(active, digest, revision):
            return "reused", active["id"]
        previous = connection.execute(
            "SELECT version FROM current_document_versions WHERE document_id = %s", (doc["id"],),
        ).fetchone()
        file_id = connection.execute(
            """INSERT INTO files (sha256, format, storage_path, size_bytes) VALUES (%s, %s, %s, %s)
               ON CONFLICT (sha256, format) DO UPDATE SET storage_path = excluded.storage_path
               RETURNING id""",
            (digest, path.suffix.lower(), str(archive), sig[0]),
        ).fetchone()["id"]
        version = connection.execute(
            """INSERT INTO document_versions (document_id, version, file_id, pipeline_revision, body, structured)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
            (doc["id"], previous["version"] + 1 if previous else 1, file_id, revision, body, Jsonb(structured)),
        ).fetchone()
        insert_chunks(connection, version["id"], title, fragments)
        connection.execute(
            """UPDATE documents SET archived_at = NULL, group_id = %s, kind = %s, title = %s, taught_on = %s
               WHERE id = %s""", (group, kind, title, taught_on, doc["id"]),
        )
        if kind == "assignment":
            connection.execute("INSERT INTO assignments (id) VALUES (%s) ON CONFLICT DO NOTHING", (doc["id"],))
        return "indexed", version["id"]


def file_revision(engine, suffix, metadata):
    revision = engine.revision(suffix)
    if metadata:
        revision += ":" + hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:16]
    return revision


def index_semantics(connection, version_id):
    if not vector_index.enabled() and (model := semantic_model()):
        missing = connection.execute(
            """SELECT c.id, c.context FROM chunks c
               WHERE c.document_version_id = %s
                 AND NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.chunk_id = c.id AND e.model = %s)
               ORDER BY c.ordinal""",
            (version_id, model),
        ).fetchall()
        insert_semantic(connection, model, [(row["id"], row["context"]) for row in missing])


def ingest_one(connection, engine, course, relative, path, store, metadata=None):
    metadata = metadata or {}
    digest, archive, sig = snapshot(path, store)
    revision = file_revision(engine, path.suffix.lower(), metadata)
    active = current_version(connection, course, relative)
    if matches(active, digest, revision):
        outcome, version_id = "reused", active["id"]
    else:
        parsed = engine.parse(archive, metadata.get("type", ""))
        outcome, version_id = store_version(connection, course, relative, path, digest, archive, sig, revision,
                                            parsed, metadata)
    index_semantics(connection, version_id)
    return outcome, sig


def scan(connection, engine, root, store, cache, failed, stable=None):
    counts = Counter()
    for course, relative, path, metadata in files_by_course(root):
        if path.suffix.lower() not in FORMATS:
            if path not in cache:
                LOG.warning("Unsupported: %s/%s", course, relative)
                cache[path] = "unsupported"
            counts["unsupported"] += 1
            continue
        sig = None
        try:
            sig = (signature(path), metadata)
            if stable is not None:
                previous = stable.get(path)
                stable[path] = sig
                if previous != sig:
                    continue
            if cache.get(path) == sig:
                counts["unchanged"] += 1
                continue
            last = failed.get(path)
            if stable is not None and last and last[0] == sig and time.monotonic() - last[1] < 60:
                continue
            outcome, actual = ingest_one(connection, engine, course, relative, path, store, metadata)
            cache[path] = (actual, metadata)
            failed.pop(path, None)
            counts[outcome] += 1
            LOG.info("%s: %s/%s", outcome, course, relative)
        except Exception:
            counts["failed"] += 1
            failed[path] = (sig, time.monotonic())
            LOG.exception("Failed: %s/%s", course, relative)
    return counts


def main():
    load_dotenv(BASE.parent / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("init-db")
    commands.add_parser("courses")
    commands.add_parser("index")
    for name in ("ingest", "watch"):
        command = commands.add_parser(name)
        command.add_argument("--root", type=Path, default=BASE / "raw")
        command.add_argument("--store", type=Path, default=BASE / "storage" / "originals")
        command.add_argument("--ocr", action="store_true")
        if name == "watch":
            command.add_argument("--interval", type=float, default=5)
    command = commands.add_parser("search")
    command.add_argument("--course", required=True)
    command.add_argument("--group")
    command.add_argument("--query", required=True)
    command.add_argument("--through-date", type=date.fromisoformat)
    command.add_argument("--limit", type=int, default=6)
    command.add_argument("--json", action="store_true")
    args = parser.parse_args()
    dsn = database_url()
    if not dsn:
        parser.error("Set LECTRA_DATABASE_URL in .env or in the environment")
    if args.cmd == "init-db":
        initialize(dsn)
        return 0
    if args.cmd == "watch" and args.interval <= 0:
        parser.error("interval must be positive")
    if args.cmd == "search" and (not args.query.strip() or not 1 <= args.limit <= 100):
        parser.error("query must be nonempty; limit 1..100")
    if not vector_index.enabled() and (args.cmd == "index" or (args.cmd == "search" and args.through_date)):
        parser.error("Set LECTRA_QDRANT_URL to use the hybrid index")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with connect(dsn, autocommit=True) as connection:
        if args.cmd == "search":
            query, options = args.query, {}
            unanchored = False
            if vector_index.enabled():
                from app.agent.query_planner import make_plan

                query = args.query[:400]
                plan = make_plan(query, instructions=args.query, lesson={"day": str(args.through_date)}
                                 if args.through_date else None)
                options = {"strategy": plan.strategy, "queries": plan.queries, "cutoff": args.through_date}
                unanchored = plan.restrict_to_covered and not args.through_date
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                rows = [] if unanchored else search(connection, args.course, query, args.limit, group=args.group, **options)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    location = ", ".join(map(str, row["pages"])) or "—"
                    label = row["relative_path"] or row["title"]
                    section = " / ".join(row["headings"])
                    print(f"\n[{row['id']}] {label} | {location}")
                    if section:
                        print(section)
                    print(row.get("parent_context") or row["body"])
        elif args.cmd == "index":
            with connection.transaction():
                backfill_parents(connection)
            with connection.transaction():
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                versions = active_versions(connection)
                if versions:
                    vector_index_for(connection).sync(connection, versions)
            print(json.dumps({"active_versions": len(versions)}))
        elif args.cmd == "courses":
            rows = connection.execute(
                """SELECT c.id AS course_id, c.name, count(d.id) AS documents
                   FROM courses c LEFT JOIN documents d ON d.course_id = c.id AND d.archived_at IS NULL
                   GROUP BY c.id ORDER BY c.id""",
            ).fetchall()
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            root, store = args.root.resolve(), args.store.resolve()
            if root == store or root in store.parents:
                parser.error("store must be outside the source root")
            if not root.is_dir():
                parser.error(f"source directory does not exist: {root}")
            engine = Engine(ocr=args.ocr)
            cache, failed = {}, {}
            if args.cmd == "ingest":
                counts = scan(connection, engine, root, store, cache, failed)
                print(json.dumps(counts, ensure_ascii=False))
                return int(counts["failed"] > 0)
            stable = {}
            try:
                while True:
                    counts = scan(connection, engine, root, store, cache, failed, stable)
                    if any(counts[key] for key in ("indexed", "reused", "failed")):
                        LOG.info("Scan: %s", dict(counts))
                    time.sleep(args.interval)
            except KeyboardInterrupt:
                return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
