import json

from psycopg.types.json import Json

from app.rag.indexing import vector_index
from app.rag.indexing.embeddings import semantic_model
from app.rag.retrieval import insert_chunks, insert_semantic
from app.rag.ingestion.structure import chunk_groups, markdown_blocks

from .database import Conflict


def index_document(connection, document_id, course_id, group_id, kind, title, body, rubric, due_at):
    connection.execute(
        """INSERT INTO documents (id, course_id, group_id, kind, title)
           VALUES (%s, %s, %s, %s, %s)""",
        (document_id, course_id, group_id, kind, title),
    )
    version = connection.execute(
        """INSERT INTO document_versions (document_id, version, pipeline_revision, body)
           VALUES (%s, 1, 'authoring-parent-child-v1', %s) RETURNING id""",
        (document_id, body),
    ).fetchone()["id"]
    groups = chunk_groups(markdown_blocks(body), document_type=kind, count=vector_index.token_count)
    fragments = insert_chunks(connection, version, title, groups)
    if not vector_index.enabled() and (model := semantic_model()):
        insert_semantic(connection, model, fragments)
    if kind == "assignment":
        connection.execute("INSERT INTO assignments (id, due_at) VALUES (%s, %s)", (document_id, due_at))
        if rubric:
            rubric_version = connection.execute(
                "INSERT INTO rubric_versions (assignment_id, version) VALUES (%s, 1) RETURNING id",
                (document_id,),
            ).fetchone()["id"]
            with connection.cursor() as cursor:
                cursor.executemany(
                    """INSERT INTO rubric_criteria (rubric_version_id, ordinal, description, max_points)
                       VALUES (%s, %s, %s, %s)""",
                    [(rubric_version, ordinal, name, points)
                     for ordinal, (name, points) in enumerate(json.loads(rubric).items(), 1)],
                )
    return version


def sync_draft_lesson(connection, draft_id):
    connection.execute(
        """UPDATE documents d SET lesson_id = link.lesson_id
           FROM document_versions v
           JOIN publications p ON p.document_version_id = v.id
           JOIN draft_versions dv ON dv.id = p.approval_id
           JOIN draft_lessons link ON link.draft_id = dv.draft_id
           WHERE d.id = v.document_id AND dv.draft_id = %s AND d.lesson_id IS DISTINCT FROM link.lesson_id""",
        (draft_id,),
    )


def assignment_rubric(connection, assignment_id):
    rows = connection.execute(
        """SELECT rc.description, rc.max_points, r.id
           FROM rubric_versions r JOIN rubric_criteria rc ON rc.rubric_version_id = r.id
           WHERE r.id = (SELECT id FROM rubric_versions WHERE assignment_id = %s ORDER BY version DESC LIMIT 1)
           ORDER BY rc.ordinal""",
        (assignment_id,),
    ).fetchall()
    return (rows[0]["id"], {row["description"]: row["max_points"] for row in rows}) if rows else (None, None)


def create_draft_version(connection, preview_id, teacher_id, scope, payload):
    draft_id = payload.get("draft_id", preview_id)
    if draft_id == preview_id:
        connection.execute(
            "INSERT INTO drafts (id, author_id, course_id, group_id, kind) VALUES (%s, %s, %s, %s, %s)",
            (draft_id, teacher_id, scope.course_id, scope.group_id, payload["kind"]),
        )
    connection.execute(
        "INSERT INTO draft_versions (id, draft_id, version, content) VALUES (%s, %s, %s, %s)",
        (preview_id, draft_id, payload.get("draft_version", 1), Json(payload)),
    )
    if chunks := payload.get("evidence_chunk_ids"):
        connection.execute(
            """INSERT INTO draft_sources (draft_version_id, chunk_id)
               SELECT %s, c.id FROM chunks c
               JOIN document_versions v ON c.document_version_id = v.id
               JOIN documents d ON d.id = v.document_id
               WHERE c.id = ANY(%s::bigint[]) AND d.course_id = %s
                 AND (d.group_id IS NULL OR d.group_id = %s)""",
            (preview_id, chunks, scope.course_id, scope.group_id),
        )
    return preview_id


def save_submission(connection, assignment_id, reference, body):
    row = connection.execute(
        """INSERT INTO submissions (assignment_id, external_ref, body) VALUES (%s, %s, %s)
           ON CONFLICT (assignment_id, external_ref) DO NOTHING RETURNING id""",
        (assignment_id, reference, body),
    ).fetchone()
    if row is None:
        row = connection.execute(
            "SELECT id, body FROM submissions WHERE assignment_id = %s AND external_ref = %s",
            (assignment_id, reference),
        ).fetchone()
        if body is not None and row["body"] != body:
            raise Conflict("Этот идентификатор уже связан с другой работой")
    return row["id"]


def save_review(connection, approval_id, teacher_id, payload):
    rubric_version_id = payload["_rubric_version_id"]
    connection.execute(
        "INSERT INTO reviews (id, submission_id, reviewer_id) VALUES (%s, %s, %s)",
        (approval_id, payload["_submission_id"], teacher_id),
    )
    version_id = connection.execute(
        "INSERT INTO review_versions (review_id, rubric_version_id, version) VALUES (%s, %s, 1) RETURNING id",
        (approval_id, rubric_version_id),
    ).fetchone()["id"]
    criteria = connection.execute(
        "SELECT id, description FROM rubric_criteria WHERE rubric_version_id = %s", (rubric_version_id,),
    ).fetchall()
    with connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO criterion_scores (review_version_id, rubric_criterion_id, points, feedback)
               VALUES (%s, %s, %s, %s)""",
            [(version_id, row["id"], payload["criteria"][row["description"]]["points"],
              payload["criteria"][row["description"]]["feedback"]) for row in criteria],
        )
    connection.execute(
        "INSERT INTO grades (review_version_id, points, max_points) VALUES (%s, %s, %s)",
        (version_id, payload["points"], payload["max_points"]),
    )


def grant_course(connection, teacher_id, course_id, group_id, group_name):
    connection.execute("INSERT INTO groups (id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (group_id, group_name))
    connection.execute(
        "INSERT INTO course_offerings (course_id, group_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (course_id, group_id),
    )
    connection.execute(
        "INSERT INTO course_access (user_id, course_id, group_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (teacher_id, course_id, group_id),
    )
