import re
from collections import defaultdict
from collections.abc import Iterable

from psycopg.types.json import Jsonb

from .embeddings import FEATURE_MODEL, feature_vector, semantic_model, semantic_vectors
from .structure import Fragment


def insert_chunks(connection, version_id: int, title: str, fragments: Iterable[Fragment]):
    rows = []
    embeddings = []
    for ordinal, part in enumerate(fragments):
        context = part.with_title(title)
        row = connection.execute(
            """INSERT INTO chunks (document_version_id, ordinal, content, context, pages, headings, provenance)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (version_id, ordinal, part.content, context, list(part.pages), list(part.headings),
             Jsonb(part.provenance or {})),
        ).fetchone()
        rows.append((row["id"], context))
        vector = feature_vector(context)
        embeddings.append((row["id"], FEATURE_MODEL, len(vector), vector))
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO embeddings (chunk_id, model, dimensions, embedding) VALUES (%s, %s, %s, %s)",
            embeddings,
        )
    return rows


def insert_semantic(connection, model: str, rows: list[tuple[int, str]]):
    if not rows:
        return
    vectors = semantic_vectors(model, [context for _, context in rows])
    values = [(chunk_id, model, len(vector), vector)
              for (chunk_id, _), vector in zip(rows, vectors, strict=True)]
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO embeddings (chunk_id, model, dimensions, embedding)
               VALUES (%s, %s, %s, %s) ON CONFLICT (chunk_id, model) DO NOTHING""",
            values,
        )


SOURCE_FIELDS = """
    c.id AS chunk_id, d.id AS document_id, d.course_id, d.group_id, d.relative_path,
    d.kind, d.title, c.pages, c.headings, v.version AS document_version,
    CASE WHEN d.kind = 'assignment' THEN v.body ELSE c.content END AS body,
    c.content AS fragment, a.due_at, f.format
"""
SOURCE_JOINS = """
    JOIN documents d ON d.id = v.document_id
    JOIN chunks c ON c.document_version_id = v.id
    LEFT JOIN assignments a ON a.id = d.id
    LEFT JOIN files f ON f.id = v.file_id
"""
ACTIVE_FROM = f"FROM current_document_versions v {SOURCE_JOINS}"
SCOPE = """
    WHERE d.course_id = %(course)s AND d.archived_at IS NULL
      AND (d.group_id IS NULL OR d.group_id = %(group)s::text)
      AND (%(kind)s::text IS NULL OR d.kind = %(kind)s)
"""


def source(row: dict):
    result = {key: value for key, value in row.items() if key not in {"rank", "similarity"}}
    if row["fragment"] == row["body"]:
        del result["fragment"]
    result["citation_id"] = f"chunk-{row['chunk_id']}"
    result["id"] = row["document_id"] if row["kind"] == "assignment" else result["citation_id"]
    result["due_at"] = row["due_at"].isoformat() if row["due_at"] else None
    return result


def rrf(rankings):
    scores = defaultdict(float)
    records = {}
    for ranking in rankings:
        for rank, row in enumerate(ranking, 1):
            records[row["chunk_id"]] = row
            scores[row["chunk_id"]] += 1 / (60 + rank)
    return [dict(records[key], score=round(scores[key], 6))
            for key in sorted(scores, key=lambda key: (-scores[key], key))]


def vector_search(connection, params, model, vector, threshold):
    return connection.execute(
        f"""SELECT * FROM (
                SELECT {SOURCE_FIELDS}, (
                    SELECT sum(q::double precision * e) FROM unnest(b.embedding, %(vector)s::real[]) x(e, q)
                ) AS similarity
                {ACTIVE_FROM}
                JOIN embeddings b ON b.chunk_id = c.id AND b.model = %(model)s
                {SCOPE} AND b.dimensions = %(dimensions)s
            ) ranked WHERE similarity >= %(threshold)s
            ORDER BY similarity DESC, chunk_id LIMIT %(pool)s""",
        dict(params, model=model, vector=vector, dimensions=len(vector), threshold=threshold),
    ).fetchall()


def search(connection, course: str, query: str, limit: int, *, group: str | None = None, kind: str | None = None):
    params = {"course": course, "group": group, "kind": kind, "pool": max(30, limit * 4), "query": query}
    lexical = connection.execute(
        f"""WITH words AS (
                SELECT websearch_to_tsquery('pg_catalog.russian', %(query)s) AS ru,
                       websearch_to_tsquery('pg_catalog.english', %(query)s) AS en
            )
            SELECT {SOURCE_FIELDS},
                   greatest(ts_rank_cd(c.fts_ru, q.ru), ts_rank_cd(c.fts_en, q.en)) AS rank
            {ACTIVE_FROM} CROSS JOIN words q
            {SCOPE} AND (c.fts_ru @@ q.ru OR c.fts_en @@ q.en)
            ORDER BY rank DESC, c.id LIMIT %(pool)s""",
        params,
    ).fetchall()
    rankings = [lexical, vector_search(connection, params, FEATURE_MODEL, feature_vector(query), 0.16)]
    model = semantic_model()
    if model and connection.execute(
        f"""SELECT 1 {ACTIVE_FROM} {SCOPE}
            AND EXISTS (SELECT 1 FROM embeddings b WHERE b.chunk_id = c.id AND b.model = %(model)s)
            LIMIT 1""",
        dict(params, model=model),
    ).fetchone():
        vector = next(semantic_vectors(model, [query], query=True))
        rankings.append(vector_search(connection, params, model, vector, 0.35))
    results = {}
    for row in rrf(rankings):
        item = source(row)
        results.setdefault(item["id"], item)
        if len(results) == limit:
            break
    return list(results.values())


def get_source(connection, teacher_id: int, source_id: str):
    match = re.fullmatch(r"chunk-([0-9]{1,19})", source_id)
    if match:
        key = int(match[1])
        if not 0 < key < 2**63:
            return None
        version_table, condition = "document_versions", "c.id = %s"
    else:
        version_table, condition, key = "current_document_versions", "d.id = %s", source_id
    row = connection.execute(
        f"""SELECT {SOURCE_FIELDS}, v.id = latest.id AS is_current
            FROM {version_table} v {SOURCE_JOINS}
            JOIN current_document_versions latest ON latest.document_id = d.id
            WHERE {condition} AND d.archived_at IS NULL AND EXISTS (
                SELECT 1 FROM course_access ca
                WHERE ca.user_id = %s AND ca.course_id = d.course_id
                  AND (d.group_id IS NULL OR ca.group_id = d.group_id)
            )
            ORDER BY c.ordinal LIMIT 1""",
        (key, teacher_id),
    ).fetchone()
    if row is None:
        return None
    result = source(row)
    if match:
        result["body"] = row["fragment"]
        result.pop("fragment", None)
    if not result["is_current"]:
        result["due_at"] = None
    return result
