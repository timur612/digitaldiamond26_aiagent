import hashlib
import io
import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event

import psycopg
from psycopg.types.json import Jsonb

from app import DATA_DIR

from .approvals import get_preview, owned_approval
from ..db.connection import PostgresConnection
from ..db.database import Conflict, Database, NotFound

PPTX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
LOG = logging.getLogger(__name__)


def storage_dir() -> Path:
    default = DATA_DIR / "storage" / "artifacts"
    return Path(os.getenv("LECTRA_ARTIFACT_PATH", default)).resolve()


def timestamp(*, lease: bool = False) -> str:
    now = datetime.now(timezone.utc)
    return (now + timedelta(seconds=120) if lease else now).isoformat()


def export_job(db: Database, teacher_id: int, approval_id: str, *, enqueue: bool = False):
    with db.connect(write=enqueue) as conn:
        row, _ = owned_approval(conn, teacher_id, approval_id, write=enqueue)
        content = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        if row["action"] != "draft" or not content.get("slides"):
            raise Conflict("Экспорт PPTX доступен для черновика со слайдами")
        job = conn.execute(
            "SELECT id, status FROM jobs WHERE kind = 'pptx' AND payload ->> 'approval_id' = ?", (approval_id,),
        ).fetchone()
        if enqueue and job is None:
            data = {"approval_id": approval_id, "teacher_id": teacher_id}
            payload = Jsonb(data) if db.dsn else json.dumps(data)
            conn.execute("INSERT INTO jobs (kind, payload, available_at) VALUES ('pptx', ?, ?)", (payload, timestamp()))
            return {"status": "pending"}
        if enqueue and job["status"] == "failed":
            conn.execute("UPDATE jobs SET status = 'pending', available_at = ? WHERE id = ?", (timestamp(), job["id"]))
            return {"status": "pending"}
        return {"status": job["status"] if job else "idle"}


def export_file(db: Database, teacher_id: int, approval_id: str):
    with db.connect() as conn:
        row, _ = owned_approval(conn, teacher_id, approval_id)
        artifact = conn.execute(
            """SELECT f.storage_path FROM artifacts a JOIN files f ON f.id = a.file_id
               WHERE a.draft_version_id = ? AND a.kind = 'pptx'""", (approval_id,),
        ).fetchone()
        if artifact is None:
            raise NotFound("Файл презентации ещё не готов")
        path = Path(artifact["storage_path"]).resolve()
        if not path.is_relative_to(storage_dir()) or not path.is_file():
            raise NotFound("Файл презентации не найден")
        content = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        return path, f"{content['title']}.pptx"


def claim_job(db: Database):
    with db.connect(write=True) as conn:
        lock = " FOR UPDATE SKIP LOCKED" if db.dsn else ""
        job = conn.execute(
            """SELECT id, payload, attempts FROM jobs
               WHERE kind = 'pptx' AND status IN ('pending', 'running') AND available_at <= ?
               ORDER BY available_at, id LIMIT 1""" + lock, (timestamp(),),
        ).fetchone()
        if job is None:
            return None
        attempts = job["attempts"] + 1
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = ?, available_at = ? WHERE id = ?",
            (attempts, timestamp(lease=True), job["id"]),
        )
        return dict(job, attempts=attempts)


def pptx_bytes(preview: dict) -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    slides = list(preview["slides"])
    if sources := preview.get("sources"):
        slides.append({"title": "Источники", "body": "\n\n".join(
            f"{source['title']} · {source['citation_id']}" for source in sources
        )})
    for item in slides:
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for field, top, height, size, color in (
            ("title", 0.55, 1.15, 31, "173153"), ("body", 1.82, 5.05, 20, "263547"),
        ):
            shape = slide.shapes.add_textbox(Inches(0.82), Inches(top), Inches(11.7), Inches(height))
            frame = shape.text_frame
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
            frame.text = item[field]
            for paragraph in frame.paragraphs:
                paragraph.font.name = "Arial"
                paragraph.font.size = Pt(size)
                paragraph.font.bold = field == "title"
                paragraph.font.color.rgb = RGBColor.from_string(color)
    output = io.BytesIO()
    deck.save(output)
    return output.getvalue()


def store_file(content: bytes):
    digest = hashlib.sha256(content).hexdigest()
    root = storage_dir()
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{digest}.pptx"
    if not target.exists():
        with NamedTemporaryFile(dir=root, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                temporary.write(content)
                temporary.close()
                path.replace(target)
            finally:
                path.unlink(missing_ok=True)
    return digest, target


def finish_export(db: Database, job: dict, approval_id: str, content: bytes):
    digest, path = store_file(content)
    with db.connect(write=True) as conn:
        lock = " FOR UPDATE" if isinstance(conn, PostgresConnection) else ""
        current = conn.execute("SELECT status, attempts FROM jobs WHERE id = ?" + lock, (job["id"],)).fetchone()
        if current["status"] != "running" or current["attempts"] != job["attempts"]:
            return
        conn.execute(
            """INSERT INTO files (sha256, format, storage_path, size_bytes) VALUES (?, 'pptx-export', ?, ?)
               ON CONFLICT (sha256, format) DO NOTHING""", (digest, str(path), len(content)),
        )
        file_id = conn.execute("SELECT id FROM files WHERE sha256 = ? AND format = 'pptx-export'", (digest,)).fetchone()["id"]
        conn.execute(
            "INSERT INTO artifacts (draft_version_id, file_id, kind) VALUES (?, ?, 'pptx') ON CONFLICT DO NOTHING",
            (approval_id, file_id),
        )
        conn.execute("UPDATE jobs SET status = 'succeeded' WHERE id = ?", (job["id"],))


def run_export_worker(db: Database, stop: Event):
    while not stop.is_set():
        try:
            job = claim_job(db)
            if not job:
                stop.wait(0.7)
                continue
            payload = json.loads(job["payload"]) if isinstance(job["payload"], str) else job["payload"]
            try:
                preview = get_preview(db, payload["teacher_id"], payload["approval_id"])["preview"]
                finish_export(db, job, payload["approval_id"], pptx_bytes(preview))
            except Exception:
                LOG.exception("PPTX export failed for job %s", job["id"])
                with db.connect(write=True) as conn:
                    conn.execute(
                        "UPDATE jobs SET status = 'failed' WHERE id = ? AND status = 'running' AND attempts = ?",
                        (job["id"], job["attempts"]),
                    )
        except (sqlite3.Error, psycopg.Error):
            LOG.exception("PPTX queue connection failed")
            stop.wait(2)
