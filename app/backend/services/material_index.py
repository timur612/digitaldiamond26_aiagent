import logging
from threading import Event

import psycopg

from app.rag.retrieval import vector_index_for

from ..db.database import Database

LOG = logging.getLogger(__name__)


def index_material(db: Database, version_id: int | None = None) -> bool:
    with db.connect(write=True) as conn:
        job = conn.execute(
            """SELECT j.version_id
               FROM material_vector_jobs j JOIN current_document_versions v ON v.id = j.version_id
               JOIN documents d ON d.id = v.document_id
               WHERE j.indexed_at IS NULL AND d.archived_at IS NULL AND (
                   (%(version)s::bigint IS NULL AND j.retry_at <= now()) OR j.version_id = %(version)s
               )
               ORDER BY j.retry_at, j.version_id
               LIMIT 1 FOR UPDATE OF j SKIP LOCKED""", {"version": version_id},
        ).fetchone()
        if not job:
            return False
        key = job["version_id"]
        try:
            vector_index_for(conn).sync(conn, [key])
        except psycopg.Error:
            raise
        except Exception:
            LOG.exception("Qdrant indexing failed for version %s", key)
            conn.execute("UPDATE material_vector_jobs SET retry_at = clock_timestamp() + interval '30 seconds' WHERE version_id = %s",
                         (key,))
            return False
        conn.execute("UPDATE material_vector_jobs SET indexed_at = clock_timestamp() WHERE version_id = %s", (key,))
        return True


def run_worker(db: Database, stop: Event):
    while not stop.is_set():
        try:
            if not index_material(db):
                stop.wait(2)
        except psycopg.Error:
            LOG.exception("Material indexing queue connection failed")
            stop.wait(2)
