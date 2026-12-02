import os
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from app.backend.db.database import Database
from app.main import create_app


class RagStartupTests(unittest.TestCase):
    def test_loads_only_the_active_rag_profile_before_workers(self):
        for dsn, qdrant, semantic_model, expected in (
            ("postgresql://test", "http://qdrant", "legacy", ["hybrid", "worker", "worker"]),
            ("postgresql://test", "", "legacy", ["legacy", "worker"]),
            ("postgresql://test", "", "", ["worker"]),
            (None, "http://qdrant", "legacy", ["worker"]),
        ):
            with self.subTest(dsn=dsn, qdrant=qdrant, semantic_model=semantic_model):
                calls = []
                db = Mock(spec=Database, dsn=dsn)
                worker = Mock()
                worker.start.side_effect = lambda: calls.append("worker")
                with patch.dict(os.environ, {"LECTRA_QDRANT_URL": qdrant, "LECTRA_SEMANTIC_MODEL": semantic_model}), patch(
                    "app.main.load_dotenv",
                ), patch("app.main.conversation_checkpointer", return_value=nullcontext()), patch(
                    "app.main.Thread", return_value=worker,
                ), patch("app.main.vector_index.preload_models", side_effect=lambda: calls.append("hybrid")), patch(
                    "app.main.embeddings.encoder", side_effect=calls.append,
                ):
                    with TestClient(create_app(db)) as client:
                        self.assertEqual(calls, expected)
                        self.assertEqual(client.get("/openapi.json").status_code, 200)
