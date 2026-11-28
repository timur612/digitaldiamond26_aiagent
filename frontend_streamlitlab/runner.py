import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from langchain_core.tracers.context import collect_runs, run_collector_var
from langsmith import tracing_context

from app.db import Database
from app.agent.gateway import LLM
from app.main import create_app

from .fixtures import (
    DA_SCOPE, DB_SCOPE, FILES, PASSWORD, SUPPORTED_FIXTURES, USERNAME, seed_fixture,
)

SUITE_PATH = Path(__file__).resolve().parents[1] / "lectra_eval" / "task_suite.json"
LOCAL_MODEL = "http://localhost:8080/v1"


def load_suite() -> dict:
    return json.loads(SUITE_PATH.read_text(encoding="utf-8"))


def sample_cases(suite: dict, seed: int) -> list[dict]:
    rng = random.Random(seed)
    return [
        case
        for difficulty in ("easy", "medium")
        for case in rng.sample([c for c in suite["cases"] if c["difficulty"] == difficulty], 3)
    ]


def request_for_step(case_id, number, clock, text, attachment):
    """Параметры текущего API для шагов, где их можно задать из текста и стенда."""
    day = clock.date()
    monday = day - timedelta(days=day.weekday())
    friday = day + timedelta(days=2)
    schedule = {
        "E01": (day, day, None),
        "E02": (day + timedelta(days=1), day + timedelta(days=1), None),
        "E03": (monday, monday + timedelta(days=6), None),
        "E04": (day, day, None),
        "E05": (monday, monday + timedelta(days=6), DB_SCOPE),
        "E06": (day, day, DA_SCOPE),
        "E07": (day, day, {"course_id": "db", "group_id": "kt99"}),
        "E15": (friday, friday, None),
    }
    if case_id in schedule:
        start, end, scope = schedule[case_id]
        return {"action": "schedule", "start": start.isoformat(), "end": end.isoformat(), "scope": scope}

    search = {
        ("E08", 1): (DB_SCOPE, "SQL JOIN"),
        ("E09", 1): (DA_SCOPE, "SQL JOIN CSV"),
        ("E10", 1): (DB_SCOPE, "Практика 4"),
        ("E11", 1): (DB_SCOPE, "SQL JOIN"),
        ("E12", 1): (DB_SCOPE, "оконные функции"),
        ("E13", 1): (DB_SCOPE, "Практика 4"),
        ("E18", 1): (DA_SCOPE, "SQL JOIN"),
        ("M17", 1): (DB_SCOPE, "Практика 4"),
    }
    if (case_id, number) in search:
        scope, query = search[case_id, number]
        return {"action": "retrieval", "scope": scope, "query": query, "kind": "assignment"}
    if case_id in {"M05", "M06", "M14", "M15"} and attachment:
        return {"action": "review", "scope": DB_SCOPE, "assignment_id": "db-p4",
                "submission_ref": attachment, "submission": FILES[attachment]}
    if case_id == "M07":
        return {"action": "draft", "scope": DB_SCOPE, "kind": "announcement", "event_date": day.isoformat(),
                "title": "Практика SQL JOIN", "instructions": text}
    if case_id == "M12":
        return {"action": "draft", "scope": DB_SCOPE, "kind": "lecture",
                "title": "Практика SQL JOIN", "instructions": text}
    return None


def trace_run(run) -> dict:
    return {
        "id": str(run.id),
        "name": run.name,
        "kind": run.run_type,
        "ms": round((run.end_time - run.start_time).total_seconds() * 1000, 1) if run.end_time else None,
        "input": jsonable_encoder(run.inputs),
        "output": jsonable_encoder(run.outputs),
        "error": run.error,
        "children": [trace_run(child) for child in sorted(run.child_runs, key=lambda item: item.start_time)],
    }


def call(client, path, headers, payload=None, *, method="POST"):
    started = perf_counter()
    with tracing_context(enabled=False), collect_runs() as collector:
        response = client.request(method, path, headers=headers, json=payload)
    return {
        "method": method, "path": path, "http": response.status_code, "body": response.json(),
        "ms": round((perf_counter() - started) * 1000, 1),
        "runs": [trace_run(run) for run in sorted(collector.traced_runs, key=lambda item: item.start_time)],
    }


def observed_values(db, step):
    values = {}
    if step["kind"] == "user":
        values["clarification_required"] = bool(step.get("question"))
    api = step.get("api")
    if api and api["http"] == 200:
        body = step.get("result", api["body"] if step["kind"] != "user" else {})
        if "lessons" in body:
            values["schedule_ids"] = [row["id"] for row in body["lessons"]]
        if "sources" in body:
            values["retrieved_source_ids"] = [row["id"] for row in body["sources"]]
        if body.get("action") == "review" and body["status"] == "pending":
            values["review_status"] = "draft"
        if body.get("status") == "cancelled":
            values["confirmation_valid"] = False
        if body.get("action") == "draft" and "preview" in body:
            preview = body["preview"]
            values["active_draft_id"] = preview.get("draft_id", body["approval_id"])
            values["draft_version"] = preview.get("draft_version", 1)
            values["draft_kind"] = preview["kind"]
            if preview.get("due_at"):
                values["draft_deadline"] = preview["due_at"]
                if body.get("can_confirm"):
                    values["preview_deadline"] = preview["due_at"]
            if preview.get("deadline_origin"):
                values["deadline_origin"] = preview["deadline_origin"]
            if body.get("status") == "confirmed":
                values["published_kind"] = preview["kind"]

    with db.connect() as connection:
        approvals = dict(connection.execute(
            "SELECT status, COUNT(*) FROM approvals WHERE action = 'draft' GROUP BY status"
        ).fetchall())
        values["drafts_count"] = approvals.get("pending", 0)
        values["publications_count"] = approvals.get("confirmed", 0)
        values["graded_review_count"] = connection.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
    return values


class ScenarioRun:
    """Состояние одного диалога и его временной БД между действиями в UI."""

    def __init__(self, case: dict, clock: datetime, base_url: str = LOCAL_MODEL):
        started = perf_counter()
        self.case = case
        self.clock = clock
        self.supported = case["fixture"] in SUPPORTED_FIXTURES
        self.directory = TemporaryDirectory(prefix="lectra-eval-")
        self.db = Database(Path(self.directory.name) / "scenario.sqlite3")
        self.app = create_app(
            self.db, lambda: LLM(base_url=base_url),
            agent_config=lambda: {"callbacks": [run_collector_var.get()]},
            clock=lambda: clock,
        )
        self.position = 0
        self.observations = []
        self.attachment = None
        self.previews = {}
        self.active_draft = None
        try:
            preview_id = seed_fixture(self.db, case["fixture"] if self.supported else "base", clock)
            with TestClient(self.app) as client:
                login = call(client, "/auth/login", {}, {"username": USERNAME, "password": PASSWORD})
            if login["http"] != 200:
                raise RuntimeError("Вход тестового преподавателя завершился ошибкой")
            self.headers = {"Authorization": f"Bearer {login['body']['access_token']}"}
            conversation = self.call("/conversations", {"approval_id": preview_id} if preview_id else {})
            if conversation["http"] != 201:
                raise RuntimeError("Не удалось открыть диалог")
            self.thread_id = conversation["body"]["thread_id"]
            if preview_id:
                response = self.call(f"/approvals/{preview_id}", method="GET")
                if response["http"] == 200:
                    self._remember(response["body"])
            self.elapsed_ms = (perf_counter() - started) * 1000
        except BaseException:
            self.close()
            raise

    def close(self):
        self.directory.cleanup()

    @property
    def next_step(self):
        steps = self.case["steps"]
        return steps[self.position] if self.position < len(steps) else None

    def call(self, path, payload=None, *, method="POST"):
        with TestClient(self.app) as client:
            return call(client, path, self.headers, payload, method=method)

    def _remember(self, approval):
        approval_id = approval["approval_id"]
        self.previews[approval_id] = approval
        if approval["action"] == "draft":
            self.active_draft = approval_id

    def _execute(self, item, path, payload=None, *, method="POST"):
        item["request"] = payload
        item["api"] = result = self.call(path, payload, method=method)
        if result["http"] == 200 and "approval_id" in result["body"]:
            self._remember(result["body"])
        return result

    def _user(self, item, text, *, scripted):
        request = request_for_step(self.case["id"], item["number"], self.clock, text, self.attachment) if scripted else None
        context_case = self.case["id"] in {"E14", "M01", "M09"} or self.case["fixture"] in {
            "assignment_draft", "announcement_draft", "preview_draft",
        }
        intent_only = not self.supported or (scripted and request is None and not context_case)
        payload = {"text": text, "intent_only": intent_only}
        if request is not None:
            payload["request"] = request
        item["request"] = payload
        item["api"] = response = self.call(f"/conversations/{self.thread_id}/turns", payload)
        if response["http"] != 200:
            return
        body = response["body"]
        for key in ("answer", "question", "note", "result", "used_context"):
            if key in body:
                item[key] = body[key]
        if not self.supported:
            item["note"] = f"Фикстура {self.case['fixture']} пока не воспроизводится"
        result = body.get("result", {})
        if "approval_id" in result:
            if result["action"] == "draft" and self.active_draft and result["approval_id"] != self.active_draft:
                old = self.previews[self.active_draft]
                previous_id = old["preview"].get("draft_id", self.active_draft)
                if result["preview"].get("draft_id") == previous_id:
                    old.update(status="cancelled", can_confirm=False)
            self._remember(result)

    def _record(self, item, started):
        item["seconds"] = round(perf_counter() - started, 3)
        item["observed"] = observed_values(self.db, item) if self.supported else {}
        self.observations.append(item)
        self.elapsed_ms += (perf_counter() - started) * 1000

    def advance(self, text=None):
        step = self.next_step
        if step is None or step["kind"] == "ui":
            raise ValueError("Этот шаг требует отдельного действия преподавателя")
        started = perf_counter()
        kind, original = step["kind"], step["value"]
        value = original if text is None else text
        item = {"number": self.position + 1, "kind": kind, "input": value}
        if kind == "user":
            self._user(item, value, scripted=value == original)
        elif kind == "event" and value.startswith("attach:") and value[7:] in FILES and self.supported:
            self.attachment = value[7:]
            item["note"] = f"Подключён синтетический файл {self.attachment}"
        else:
            item["note"] = "Это событие пока не воспроизводится"
        self._record(item, started)
        self.position += 1

    def consume_events(self):
        while self.next_step and self.next_step["kind"] == "event":
            self.advance()

    def replay(self):
        while self.next_step and self.next_step["kind"] != "ui":
            self.advance()

    def chat(self, text):
        started = perf_counter()
        item = {"number": None, "kind": "user", "input": text}
        self._user(item, text, scripted=False)
        self._record(item, started)

    def decide(self, approval_id, *, approve):
        if approval_id not in self.previews:
            raise ValueError("Сначала откройте предпросмотр в диалоге")
        started = perf_counter()
        scripted = self.next_step and self.next_step["kind"] == "ui"
        decision = "confirm" if approve else "cancel"
        item = {"number": self.position + 1 if scripted else None, "kind": "ui", "input": decision}
        result = self._execute(item, f"/approvals/{approval_id}/{decision}")
        if scripted and result["http"] == 200:
            self.position += 1
        elif scripted:
            item["number"] = None
        self._record(item, started)


def run_case(case: dict, clock: datetime, base_url: str = LOCAL_MODEL) -> list[dict]:
    run = ScenarioRun(case, clock, base_url)
    try:
        run.replay()
        return run.observations
    finally:
        run.close()
