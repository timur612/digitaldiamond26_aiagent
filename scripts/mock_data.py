import json
from datetime import date, timedelta

from app.approvals import create_preview, decide
from app.auth import hash_password
from app.db import Database
from app.model import Scope
from app.tools.retrieval import index_document

ACCOUNTS = {"mock-alina": "mock-alina-pass", "mock-boris": "mock-boris-pass"}
DAY = date(2026, 12, 2)
ALINA_SCOPE = Scope(course_id="mock-db", group_id="mock-is21")
ASSIGNMENT = "mock-db-p4"
RUBRIC = {"Запросы INNER JOIN и LEFT JOIN": 6, "Сравнение результатов": 4}


def seed(db: Database, day: date):
    teachers = [(username, hash_password(password)) for username, password in ACCOUNTS.items()]
    with db.connect(write=True) as conn:
        conn.executemany("INSERT INTO teachers (username, password_hash) VALUES (?, ?)", teachers)
        teacher_ids = {row["username"]: row["id"] for row in conn.execute("SELECT id, username FROM teachers")}
        alina = teacher_ids["mock-alina"]
        boris = teacher_ids["mock-boris"]
        conn.executemany("INSERT INTO courses VALUES (?, ?)", [
            ("mock-db", "Базы данных"), ("mock-da", "Анализ данных"),
        ])
        conn.executemany("INSERT INTO study_groups VALUES (?, ?)", [
            ("mock-is21", "ИС-21"), ("mock-is22", "ИС-22"), ("mock-pi22", "ПИ-22"),
        ])
        conn.executemany("INSERT INTO teaching_access VALUES (?, ?, ?)", [
            (alina, "mock-db", "mock-is21"), (alina, "mock-da", "mock-pi22"), (boris, "mock-db", "mock-is22"),
        ])
        conn.executemany("INSERT INTO lessons VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            ("mock-l1", "mock-db", "mock-is21", day.isoformat(), "09:00", "10:30", "SQL JOIN", "практика", "А-305"),
            ("mock-l2", "mock-da", "mock-pi22", day.isoformat(), "11:00", "12:30", "Группировка CSV", "лекция", "Б-204"),
            ("mock-l3", "mock-db", "mock-is21", (day + timedelta(days=2)).isoformat(), "14:00", "15:30",
             "Агрегация", "практика", "А-305"),
            ("mock-l4", "mock-db", "mock-is22", day.isoformat(), "09:00", "10:30", "SQL JOIN", "лекция", "В-107"),
        ])
        documents = [
            (ASSIGNMENT, "mock-db", "mock-is21", "assignment", "Практика 4: SQL JOIN",
             "Напишите INNER JOIN и LEFT JOIN для students и groups. Объясните разницу результатов.", RUBRIC),
            ("mock-db-join", "mock-db", "mock-is21", "lecture", "SQL JOIN",
             "INNER JOIN оставляет совпавшие строки. LEFT JOIN сохраняет строки левой таблицы.", None),
            ("mock-db-agg", "mock-db", "mock-is21", "lecture", "Агрегация GROUP BY",
             "GROUP BY объединяет строки в группы. HAVING фильтрует результат агрегации.", None),
            ("mock-db-private", "mock-db", "mock-is22", "lecture", "SQL JOIN для ИС-22",
             "SQL JOIN на примере поставщиков и договоров. Материал для ИС-22.", None),
            ("mock-da-csv", "mock-da", "mock-pi22", "assignment", "Группировка CSV",
             "Сгруппируйте данные по категории. Сдайте результат в CSV.", {"Формат CSV": 4, "Группировка": 6}),
        ]
        for doc_id, course, group, kind, title, body, rubric in documents:
            index_document(
                conn, document_id=doc_id, course_id=course, group_id=group, kind=kind,
                title=title, body=body, rubric=json.dumps(rubric, ensure_ascii=False) if rubric else None,
            )

    draft = create_preview(db, alina, ALINA_SCOPE, "draft", {
        "kind": "lecture", "title": "Транзакции SQLite", "body": "Пример COMMIT и ROLLBACK.",
        "due_at": None, "rubric": None,
    })
    review = create_preview(db, alina, ALINA_SCOPE, "review", {
        "assignment_id": ASSIGNMENT, "assignment_title": "Практика 4: SQL JOIN",
        "submission_ref": "mock-submission-archived",
        "criteria": {
            "Запросы INNER JOIN и LEFT JOIN": {"points": 3, "max_points": 6, "feedback": "Добавьте LEFT JOIN."},
            "Сравнение результатов": {"points": 0, "max_points": 4, "feedback": "Опишите разницу."},
        },
        "points": 3, "max_points": 10,
    })
    decide(db, alina, review["approval_id"], approve=True)
    return draft["approval_id"], review["approval_id"]
