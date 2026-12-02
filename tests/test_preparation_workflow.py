import json
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.agent.conversation import create_conversation_graph
from app.agent.gateway import ModelOutputError
from app.agent.state import TurnContext
from app.backend.db.database import Database
from app.backend.schemas import ConversationTurn
from app.main import create_app
from evaluation.fixtures import PASSWORD, USERNAME, seed_fixture


class PreparationWorkflowTests(unittest.TestCase):
    def test_save_draft_goes_to_generation_with_search_evidence(self):
        clock = datetime(2026, 12, 2, 8, tzinfo=ZoneInfo("Asia/Yakutsk"))
        steps = iter([
            ("get_schedule", {"period": "nearest", "course_id": "db", "group": "ИС-21"}),
            ("search_course", {"course_id": "db", "group": "ИС-21", "query": "SQL JOIN", "lesson_id": "L1"}),
            ("save_draft", {"course_id": "db", "group": "ИС-21", "kind": "lecture",
                            "title": "План занятия по SQL JOIN", "lesson_id": "L1"}),
        ])
        calls = []

        class FixtureLLM:
            def converse(self, _messages, _tools, _config):
                name, args = next(steps)
                calls.append(name)
                return AIMessage(content="", tool_calls=[{"id": name, "name": name, "args": args}])

            def generate_structured(self, schema, _instructions, data, *, local_example, **_kwargs):
                request = json.loads(data)
                calls.append((schema.__name__, request["lesson"]["id"],
                              [source["citation_id"] for source in request["sources"]]))
                return local_example

        class FixtureRouter:
            def generate_structured(self, schema, _instructions, data, **_kwargs):
                calls.append(("router", json.loads(data)["query"]))
                return schema(route="lesson_preparation")

        query = "Подготовь план ближайшего занятия по базам данных для ИС-21"
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LANGSMITH_TRACING": "false"}):
            db = Database(Path(directory) / "test.sqlite3")
            seed_fixture(db, "base", clock)
            with TestClient(create_app(db, model=FixtureLLM, router=FixtureRouter, clock=lambda: clock)) as client:
                token = client.post("/auth/login", json={"username": USERNAME, "password": PASSWORD})
                token.raise_for_status()
                client.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
                thread = client.post("/conversations")
                thread.raise_for_status()
                response = client.post(f"/conversations/{thread.json()['thread_id']}/turns", json={
                    "text": query,
                })
                response.raise_for_status()
                result = response.json()
        self.assertEqual(calls, [
            ("router", query), "get_schedule", "search_course", "save_draft", ("LessonOutline", "L1", ["db-p4"]),
        ])
        self.assertEqual(result["action"], "draft")
        self.assertEqual(result["result"]["preview"]["sources"][0]["citation_id"], "db-p4")

    @patch.dict(os.environ, {"LANGSMITH_TRACING": "false"})
    def test_out_of_scope_and_unclassified_turns_stop_before_execution(self):
        primary_model = Mock()
        tools = Mock()
        router = Mock()
        graph = create_conversation_graph(SimpleNamespace(), primary_model, tools, None, router=lambda: router)
        clock = datetime(2026, 12, 2, 8, tzinfo=ZoneInfo("Asia/Yakutsk"))
        query = "Что приготовить на ужин?"
        turn = ConversationTurn(
            text=f"{query}\n\nКонтекст: Базы данных.\n\nФайл «заметка.txt»:\nТекст вложения.",
            request={"action": "schedule", "start": "2026-12-02", "end": "2026-12-02"},
        )

        for route in ("off_topic", "unsafe", "clarify", None):
            with self.subTest(route=route):
                def classify(schema, instructions, data, **_kwargs):
                    self.assertIn('{"route":"off_topic"}', instructions)
                    self.assertIn('{"route":"unsafe"}', instructions)
                    self.assertEqual(json.loads(data)["query"], query)
                    self.assertNotIn("Текст вложения", data)
                    if route is None:
                        raise ModelOutputError("Невалидный ответ")
                    return schema(route=route)

                router.generate_structured.side_effect = classify
                with patch("app.agent.conversation.teaching_pairs", return_value=[]):
                    state = graph.invoke({"trigger": True}, context=TurnContext(1, turn, clock))
                self.assertEqual(state["response"]["action"], "clarify")
                self.assertNotIn("result", state["response"])

        self.assertEqual(router.generate_structured.call_count, 4)
        primary_model.assert_not_called()
        tools.invoke.assert_not_called()
