import hashlib
import math
import os
import re
import struct
from collections import Counter
from functools import lru_cache

from app import DATA_DIR

FEATURE_MODEL = "word-trigram-hash-v1"
VECTOR = struct.Struct("<512f")


def feature_vector(value: str) -> list[float]:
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
    return [value / length for value in vector]


def embed(value: str) -> bytes:
    return VECTOR.pack(*feature_vector(value))


def semantic_model() -> str | None:
    return os.getenv("LECTRA_SEMANTIC_MODEL") or None


@lru_cache(maxsize=1)
def encoder(model: str):
    from fastembed import TextEmbedding

    return TextEmbedding(
        model_name=model, cache_dir=str(DATA_DIR / "storage" / "models"), threads=4,
    )


def semantic_vectors(model: str, texts: list[str], *, query: bool = False):
    embedding_model = encoder(model)
    encode = embedding_model.query_embed if query else embedding_model.passage_embed
    for vector in encode(texts, batch_size=16):
        values = vector.tolist()
        norm = math.sqrt(sum(value * value for value in values))
        if not norm or not math.isfinite(norm):
            raise ValueError(f"Invalid embedding produced by {model}")
        yield [value / norm for value in values]
