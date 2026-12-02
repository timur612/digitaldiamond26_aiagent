import os
from functools import lru_cache
from math import isfinite
from threading import RLock
from uuid import uuid5

from ..ingestion.structure import approximate_tokens

MODEL_ID = "ai-sage/Giga-Embeddings-instruct-480M-0826"
MODEL_REVISION = "1763d603adac8057bd6482a708001b0ed2e0a903"
BGE_ID = "BAAI/bge-reranker-v2-m3"
BGE_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
DIMENSIONS = 1024
MAX_TOKENS = 512
INSTRUCTION = "Given a query, retrieve relevant passages"
MODEL_LOCK = RLock()


class IndexUnavailable(RuntimeError):
    pass


def enabled():
    return bool(os.getenv("LECTRA_QDRANT_URL"))


@lru_cache(maxsize=1)
def tokenizer():
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(MODEL_ID, revision=MODEL_REVISION)


def token_count(text):
    if not enabled():
        return approximate_tokens(text)
    with MODEL_LOCK:
        return len(tokenizer().encode(text, add_special_tokens=False, verbose=False))


def device():
    import torch

    return os.getenv("LECTRA_RAG_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")


@lru_cache(maxsize=1)
def encoder():
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(MODEL_ID, revision=MODEL_REVISION, device=device(), trust_remote_code=True)
    model.max_seq_length = MAX_TOKENS
    return model


@lru_cache(maxsize=1)
def cross_encoder():
    from sentence_transformers import CrossEncoder
    from torch.nn import Identity

    return CrossEncoder(BGE_ID, revision=BGE_REVISION, device=device(), max_length=1024, activation_fn=Identity())


def preload_models() -> None:
    with MODEL_LOCK:
        tokenizer()
        encoder()
        cross_encoder()


def encode(texts):
    with MODEL_LOCK:
        vectors = encoder().encode(texts, batch_size=16, normalize_embeddings=True, show_progress_bar=False)
    return vectors.tolist()


def rerank(query, candidates):
    if not candidates:
        return []
    with MODEL_LOCK:
        scores = cross_encoder().predict(
            [(query, row["fragment"]) for row in candidates], batch_size=8, show_progress_bar=False,
        )
    ranked = [dict(row, score=float(score)) for row, score in zip(candidates, scores, strict=True)]
    if any(not isfinite(row["score"]) for row in ranked):
        raise ValueError("The reranker produced a non-finite score")
    return sorted(ranked, key=lambda row: -row["score"])


@lru_cache(maxsize=4)
def qdrant_client(url, api_key):
    from qdrant_client import QdrantClient

    return QdrantClient(url=url, api_key=api_key, timeout=15)


class VectorIndex:
    def __init__(self, namespace):
        from qdrant_client import models
        from qdrant_client.http.exceptions import UnexpectedResponse

        self.models = models
        self.namespace = namespace
        self.client = qdrant_client(os.environ["LECTRA_QDRANT_URL"], os.getenv("LECTRA_QDRANT_API_KEY"))
        self.collection = os.getenv("LECTRA_QDRANT_COLLECTION", f"lectra_giga_{MODEL_REVISION[:8]}_v1")
        if not self.client.collection_exists(self.collection):
            try:
                self.client.create_collection(self.collection, vectors_config={
                    "dense": models.VectorParams(size=DIMENSIONS, distance=models.Distance.COSINE),
                })
            except UnexpectedResponse:
                if not self.client.collection_exists(self.collection):
                    raise
        info = self.client.get_collection(self.collection)
        vectors = info.config.params.vectors
        dense = vectors.get("dense") if isinstance(vectors, dict) else None
        if not dense or dense.size != DIMENSIONS or dense.distance != models.Distance.COSINE:
            raise ValueError(f"Incompatible vector configuration: {self.collection}")
        for field, schema in (("namespace", models.PayloadSchemaType.KEYWORD),
                              ("version", models.PayloadSchemaType.INTEGER)):
            if field not in info.payload_schema:
                self.client.create_payload_index(self.collection, field, schema, wait=True)

    def point_id(self, key):
        return str(uuid5(self.namespace, key))

    def sync(self, connection, versions):
        """Publish the per-version marker only after Qdrant has committed every child."""
        for start in range(0, len(versions), 128):
            batch = versions[start:start + 128]
            markers = {version: self.point_id(f"version:{version}") for version in batch}
            existing = self.client.retrieve(
                self.collection, ids=list(markers.values()), with_payload=False, with_vectors=False,
            )
            ready = {point.id for point in existing}
            for version, marker in markers.items():
                if marker in ready:
                    continue
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, content FROM chunks WHERE document_version_id = %s ORDER BY ordinal", (version,),
                    )
                    while rows := cursor.fetchmany(32):
                        vectors = encode([row["content"] for row in rows])
                        points = [
                            self.models.PointStruct(
                                id=self.point_id(f"chunk:{row['id']}"), vector={"dense": vector},
                                payload={"chunk_id": row["id"], "version": version, "namespace": str(self.namespace)},
                            )
                            for row, vector in zip(rows, vectors, strict=True)
                        ]
                        self.client.upsert(self.collection, points=points, wait=True)
                self.client.upsert(self.collection, points=[
                    self.models.PointStruct(id=marker, vector={}, payload={"namespace": str(self.namespace)}),
                ], wait=True)

    def search(self, query, versions, limit):
        filter_ = self.models.Filter(must=[
            self.models.FieldCondition(key="namespace", match=self.models.MatchValue(value=str(self.namespace))),
            self.models.FieldCondition(key="version", match=self.models.MatchAny(any=versions)),
        ])
        vector, = encode([f"Instruct: {INSTRUCTION}\nQuery: {query}"])
        points = self.client.query_points(
            self.collection, query=vector, using="dense", query_filter=filter_,
            with_payload=["chunk_id"], limit=limit,
        ).points
        return [point.payload["chunk_id"] for point in points]
