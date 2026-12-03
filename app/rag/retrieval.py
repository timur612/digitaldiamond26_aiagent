import re
from collections import defaultdict
from collections.abc import Iterable
from itertools import zip_longest

import psycopg
from psycopg.types.json import Jsonb

from app.observability import RAG_LATENCY

from .indexing import vector_index
from .indexing.embeddings import FEATURE_MODEL, feature_vector, semantic_model, semantic_vectors
from .ingestion.structure import ChunkGroup, Fragment


def insert_parent(connection, version_id, parent):
    row = connection.execute(
        """INSERT INTO chunk_parents (document_version_id, content, pages, headings, provenance)
           VALUES (%s, %s, %s, %s, %s) RETURNING id""",
        (version_id, parent.content, list(parent.pages), list(parent.headings), Jsonb(parent.provenance or {})),
    ).fetchone()
    return row["id"]


def insert_chunks(connection, version_id: int, title: str, fragments: Iterable[Fragment | ChunkGroup]):
    rows = []
    embeddings = []
    for group in fragments:
        parent_id = None
        parts = (group,)
        if isinstance(group, ChunkGroup):
            parent_id = insert_parent(connection, version_id, group.parent)
            parts = group.children
        for part in parts:
            context = part.with_title(title)
            row = connection.execute(
                """INSERT INTO chunks (document_version_id, ordinal, content, context, pages, headings, provenance, parent_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (version_id, len(rows), part.content, context, list(part.pages), list(part.headings),
                 Jsonb(part.provenance or {}), parent_id),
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


def backfill_parents(connection):
    """Keep existing citation IDs while linking adjacent legacy fragments."""
    versions = connection.execute(
        """SELECT v.id FROM current_document_versions latest
           JOIN document_versions v ON v.id = latest.id JOIN documents d ON d.id = v.document_id
           WHERE d.archived_at IS NULL AND EXISTS (
               SELECT 1 FROM chunks c WHERE c.document_version_id = v.id AND c.parent_id IS NULL
           ) ORDER BY v.id FOR UPDATE OF v""",
    ).fetchall()
    for version in versions:
        version_id = version["id"]
        rows = connection.execute(
            """SELECT id, ordinal, content, headings, pages, provenance FROM chunks
               WHERE document_version_id = %s AND parent_id IS NULL ORDER BY ordinal""",
            (version_id,),
        ).fetchall()
        groups = []
        size = 0
        for row in rows:
            length = len(row["content"]) + 2
            previous = groups[-1][-1] if groups else None
            if (previous is None or row["headings"] != previous["headings"]
                    or row["ordinal"] != previous["ordinal"] + 1 or size + length > 3600):
                groups.append([])
                size = 0
            groups[-1].append(row)
            size += length
        for group in groups:
            blocks = [block for row in group for block in row["provenance"].get("blocks", [])]
            parent = Fragment("\n\n".join(row["content"] for row in group),
                              tuple(sorted({page for row in group for page in row["pages"]})),
                              tuple(group[0]["headings"]), {"blocks": blocks})
            parent_id = insert_parent(connection, version_id, parent)
            connection.execute("UPDATE chunks SET parent_id = %s WHERE id = ANY(%s)",
                               (parent_id, [row["id"] for row in group]))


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
    c.id AS chunk_id, d.id AS document_id, d.course_id, d.group_id,
    coalesce(v.structured->'manifest'->>'path', d.relative_path) AS relative_path,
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


def legacy_search(connection, course, query, limit, *, group, kind):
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


CANDIDATE_K = 50
BRANCH_K = 100


def active_versions(connection, course=None, group=None, kind=None, *, cutoff=None, start_time=None):
    rows = connection.execute(
        """SELECT v.id
           FROM current_document_versions v JOIN documents d ON d.id = v.document_id
           LEFT JOIN lessons l ON l.id = d.lesson_id AND l.course_id = d.course_id AND l.group_id = d.group_id
           WHERE d.archived_at IS NULL
             AND (%(course)s::text IS NULL OR d.course_id = %(course)s)
             AND (%(course)s::text IS NULL OR d.group_id IS NULL OR d.group_id = %(group)s::text)
             AND (%(kind)s::text IS NULL OR d.kind = %(kind)s)
             AND (%(cutoff)s::date IS NULL OR (
                   coalesce(l.day, d.taught_on) <= %(cutoff)s
                   AND (l.day IS DISTINCT FROM %(cutoff)s OR %(start)s::time IS NULL OR l.start_time <= %(start)s)
             ))
           ORDER BY v.id""",
        {"course": course, "group": group, "kind": kind, "cutoff": cutoff, "start": start_time},
    ).fetchall()
    return [row["id"] for row in rows]


def bm25_batch(connection, versions, queries, limit):
    rows = connection.execute(
        """WITH branches AS MATERIALIZED (
               SELECT branch.position, terms.tsq,
                      tsvector_to_array(to_tsvector('pg_catalog.russian', branch.query)) AS words
               FROM unnest(%(queries)s::text[]) WITH ORDINALITY AS branch(query, position)
               CROSS JOIN LATERAL (
                   SELECT to_tsquery('pg_catalog.russian', coalesce(string_agg(quote_literal(m[1]), ' | '), '')) AS tsq
                   FROM regexp_matches(branch.query, %(token_pattern)s, 'g') AS m
               ) AS terms
           ), corpus AS (
               SELECT count(*) AS n, greatest(avg(search_length), 1) AS avg_len FROM chunks
               WHERE document_version_id = ANY(%(versions)s)
           ), frequencies AS (
               SELECT q.position, c.id, c.search_length, term.lexeme, cardinality(term.positions) AS tf,
                      count(*) OVER (PARTITION BY q.position, term.lexeme) AS df
               FROM branches q JOIN chunks c ON c.fts_ru @@ q.tsq
               CROSS JOIN LATERAL unnest(c.fts_ru) AS term
               WHERE c.document_version_id = ANY(%(versions)s) AND term.lexeme = ANY(q.words)
           ), scores AS (
               SELECT position, id, sum(ln(1 + (n - df + 0.5) / (df + 0.5))
                      * (tf * 2.5) / (tf + 1.5 * (0.25 + 0.75 * search_length / avg_len))) AS score
               FROM frequencies CROSS JOIN corpus
               GROUP BY position, id
           ), ranks AS (
               SELECT position, id AS chunk_id,
                      row_number() OVER (PARTITION BY position ORDER BY score DESC, id) AS rank
               FROM scores
           )
           SELECT position, chunk_id FROM ranks
           WHERE rank <= %(limit)s ORDER BY position, rank""",
        {"versions": versions, "queries": list(queries), "limit": limit, "token_pattern": "[[:alnum:]]+"},
    ).fetchall()
    rankings = [[] for _ in queries]
    for row in rows:
        rankings[row["position"] - 1].append({"chunk_id": row["chunk_id"]})
    return rankings


def vector_index_for(connection):
    namespace = connection.execute("SELECT id FROM rag_index_namespace").fetchone()["id"]
    try:
        return vector_index.VectorIndex(namespace)
    except Exception as exc:
        raise vector_index.IndexUnavailable("Поиск по материалам курса временно недоступен.") from exc


def candidate_rows(connection, versions, rankings):
    ids_by_rank = [[row["chunk_id"] for row in ranking] for ranking in rankings]
    ids = list(dict.fromkeys(chunk_id for ranking in ids_by_rank for chunk_id in ranking))
    if not ids:
        return [[] for _ in rankings]
    rows = connection.execute(
        """SELECT c.id AS chunk_id, c.content AS fragment
           FROM chunks c WHERE c.id = ANY(%s) AND c.document_version_id = ANY(%s)""",
        (ids, versions),
    ).fetchall()
    by_id = {row["chunk_id"]: row for row in rows}
    return [[by_id[chunk_id] for chunk_id in ranking if chunk_id in by_id] for ranking in ids_by_rank]


def expand_parents(connection, versions, ranking, limit):
    rows = connection.execute(
        f"""SELECT {SOURCE_FIELDS}, p.id AS parent_id, p.content AS parent_content
            {ACTIVE_FROM} LEFT JOIN chunk_parents p ON p.id = c.parent_id AND p.document_version_id = v.id
            WHERE c.id = ANY(%s) AND v.id = ANY(%s) AND d.archived_at IS NULL""",
        ([row["chunk_id"] for row in ranking], versions),
    ).fetchall()
    by_id = {row["chunk_id"]: row for row in rows}
    results = {}
    for hit in ranking:
        if not (row := by_id.get(hit["chunk_id"])):
            continue
        parent_content = row.pop("parent_content")
        parent_id = row.pop("parent_id")
        item = source(dict(row, score=hit["score"]))
        if parent_id is not None:
            item["parent_id"] = parent_id
            item["parent_context"] = parent_content
        key = parent_id if parent_id is not None and row["kind"] != "assignment" else item["id"]
        results.setdefault(key, item)
        if len(results) == limit:
            break
    return list(results.values())


def search(connection, course: str, query: str, limit: int, *, group=None, kind=None,
           strategy="direct", queries=(), cutoff=None, start_time=None):
    if not vector_index.enabled():
        return legacy_search(connection, course, query, limit, group=group, kind=kind)
    with RAG_LATENCY.labels("active_versions").time():
        versions = active_versions(connection, course, group, kind, cutoff=cutoff, start_time=start_time)
    if not versions:
        return []
    with RAG_LATENCY.labels("index_setup").time():
        index = vector_index_for(connection)
    try:
        with RAG_LATENCY.labels("index_sync").time():
            index.sync(connection, versions)
    except psycopg.Error:
        raise
    except Exception as exc:
        raise vector_index.IndexUnavailable("Поиск по материалам курса временно недоступен.") from exc

    if strategy == "decompose":
        texts = (*queries, query)
    elif strategy == "rewrite":
        texts = (query, queries[0])
    else:
        texts = (query,)
    with RAG_LATENCY.labels("bm25").time():
        lexical = bm25_batch(connection, versions, texts, BRANCH_K)
    try:
        dense = index.search_batch(texts, versions, BRANCH_K)
        hybrid = [
            rrf([[{"chunk_id": chunk_id} for chunk_id in chunk_ids], hits])[:CANDIDATE_K]
            for chunk_ids, hits in zip(dense, lexical, strict=True)
        ]
    except Exception as exc:
        raise vector_index.IndexUnavailable("Поиск по материалам курса временно недоступен.") from exc
    if strategy == "rewrite":
        texts = (query,)
        hybrid = [rrf(hybrid)[:CANDIDATE_K]]
    with RAG_LATENCY.labels("candidate_rows").time():
        candidates = candidate_rows(connection, versions, hybrid)
    try:
        with RAG_LATENCY.labels("rerank").time():
            rankings = vector_index.rerank_batch(list(zip(texts, candidates, strict=True)))
    except Exception as exc:
        raise vector_index.IndexUnavailable("Поиск по материалам курса временно недоступен.") from exc

    if strategy == "decompose":
        merged = {}
        for hits in zip_longest(*rankings):
            for hit in hits:
                if hit is not None:
                    merged.setdefault(hit["chunk_id"], hit)
        ranking = list(merged.values())
    else:
        ranking, = rankings
    with RAG_LATENCY.labels("parent_context").time():
        return expand_parents(connection, versions, ranking, limit)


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
