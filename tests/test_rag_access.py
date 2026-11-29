import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.api.http import create_app
from app.auth import hash_password
from app.db import Database
from app.model import Scope
from app.postgres import grant_course, index_document
from app.tools.retrieval import set_rag_reader
from data.pipeline import Engine, ingest_one
from data.postgres import connect


class ScriptedModel:
    def converse(self, messages, tools, config):
        if isinstance(messages[-1], HumanMessage):
            self.history = [json.loads(message.content) for message in messages if isinstance(message, ToolMessage)]
            return AIMessage(content="", tool_calls=[{"name": self.name, "args": self.args, "id": uuid4().hex}])
        result = json.loads(messages[-1].content)
        return AIMessage(content=result.get("question", result.get("error", "Материалы найдены.")))


class RagAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.getenv("LECTRA_TEST_DATABASE_URL")
        if not dsn:
            raise unittest.SkipTest("Set LECTRA_TEST_DATABASE_URL to run the PostgreSQL integration tests")
        schema_name = f"rag_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with connect(dsn) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        cls.addClassCleanup(cls.drop_schema, dsn, schema)
        cls.enterClassContext(patch.dict(os.environ, {
            "LECTRA_DATABASE_URL": make_conninfo(dsn, options=f"-c search_path={schema_name}"),
            "LECTRA_SEMANTIC_MODEL": "",
        }))
        os.environ.pop("LECTRA_DB_PATH", None)

        cls.db = Database()
        cls.model = ScriptedModel()
        cls.client = cls.enterClassContext(TestClient(create_app(cls.db, lambda: cls.model)))
        with TemporaryDirectory() as root:
            path = Path(root) / "shared.md"
            path.write_text("# scopeprobe\n\nОбщий материал курса.", encoding="utf-8")
            with connect(cls.db.dsn, autocommit=True) as connection:
                ingest_one(connection, Engine(), "db", path.name, path, Path(root) / "archive")

        with cls.db.connect(write=True) as connection:
            password_hash = hash_password("integration-test-password")
            cls.alina, cls.boris = [connection.execute(
                "INSERT INTO users (username, password_hash) VALUES (%s, %s) RETURNING id", (name, password_hash),
            ).fetchone()["id"] for name in ("alina", "boris")]
            grant_course(connection, cls.alina, "db", "g1", "ГР-1")
            grant_course(connection, cls.alina, "db", "g2", "ГР-2")
            grant_course(connection, cls.boris, "db", "g2", "ГР-2")
            connection.execute("INSERT INTO courses VALUES ('algo', 'Алгоритмы')")
            grant_course(connection, cls.alina, "algo", "g1", "ГР-1")
            for doc_id, course_id, group_id in (("p1", "db", "g1"), ("p2", "db", "g2"), ("p3", "algo", "g1")):
                index_document(connection, doc_id, course_id, group_id, "assignment", "scopeprobe",
                               f"Задание {doc_id}.", '{"Решение": 2}', None)
            cls.shared_id = connection.execute(
                """SELECT 'chunk-' || c.id AS id FROM chunks c JOIN document_versions v ON v.id = c.document_version_id
                   JOIN documents d ON d.id = v.document_id WHERE d.group_id IS NULL""",
            ).fetchone()["id"]

        cls.alina_headers = cls.login("alina")
        cls.boris_headers = cls.login("boris")

    @staticmethod
    def drop_schema(dsn, schema):
        with connect(dsn) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))

    @classmethod
    def login(cls, name):
        response = cls.client.post("/auth/login", json={"username": name, "password": "integration-test-password"})
        response.raise_for_status()
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def search(self, headers, group_id):
        return self.client.post("/agent", headers=headers, json={
            "action": "retrieval", "scope": {"course_id": "db", "group_id": group_id}, "query": "scopeprobe",
        })

    def thread(self, headers):
        return self.client.post("/conversations", headers=headers).raise_for_status().json()["thread_id"]

    def turn(self, headers, thread_id, name, text="Поиск материалов", **args):
        self.model.name, self.model.args = name, args
        return self.client.post(f"/conversations/{thread_id}/turns", headers=headers, json={"text": text})

    def test_action_search_filters_scope_and_requires_grant(self):
        for headers, group, expected in ((self.alina_headers, "g1", "p1"), (self.boris_headers, "g2", "p2")):
            response = self.search(headers, group).raise_for_status()
            self.assertCountEqual([row["id"] for row in response.json()["sources"]], [self.shared_id, expected])
        self.assertEqual(self.search(self.boris_headers, "g1").status_code, 403)

    def test_dialog_search_and_source_follow_the_active_scope(self):
        headers = self.alina_headers
        thread = self.thread(headers)
        found = self.turn(headers, thread, "search_course", course_id="db", group="ГР-1", query="scopeprobe")
        sources = found.raise_for_status().json()["result"]["sources"]
        self.assertCountEqual([row["id"] for row in sources], [self.shared_id, "p1"])
        self.assertEqual(next(row["rubric"] for row in sources if row["id"] == "p1"), '{"Решение": 2}')

        opened = self.turn(headers, thread, "get_source", source_id=self.shared_id).raise_for_status().json()
        self.assertEqual(opened["result"]["sources"][0]["format"], ".md")
        for source_id in ("p2", "p3"):
            blocked = self.turn(headers, thread, "get_source", source_id=source_id).raise_for_status().json()
            self.assertEqual(blocked["answer"], "Источник не найден")
            self.assertNotIn("result", blocked)

        unscoped = self.turn(headers, self.thread(headers), "get_source", source_id="p2").raise_for_status().json()
        self.assertEqual(unscoped["result"]["sources"][0]["id"], "p2")
        blocked = self.turn(self.boris_headers, self.thread(self.boris_headers), "get_source", source_id="p1")
        self.assertEqual(blocked.raise_for_status().json()["answer"], "Источник не найден")

    def test_rls_filters_raw_reads_and_denies_without_teacher_context(self):
        with self.db.connect() as connection:
            connection.execute("SET LOCAL ROLE lectra_rag_reader")
            self.assertEqual(connection.execute("SELECT count(*) AS n FROM current_document_versions").fetchone()["n"], 0)
        with self.db.connect() as connection:
            set_rag_reader(connection, self.alina, Scope(course_id="db", group_id="g2"))
            self.assertEqual(connection.execute("SELECT count(*) AS n FROM current_document_versions").fetchone()["n"], 2)
            self.assertEqual(connection.execute("SELECT count(*) AS n FROM embeddings").fetchone()["n"], 2)
            self.assertEqual(connection.execute("SELECT assignment_id FROM rubric_versions").fetchall(), [{"assignment_id": "p2"}])

    def test_revoked_grant_removes_sources_and_dialog_history(self):
        headers = self.boris_headers
        thread = self.thread(headers)
        opened = self.turn(headers, thread, "get_source", source_id=self.shared_id).raise_for_status().json()
        self.assertEqual(opened["result"]["sources"][0]["id"], self.shared_id)
        with self.db.connect(write=True) as connection:
            connection.execute("DELETE FROM course_access WHERE user_id = %s", (self.boris,))
        try:
            self.assertEqual(self.search(headers, "g2").status_code, 403)
            blocked = self.turn(headers, thread, "get_source", source_id=self.shared_id).raise_for_status().json()
            self.assertEqual(blocked["answer"], "Источник не найден")
            self.assertEqual(self.model.history, [])
        finally:
            with self.db.connect(write=True) as connection:
                grant_course(connection, self.boris, "db", "g2", "ГР-2")
