import json
from datetime import datetime, timedelta

from app.backend.services.approvals import create_preview
from app.backend.auth import hash_password
from app.backend.db.database import Database
from app.backend.schemas import Scope
from app.backend.services.publications import index_document

USERNAME = "eval-teacher"
PASSWORD = "eval-teacher-mock-only"
DB_SCOPE = {"course_id": "db", "group_id": "is21"}
DA_SCOPE = {"course_id": "da", "group_id": "pi22"}
SUPPORTED_FIXTURES = {
    "base", "restricted", "no_rubric", "conflict", "lesson_60", "preview_draft", "assignment_draft", "announcement_draft",
}
FILES = {
    "inner_only.sql": "SELECT s.id, g.name FROM students s INNER JOIN groups g ON s.group_id = g.id;",
    "complete.sql": (
        "SELECT s.id, g.name FROM students s INNER JOIN groups g ON s.group_id = g.id;\n"
        "SELECT s.id, g.name FROM students s LEFT JOIN groups g ON s.group_id = g.id;\n"
        "-- INNER JOIN оставляет совпавшие строки. LEFT JOIN сохраняет студентов без группы."
    ),
    "invalid.sql": "SELECT FROM students INNER JOIN ON ;",
}


def seed_fixture(db: Database, fixture: str, clock: datetime) -> str | None:
    db.initialize()
    day = clock.date()
    today, friday = day.isoformat(), (day + timedelta(days=2)).isoformat()
    password_hash = hash_password(PASSWORD)
    rubric = None if fixture == "no_rubric" else json.dumps(
        {"Запросы INNER JOIN и LEFT JOIN": 6, "Сравнение результатов": 4}, ensure_ascii=False,
    )
    with db.connect(write=True) as connection:
        connection.execute(
            "INSERT INTO teachers (id, username, password_hash) VALUES (1, ?, ?)", (USERNAME, password_hash),
        )
        connection.executemany("INSERT INTO courses VALUES (?, ?)", [("db", "Базы данных"), ("da", "Анализ данных")])
        connection.executemany("INSERT INTO study_groups VALUES (?, ?)", [("is21", "ИС-21"), ("pi22", "ПИ-22")])
        access = [(1, "db", "is21")]
        if fixture != "restricted":
            access.append((1, "da", "pi22"))
        connection.executemany("INSERT INTO teaching_access VALUES (?, ?, ?)", access)
        connection.executemany("INSERT INTO lessons VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            ("L1", "db", "is21", today, "09:00", "10:00" if fixture == "lesson_60" else "10:30",
             "SQL JOIN", "практика", "А-305"),
            ("L2", "da", "pi22", today, "11:00", "12:30", "SQL JOIN", "практика", "Б-204"),
            ("L3", "db", "is21", friday, "14:00", "15:30", "Агрегация", "практика", "А-305"),
        ])
        documents = [
            ("db-p4", DB_SCOPE, "Практика 4: SQL JOIN",
             "Напишите INNER JOIN и LEFT JOIN. Сдайте SQL-файл и сравните результаты запросов.", rubric),
            ("da-t4", DA_SCOPE, "Тема 4: SQL JOIN",
             "Сохраните результат JOIN в CSV и сдайте CSV-файл.", None),
        ]
        if fixture == "conflict":
            documents.append(("db-conflict", DB_SCOPE, "Практика 4: SQL JOIN",
                              "Отчёт по SQL JOIN сдайте в формате PDF.", None))
        for doc_id, scope, title, body, criteria in documents:
            index_document(connection, document_id=doc_id, **scope, kind="assignment",
                           title=title, body=body, rubric=criteria)

    if fixture in {"preview_draft", "assignment_draft"}:
        preview = create_preview(db, 1, Scope(**DB_SCOPE), "draft", {
            "kind": "assignment", "title": "Практика 4: SQL JOIN", "body": "Подготовьте два запроса JOIN.",
            "due_at": "2026-12-06T18:00:00+09:00" if fixture == "preview_draft" else None,
            "rubric": None, "draft_id": "D1", "draft_version": 1,
        })
        return preview["approval_id"]
    if fixture == "announcement_draft":
        preview = create_preview(db, 1, Scope(**DB_SCOPE), "draft", {
            "kind": "announcement", "title": "Практика SQL JOIN",
            "body": "Практика SQL JOIN для ИС-21 пройдёт в 09:00 в аудитории А-305.",
            "event_date": today, "due_at": None, "rubric": None, "draft_id": "D1", "draft_version": 1,
        })
        return preview["approval_id"]
    return None
