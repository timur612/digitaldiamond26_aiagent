import io
import json
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import OperationalError
from pptx import Presentation

from app.api.http import create_app
from app.agent.gateway import ModelOutputError
from app.agent.query_planner import QueryPlan
from app.auth import hash_password
from app.db import Database
from app.model import Scope, SlideDeck
from app.postgres import grant_course, index_document
from app.tools.retrieval import set_rag_reader
from app.tools.review import Scores
from data.pipeline import Engine, ingest_one
from data.postgres import connect
from data.rag import insert_chunks
from data.structure import Block, ChunkGroup, Fragment, chunk_groups


class ScriptedModel:
    native_schema = True

    def generate(self, instructions, data):
        return "Материал для проверки."

    def converse(self, messages, tools, config):
        self.tool_sets.append({tool.name for tool in tools})
        if isinstance(messages[-1], HumanMessage):
            self.history = [json.loads(message.content) for message in messages if isinstance(message, ToolMessage)]
        if call := next(self.pending, None):
            name, args = call
            return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": uuid4().hex}])
        result = json.loads(messages[-1].content) if isinstance(messages[-1], ToolMessage) else {}
        return AIMessage(content=self.answer or result.get("question", result.get("error", "Материалы найдены.")))

    def generate_structured(self, schema, instructions, data, **kwargs):
        if schema is QueryPlan:
            self.planner_data = json.loads(data)
            return QueryPlan(strategy="direct", queries=[], restrict_to_covered=False)
        self.draft_data = json.loads(data)
        if schema is SlideDeck:
            return schema(slides=[{"title": "Разбор JOIN", "body": "Пример SQL и выводы."}])
        if schema is Scores:
            return schema(criteria=[
                {"number": criterion["number"], "points": criterion["max_points"], "feedback": "Решение представлено."}
                for criterion in self.draft_data["rubric"]
            ])
        return schema(goals="Учебная цель.", opening="Введение.", explanation="Объяснение.", practice="Упражнение.",
                      summary="Итоги.", homework="Самостоятельная практика.")


class ChunkingTests(unittest.TestCase):
    def test_long_prose_overlap_and_atomic_rows_stay_inside_their_parent(self):
        sentences = [" ".join([f"Word{number}"] * 220) + "." for number in range(3)]
        prose = " ".join(sentences)
        groups = list(chunk_groups(
            [Block("Prose", "heading", 1), Block(prose, pages=(3,), locations=({"page": 3},)),
             Block("Table", "heading", 1), Block("A | 1", "table_row"), Block("B | 2", "table_row")],
            document_type="lecture", count=lambda value: len(value.split()),
        ))
        self.assertEqual(len(groups), 2)
        prose_group, table_group = groups
        self.assertEqual(prose_group.parent.content, prose)
        self.assertEqual(prose_group.parent.pages, (3,))
        self.assertEqual(prose_group.children[0].headings, ("Prose",))
        first, second = [child.provenance["blocks"][0] for child in prose_group.children[:2]]
        self.assertLess(second["char_start"], first["char_end"])
        self.assertEqual([child.content for child in table_group.children], ["A | 1", "B | 2"])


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
        artifact_storage = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, {
            "LECTRA_DATABASE_URL": make_conninfo(dsn, options=f"-c search_path={schema_name}"),
            "LECTRA_SEMANTIC_MODEL": "",
            "LECTRA_QDRANT_URL": "",
            "LECTRA_RAG_PLANNER_MODEL": "",
            "LECTRA_ARTIFACT_PATH": artifact_storage,
            "LECTRA_MATERIAL_PATH": str(Path(artifact_storage) / "originals"),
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
            connection.execute(
                """INSERT INTO lessons VALUES
                   ('lesson-one', 'db', 'g1', '2026-11-29', '09:00', '10:30', 'scopeprobe', 'practice', 'А-101'),
                   ('lesson-other', 'db', 'g1', '2026-12-03', '09:00', '10:30', 'Агрегации', 'practice', 'А-101'),
                   ('lesson-two', 'db', 'g2', '2026-11-29', '11:00', '12:30', 'scopeprobe', 'practice', 'А-103')"""
            )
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
        return self.scripted_turn(headers, thread_id, [(name, args)], text=text)

    def scripted_turn(self, headers, thread_id, calls, *, text="Поиск материалов", answer=None):
        self.model.pending, self.model.answer = iter(calls), answer
        self.model.tool_sets = []
        return self.client.post(f"/conversations/{thread_id}/turns", headers=headers, json={"text": text})

    def test_action_search_filters_scope_and_requires_grant(self):
        for headers, group, expected in ((self.alina_headers, "g1", "p1"), (self.boris_headers, "g2", "p2")):
            response = self.search(headers, group).raise_for_status()
            self.assertCountEqual([row["id"] for row in response.json()["sources"]], [self.shared_id, expected])
        self.assertEqual(self.search(self.boris_headers, "g1").status_code, 403)

    def test_material_upload_preserves_metadata_version_and_group_scope(self):
        data = {"course_id": "db", "group_id": "g1", "id": "UT-14", "title": "Условная энтропия",
                "type": "lecture_notes", "education_level": "master", "program_code": "01.03.02", "semester": 2,
                "language": "ru", "topic_tags": ["энтропия"], "seminar": 6, "taught_on": "2026-10-28"}

        def upload(filename, text):
            return self.client.post("/materials", headers=self.alina_headers, data={"metadata": json.dumps(data)},
                                    files={"file": (filename, text.encode())}).raise_for_status().json()

        first = upload("entropy.txt", "Формула условной энтропии для случайных величин.")
        second = upload("entropy-revised.txt", "Определение условной энтропии и численный пример.")
        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["manifest"]["program_code"], "01.03.02")
        self.assertEqual(second["manifest"]["source_family_id"], "UT-14")
        self.assertEqual(second["filename"], "entropy-revised.txt")
        self.assertEqual(second["taught_on"], "2026-10-28")
        self.assertEqual(self.client.get("/materials?course_id=db&group_id=g1", headers=self.boris_headers).status_code, 403)
        other_group = self.client.get("/materials?course_id=db&group_id=g2", headers=self.boris_headers).raise_for_status().json()
        self.assertNotIn(second["id"], {item["id"] for item in other_group["materials"]})
        original = self.client.get(f"/sources/{first['citation_id']}", headers=self.alina_headers).raise_for_status().json()
        self.assertIn("Формула", original["body"])
        self.assertEqual(original["relative_path"], "entropy.txt")

    def test_upload_indexes_qdrant_immediately_and_retries_after_failure(self):
        from qdrant_client import QdrantClient

        from app.material_index import index_material
        from data.rag import vector_index_for
        from data.structure import approximate_tokens

        client = QdrantClient(":memory:")
        self.addCleanup(client.close)
        metadata = {"course_id": "db", "group_id": "g1", "id": "vector-upload", "title": "Vector upload",
                    "type": "lecture_notes", "education_level": "master", "language": "en"}

        def upload(content):
            return self.client.post("/materials", headers=self.alina_headers, data={"metadata": json.dumps(metadata)},
                                    files={"file": ("vector.txt", content)}).raise_for_status().json()

        with patch.dict(os.environ, {"LECTRA_QDRANT_URL": "http://qdrant.test"}), \
                patch("data.vector_index.qdrant_client", return_value=client), \
                patch("data.vector_index.token_count", side_effect=approximate_tokens), \
                patch("data.vector_index.encode", side_effect=lambda inputs: [[1.0] + [0.0] * 1023 for _ in inputs]):
            first = upload(b"Version one includes a full sentence.")
            self.assertEqual(first["index_status"], "indexed")
            with patch("app.material_index.vector_index_for", side_effect=RuntimeError("Qdrant offline")), \
                    self.assertLogs("app.material_index", level="ERROR"):
                second = upload(b"Version two includes another sentence.")
            self.assertEqual(second["index_status"], "pending")
            with self.db.connect() as connection:
                index = vector_index_for(connection)
                chunks = connection.execute(
                    """SELECT c.id, c.parent_id, c.document_version_id FROM chunks c
                       JOIN document_versions v ON v.id = c.document_version_id
                       WHERE v.document_id = %s ORDER BY v.version""", (second["id"],),
                ).fetchall()
            self.assertEqual(len(chunks), 2)
            self.assertTrue(all(chunk["parent_id"] for chunk in chunks))
            first_point, second_point = (index.point_id(f"chunk:{chunk['id']}") for chunk in chunks)
            self.assertEqual(len(client.retrieve(index.collection, [first_point, second_point])), 1)
            self.assertTrue(index_material(self.db, chunks[1]["document_version_id"]))
            self.assertEqual(len(client.retrieve(index.collection, [first_point, second_point])), 2)
            catalog = self.client.get("/materials?course_id=db&group_id=g1", headers=self.alina_headers).raise_for_status().json()
            self.assertEqual(next(row for row in catalog["materials"] if row["id"] == second["id"])["index_status"], "indexed")

    def test_hybrid_expands_parent_and_filters_future_before_indexing(self):
        from qdrant_client import QdrantClient

        documents = (
            ("hybrid-covered", "g1", "2026-11-29"), ("hybrid-future", "g1", "2026-12-03"),
            ("hybrid-unknown", "g1", None), ("hybrid-other-group", "g2", "2026-11-29"),
        )

        def remove_test_documents():
            with self.db.connect(write=True) as connection:
                connection.execute("DELETE FROM documents WHERE id = ANY(%s)", ([item[0] for item in documents],))

        self.addCleanup(remove_test_documents)
        with self.db.connect(write=True) as connection:
            for doc_id, group, taught_on in documents:
                connection.execute(
                    """INSERT INTO documents (id, course_id, group_id, kind, title, taught_on)
                       VALUES (%s, 'db', %s, 'lecture', 'budgetmarker', %s)""", (doc_id, group, taught_on),
                )
                version = connection.execute(
                    """INSERT INTO document_versions (document_id, version, pipeline_revision, body)
                       VALUES (%s, 1, 'test', 'Полный раздел') RETURNING id""", (doc_id,),
                ).fetchone()["id"]
                parent = Fragment(f"Определение из родителя {doc_id}. Формула budgetmarker. Пример budgetmarker.")
                children = (Fragment("Формула budgetmarker."), Fragment("Пример budgetmarker."))
                insert_chunks(connection, version, "budgetmarker", [ChunkGroup(parent, children)])

        def rank(_query, candidates):
            self.assertEqual(len(candidates), 2)
            self.assertLessEqual(len(candidates), 50)
            return [dict(candidate, score=1.0) for candidate in candidates]

        client = QdrantClient(":memory:")
        self.addCleanup(client.close)
        instructions = "Сделай практикум по budgetmarker, не опираясь на то, что пройдём дальше."
        with patch.dict(os.environ, {"LECTRA_QDRANT_URL": "http://qdrant.test"}), \
                patch("data.vector_index.qdrant_client", return_value=client), \
                patch("data.vector_index.encode", side_effect=lambda inputs: [[1.0] + [0.0] * 1023 for _ in inputs]), \
                patch("data.vector_index.rerank", side_effect=rank):
            result = self.client.post("/agent", headers=self.alina_headers, json={
                "action": "retrieval", "scope": {"course_id": "db", "group_id": "g1"}, "kind": "lecture",
                "query": "budgetmarker", "instructions": instructions, "lesson_id": "lesson-one",
            }).raise_for_status().json()
        self.assertEqual(self.model.planner_data["request"], instructions)
        self.assertEqual(self.model.planner_data["lesson"]["id"], "lesson-one")
        self.assertEqual(len(result["sources"]), 1)
        source, = result["sources"]
        self.assertEqual(source["document_id"], "hybrid-covered")
        self.assertIn("Определение из родителя", source["parent_context"])
        cite = self.client.get(f"/sources/{source['citation_id']}", headers=self.alina_headers).raise_for_status().json()
        self.assertEqual(cite["body"], source["body"])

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
            self.assertEqual(self.client.get(f"/sources/{self.shared_id}", headers=headers).status_code, 404)
        finally:
            with self.db.connect(write=True) as connection:
                grant_course(connection, self.boris, "db", "g2", "ГР-2")

    def test_dialog_validates_and_deduplicates_citations_from_multiple_searches(self):
        headers = self.alina_headers
        sources = self.search(headers, "g1").raise_for_status().json()["sources"]
        assignment = next(row for row in sources if row["id"] == "p1")
        citation_id = assignment["citation_id"]
        first = ("search_course", {"course_id": "db", "group": "g1", "query": "scopeprobe"})
        second = ("search_course", {"course_id": "db", "group": "g1", "query": "irrelevantkeyword qwrstuvxyz"})
        found = self.scripted_turn(headers, self.thread(headers), [first, first, second],
                                   answer=f"Задание и материал. [[source:{citation_id}]] [[source:{self.shared_id}]]")
        body = found.raise_for_status().json()
        self.assertEqual(body["answer"], "Задание и материал.")
        self.assertEqual([row["citation_id"] for row in body["result"]["sources"]], [citation_id, self.shared_id])

        incorrect = self.scripted_turn(headers, self.thread(headers), [first],
                                       answer="Выдуманные сведения. [[source:chunk-999999]]")
        body = incorrect.raise_for_status().json()
        self.assertNotIn("Выдуманные сведения", body["answer"])
        self.assertCountEqual([row["citation_id"] for row in body["result"]["sources"]], [citation_id, self.shared_id])

    def test_no_evidence_and_search_failure_have_distinct_responses(self):
        headers = self.alina_headers
        search = ("search_course", {"course_id": "db", "group": "g1", "query": "irrelevantkeyword qwrstuvxyz"})
        response = self.scripted_turn(headers, self.thread(headers), [search], answer="Выдуманный результат.")
        missing = response.raise_for_status().json()
        self.assertEqual(missing["result"], {"status": "no_evidence", "sources": []})
        self.assertIn("не нашлось совпадений", missing["answer"])

        with patch("data.rag.search", side_effect=OperationalError("simulated search failure")):
            response = self.scripted_turn(headers, self.thread(headers), [search], answer="Выдуманный результат.")
            unavailable = response.raise_for_status().json()
            self.assertEqual(unavailable["result"], {"status": "unavailable", "sources": []})
            self.assertIn("временно недоступен", unavailable["answer"])
            self.assertEqual(self.search(headers, "g1").status_code, 503)

    def test_citation_endpoint_opens_exact_fragment_and_checks_access(self):
        headers = self.alina_headers
        with self.db.connect(write=True) as connection:
            document = connection.execute(
                "INSERT INTO documents (course_id, group_id, kind, title) VALUES ('db', 'g1', 'assignment', 'Отчёт') RETURNING id"
            ).fetchone()["id"]
            connection.execute("INSERT INTO assignments (id, due_at) VALUES (%s, '2026-12-06 18:00:00+09')", (document,))
            first_version = connection.execute(
                """INSERT INTO document_versions (document_id, version, pipeline_revision, body)
                   VALUES (%s, 1, 'test', 'Полное исходное задание') RETURNING id""", (document,),
            ).fetchone()["id"]
            parts = [Fragment(content="Цитируемый фрагмент.", headings=("Требования",), pages=(3, 4))]
            first_chunk = insert_chunks(connection, first_version, "Отчёт", parts)[0][0]
            next_version = connection.execute(
                """INSERT INTO document_versions (document_id, version, pipeline_revision, body)
                   VALUES (%s, 2, 'test', 'Полное обновлённое задание') RETURNING id""", (document,),
            ).fetchone()["id"]
            insert_chunks(connection, next_version, "Отчёт", [Fragment(content="Новый фрагмент.", headings=(), pages=(5,))])

        url = f"/sources/chunk-{first_chunk}"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=self.boris_headers).status_code, 404)
        fragment = self.client.get(url, headers=headers).raise_for_status().json()
        self.assertEqual(fragment["body"], "Цитируемый фрагмент.")
        self.assertEqual(fragment["document_version"], 1)
        self.assertEqual(fragment["pages"], [3, 4])
        self.assertEqual(fragment["headings"], ["Требования"])
        self.assertIsNone(fragment["due_at"])
        latest = self.client.get(f"/sources/{document}", headers=headers).raise_for_status().json()
        self.assertEqual(latest["body"], "Полное обновлённое задание")
        self.assertEqual(latest["document_version"], 2)
        self.assertIsNotNone(latest["due_at"])

    def test_reimport_keeps_an_old_citation_open(self):
        headers = self.alina_headers
        request = {"action": "retrieval", "scope": {"course_id": "algo", "group_id": "g1"}, "query": "reimportprobe"}
        with TemporaryDirectory() as root:
            material = Path(root) / "notes.md"
            archive = Path(root) / "archive"
            engine = Engine()
            with connect(self.db.dsn, autocommit=True) as connection:
                material.write_text("# reimportprobe\n\nИсходная формулировка.", encoding="utf-8")
                ingest_one(connection, engine, "algo", material.name, material, archive)
                before = self.client.post("/agent", headers=headers, json=request).raise_for_status().json()["sources"][0]
                material.write_text("# reimportprobe\n\nУточнённая формулировка.", encoding="utf-8")
                ingest_one(connection, engine, "algo", material.name, material, archive)
                after = self.client.post("/agent", headers=headers, json=request).raise_for_status().json()["sources"][0]

        self.assertNotEqual(before["citation_id"], after["citation_id"])
        self.assertEqual(after["document_version"], 2)
        old = self.client.get(f"/sources/{before['citation_id']}", headers=headers).raise_for_status().json()
        self.assertEqual(old["document_version"], 1)
        self.assertIn("Исходная формулировка.", old["body"])

    def test_schedule_repairs_tool_choice_without_search(self):
        headers = self.alina_headers
        calls = [
            ("search_course", {"course_id": "db", "group": "g1", "query": "scopeprobe"}),
            ("get_schedule", {"on_date": "2026-11-29"}),
        ]
        with patch("data.rag.search", side_effect=AssertionError("Schedule must bypass RAG")):
            response = self.scripted_turn(headers, self.thread(headers), calls, text="Покажи расписание ГР-1.",
                                          answer="Занятие найдено.").raise_for_status().json()
        self.assertEqual(response["workflow"], "information")
        self.assertEqual(response["action"], "schedule")
        self.assertEqual([row["id"] for row in response["result"]["lessons"]], ["lesson-one"])
        self.assertEqual(len(self.model.tool_sets), 3)
        self.assertTrue(all("search_course" not in available for available in self.model.tool_sets))

        unverified = self.scripted_turn(headers, self.thread(headers), [], text="Что у меня завтра?",
                                        answer="Пара в 06:00.").raise_for_status().json()
        self.assertNotIn("06:00", unverified.get("answer", ""))
        self.assertIn("question", unverified)
        self.assertEqual(len(self.model.tool_sets), 2)

    def test_chat_has_no_tools_and_falls_back_after_one_repair(self):
        headers = self.alina_headers
        response = self.scripted_turn(headers, self.thread(headers), [], text="Привет!", answer="Здравствуйте!")
        self.assertEqual(response.raise_for_status().json(), {
            "workflow": "direct_response", "action": "chat", "answer": "Здравствуйте!",
        })
        self.assertEqual(self.model.tool_sets, [set()])

        call = ("get_schedule", {"period": "today"})
        with patch("app.agent.conversation_tools.list_lessons", side_effect=AssertionError("Chat must not read lessons")):
            response = self.scripted_turn(headers, self.thread(headers), [call, call, call], text="Привет!")
        body = response.raise_for_status().json()
        self.assertEqual(body["action"], "clarify")
        self.assertIn("question", body)
        self.assertEqual(self.model.tool_sets, [set(), set()])

    def test_information_opens_a_lesson_and_assignment(self):
        headers = self.alina_headers
        lesson = self.turn(headers, self.thread(headers), "get_lesson", text="Открой занятие lesson-one.",
                           lesson_id="lesson-one").raise_for_status().json()
        self.assertEqual(lesson["result"]["lessons"][0]["duration"], 90)
        assignment = self.turn(headers, self.thread(headers), "get_assignment", text="Открой задание p1.",
                               assignment_id="p1").raise_for_status().json()
        source = assignment["result"]["sources"][0]
        self.assertEqual(source["id"], "p1")
        self.assertEqual(json.loads(source["rubric"]), {"Решение": 2})
        courses = self.turn(headers, self.thread(headers), "get_courses", text="Какие у меня курсы?")
        self.assertCountEqual([row["id"] for row in courses.raise_for_status().json()["result"]["courses"]], ["algo", "db"])

    def test_scope_only_reply_resumes_the_search_for_the_chosen_group(self):
        headers = self.alina_headers
        thread = self.thread(headers)
        args = {"course_id": "db", "query": "scopeprobe"}
        response = self.turn(headers, thread, "search_course", **args).raise_for_status().json()
        self.assertIn("question", response)
        response = self.turn(headers, thread, "search_course", text="ГР-2", **args).raise_for_status().json()
        self.assertEqual(response["workflow"], "information")
        self.assertTrue(response["used_context"])
        self.assertCountEqual([row["id"] for row in response["result"]["sources"]], [self.shared_id, "p2"])

    def assert_lesson_preview(self, preview):
        data = self.model.draft_data
        self.assertEqual(data["lesson"]["id"], "lesson-one")
        self.assertCountEqual([row["id"] for row in data["sources"]], [self.shared_id, "p1"])
        lesson_body = preview["preview"]["body"]
        self.assertIn("Учебные цели", lesson_body)
        self.assertIn("Домашнее задание", lesson_body)
        self.assertIn(self.shared_id, lesson_body)
        self.assertEqual(preview["status"], "pending")
        with self.db.connect() as connection:
            sources = connection.execute(
                "SELECT chunk_id FROM draft_sources WHERE draft_version_id = %s", (preview["approval_id"],),
            ).fetchall()
        self.assertCountEqual([row["chunk_id"] for row in sources], [row["chunk_id"] for row in data["sources"]])

    def test_preparation_uses_scoped_sources_and_persists_the_preview_for_both_endpoints(self):
        headers = self.alina_headers
        scope = {"course_id": "db", "group_id": "g1"}
        typed = {"action": "draft", "scope": scope, "kind": "lecture", "title": "Мой конспект",
                 "instructions": "Подготовь план занятия", "lesson_id": "lesson-one"}
        generate = self.model.generate_structured
        attempts = 0

        def fail_once(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ModelOutputError("Invalid outline")
            return generate(*args, **kwargs)

        with patch.object(self.model, "generate_structured", side_effect=fail_once):
            response = self.client.post("/agent", headers=headers, json=typed)
        self.assertEqual(attempts, 2)
        self.assert_lesson_preview(response.raise_for_status().json())

        calls = [("get_lesson", {"lesson_id": "lesson-one"}), ("save_draft", {
            "course_id": "db", "group": "g1", "kind": "lecture", "title": "Мой конспект", "lesson_id": "lesson-one",
        })]
        response = self.scripted_turn(headers, self.thread(headers), calls, text="Подготовь занятие для ГР-1.",
                                      answer="Готово.").raise_for_status().json()
        self.assertEqual(response["workflow"], "lesson_preparation")
        self.assert_lesson_preview(response["result"])
        wrong_lesson = self.client.post("/agent", headers=headers, json={**typed, "lesson_id": "lesson-two"})
        self.assertEqual(wrong_lesson.status_code, 404)

    def test_failed_validation_does_not_save_a_draft(self):
        headers = self.alina_headers
        with self.db.connect() as connection:
            before = connection.execute("SELECT count(*) AS n FROM drafts").fetchone()["n"]
        calls = [("save_draft", {"course_id": "db", "group": "g1", "kind": "lecture", "title": "Конспект"})]
        response = self.scripted_turn(headers, self.thread(headers), calls, text="Подготовь занятие.",
                                      answer="Утверждение без источника. [[source:chunk-999999]]")
        self.assertNotIn("result", response.raise_for_status().json())
        with self.db.connect() as connection:
            self.assertEqual(connection.execute("SELECT count(*) AS n FROM drafts").fetchone()["n"], before)

    def make_workspace_draft(self, kind):
        payload = {"action": "draft", "scope": {"course_id": "db", "group_id": "g1"}, "kind": kind,
                   "title": "Черновик scopeprobe", "instructions": "Подготовь материал", "lesson_id": "lesson-one"}
        return self.client.post("/agent", headers=self.alina_headers, json=payload).raise_for_status().json()

    def test_workspace_edits_are_versioned_and_publication_is_idempotent(self):
        headers = self.alina_headers
        original = self.make_workspace_draft("lecture")
        original_id = original["approval_id"]
        lesson_plan = original["preview"]["lesson_plan"]
        stages = list(reversed(lesson_plan["stages"]))
        stages[0] = {**stages[0], "title": "Обсуждение", "minutes": 20}
        current = self.client.patch(f"/approvals/{original_id}", headers=headers, json={
            "title": "Обновлённый план", "lesson_plan": {**lesson_plan, "stages": stages},
        }).raise_for_status().json()
        current_id = current["approval_id"]
        self.assertEqual(current["preview"]["draft_version"], 2)
        self.assertEqual(current["preview"]["draft_id"], original_id)
        self.assertEqual(current["preview"]["lesson_plan"]["stages"], stages)
        self.assertIn("Обсуждение (20 мин.)", current["preview"]["body"])
        self.assertEqual(current["preview"]["sources"], original["preview"]["sources"])
        history = self.client.get(f"/drafts/{original_id}/versions", headers=headers).raise_for_status().json()["drafts"]
        self.assertEqual([item["approval_id"] for item in history], [current_id, original_id])
        self.assertEqual(history[1]["preview"]["lesson_plan"], lesson_plan)
        self.assertEqual(self.client.get(f"/drafts/{original_id}/versions", headers=self.boris_headers).status_code, 404)
        listing = self.client.get("/drafts", headers=headers).raise_for_status().json()["drafts"]
        self.assertIn(current_id, [item["approval_id"] for item in listing])
        self.assertNotIn(original_id, [item["approval_id"] for item in listing])
        self.assertEqual(self.client.post(f"/approvals/{original_id}/confirm", headers=headers).status_code, 409)
        for _ in range(2):
            confirmed = self.client.post(f"/approvals/{current_id}/confirm", headers=headers).raise_for_status().json()
            self.assertEqual(confirmed["publication_id"], current_id)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM publications WHERE approval_id = %s",
                                          (current_id,)).fetchone()["n"], 1)

    def test_workspace_exports_an_editable_pptx_for_the_saved_version(self):
        headers = self.alina_headers
        original = self.make_workspace_draft("presentation")
        draft = self.client.patch(f"/approvals/{original['approval_id']}", headers=headers, json={
            "slides": [{"title": "Редактируемый заголовок", "body": "Редактируемый текст"}],
        }).raise_for_status().json()
        approval_id = draft["approval_id"]
        job_url = f"/approvals/{approval_id}/export"
        self.assertEqual(self.client.post(job_url, headers=self.boris_headers).status_code, 404)
        for _ in range(2):
            self.assertEqual(self.client.post(job_url, headers=headers).status_code, 202)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            status = self.client.get(job_url, headers=headers).raise_for_status().json()["status"]
            if status in {"succeeded", "failed"}:
                break
            time.sleep(0.1)
        self.assertEqual(status, "succeeded")
        file = self.client.get(f"{job_url}/download", headers=headers).raise_for_status()
        self.assertIn(".pptx", file.headers["content-disposition"])
        deck = Presentation(io.BytesIO(file.content))
        self.assertEqual(deck.slides[0].shapes[0].text, "Редактируемый заголовок")
        self.assertEqual(deck.slides[0].shapes[1].text, "Редактируемый текст")
        self.assertIn(self.shared_id, deck.slides[1].shapes[1].text)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM jobs WHERE payload ->> 'approval_id' = %s",
                                          (approval_id,)).fetchone()["n"], 1)
            self.assertIsNone(conn.execute("SELECT id FROM publications WHERE approval_id = %s", (approval_id,)).fetchone())

    def test_workspace_lists_only_the_selected_lesson_and_can_attach_old_drafts(self):
        headers = self.alina_headers
        mine = self.client.get("/courses/db/lessons", headers=headers).raise_for_status().json()["lessons"]
        other_teacher = self.client.get("/courses/db/lessons", headers=self.boris_headers).raise_for_status().json()["lessons"]
        self.assertCountEqual([row["id"] for row in mine], ["lesson-one", "lesson-other", "lesson-two"])
        self.assertEqual([row["id"] for row in other_teacher], ["lesson-two"])
        self.assertEqual(self.client.get("/lessons/lesson-one/drafts", headers=self.boris_headers).status_code, 404)

        created = self.make_workspace_draft("lecture")
        self.assertEqual(created["lesson_id"], "lesson-one")
        draft_id = created["approval_id"]
        unrelated = self.client.get("/lessons/lesson-other/drafts", headers=headers).raise_for_status().json()["drafts"]
        self.assertNotIn(draft_id, [row["approval_id"] for row in unrelated])
        attempted = self.client.post(f"/lessons/lesson-other/drafts/{draft_id}", headers=headers)
        self.assertEqual(attempted.status_code, 409)

        old = self.client.post("/agent", headers=headers, json={
            "action": "draft", "kind": "lecture", "scope": {"course_id": "db", "group_id": "g1"},
            "title": "Прежний конспект", "instructions": "Создай конспект",
        }).raise_for_status().json()["approval_id"]
        self.assertEqual(self.client.post(f"/lessons/lesson-two/drafts/{old}", headers=headers).status_code, 404)
        linked = self.client.post(f"/lessons/lesson-other/drafts/{old}", headers=headers).raise_for_status().json()
        self.assertEqual(linked["lesson_id"], "lesson-other")
        loaded = self.client.get(f"/approvals/{old}", headers=headers).raise_for_status().json()
        self.assertEqual(loaded["lesson_id"], "lesson-other")

    def test_workspace_reviews_use_the_assignment_and_history_of_the_selected_lesson(self):
        headers = self.alina_headers
        scope = {"course_id": "db", "group_id": "g1"}
        draft = self.client.post("/agent", headers=headers, json={
            "action": "draft", "kind": "assignment", "scope": scope, "lesson_id": "lesson-one",
            "title": "Задача для первой пары", "instructions": "Подготовь упражнение",
            "due_at": "2026-12-06T18:00:00+09:00", "rubric": {"Решение": 4},
        }).raise_for_status().json()
        assignment_id = draft["approval_id"]
        self.client.post(f"/approvals/{assignment_id}/confirm", headers=headers).raise_for_status()
        related = self.client.get("/lessons/lesson-one/reviews", headers=headers).raise_for_status().json()
        self.assertEqual(related["assignments"][0]["id"], assignment_id)
        unrelated = self.client.get("/lessons/lesson-other/reviews", headers=headers).raise_for_status().json()
        self.assertNotIn(assignment_id, [item["id"] for item in unrelated["assignments"]])

        payload = {"action": "review", "scope": scope, "lesson_id": "lesson-one", "assignment_id": assignment_id,
                   "submission_ref": "workspace-attempt", "submission_name": "answer.txt", "submission": "Ответ студента"}
        self.assertEqual(self.client.post("/agent", headers=headers,
                                         json={**payload, "lesson_id": "lesson-other"}).status_code, 404)
        preview = self.client.post("/agent", headers=headers, json=payload).raise_for_status().json()
        self.assertEqual(preview["lesson_id"], "lesson-one")
        self.assertEqual(preview["preview"]["submission_name"], "answer.txt")
        self.assertEqual(preview["preview"]["points"], 4)
        self.client.post(f"/approvals/{preview['approval_id']}/confirm", headers=headers).raise_for_status()
        related = self.client.get("/lessons/lesson-one/reviews", headers=headers).raise_for_status().json()
        self.assertEqual(related["reviews"][0]["status"], "confirmed")
        unrelated = self.client.get("/lessons/lesson-other/reviews", headers=headers).raise_for_status().json()
        self.assertEqual(unrelated["reviews"], [])
