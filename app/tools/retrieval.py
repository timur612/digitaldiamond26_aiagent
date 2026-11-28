import hashlib
import math
import re
import sqlite3
import struct
from collections import Counter

from ..db import Database, require_scope
from ..model import Retrieval

VECTOR = struct.Struct("<512f")
MIN_SCORE = 0.24


def embed(value: str) -> bytes:
    tokens = re.findall(r"[^\W_]+", value.casefold().replace("ё", "е"))
    features = Counter(f"word:{token}" for token in tokens)
    for token in tokens:
        features.update(f"gram:{token[i:i + 3]}" for i in range(len(token) - 2))
    vector = [0.0] * 512
    for feature, count in sorted(features.items()):
        digest = hashlib.blake2b(feature.encode(), digest_size=4).digest()
        bucket = int.from_bytes(digest, "little") % len(vector)
        weight = 2 if feature.startswith("word:") else 1
        vector[bucket] += math.sqrt(count) * weight * (1 if digest[-1] & 1 else -1)
    length = math.sqrt(sum(value * value for value in vector)) or 1
    return VECTOR.pack(*(value / length for value in vector))


def index_document(
    connection: sqlite3.Connection, *, document_id: str, course_id: str, group_id: str,
    kind: str, title: str, body: str, rubric: str | None = None, due_at: str | None = None,
):
    connection.execute(
        """INSERT INTO documents (id, course_id, group_id, kind, title, body, rubric, due_at, embedding)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (document_id, course_id, group_id, kind, title, body, rubric, due_at, embed(f"{title}\n{title}\n{body}")),
    )


def retrieval(db: Database, teacher_id: int, request: Retrieval):
    query = VECTOR.unpack(embed(request.query))

    def score(blob: bytes) -> float:
        return round(sum(a * b for a, b in zip(query, VECTOR.unpack(blob))), 6)

    with db.connect() as connection:
        require_scope(connection, teacher_id, request.scope)
        connection.create_function("similarity", 1, score, deterministic=True)
        rows = connection.execute(
            """WITH scoped AS MATERIALIZED (
                   SELECT id, kind, title, body, due_at, similarity(embedding) AS score
                   FROM documents
                   WHERE course_id = ? AND group_id = ? AND (? IS NULL OR kind = ?)
               )
               SELECT * FROM scoped WHERE score >= ? ORDER BY score DESC, id LIMIT ?""",
            (request.scope.course_id, request.scope.group_id, request.kind, request.kind, MIN_SCORE, request.limit),
        ).fetchall()
    return {"sources": [dict(row) for row in rows]}
