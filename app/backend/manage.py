import argparse
import json
import sqlite3
from getpass import getpass

from dotenv import load_dotenv
from psycopg.errors import UniqueViolation

from .db import repositories as postgres
from .auth import hash_password
from .clock import lesson_time
from .db.database import Database
from .schemas import Login
from .services.publications import index_document


def create_teacher(db: Database, username: str):
    password = getpass("Пароль: ")
    if len(password) < 12:
        raise SystemExit("Пароль должен содержать минимум 12 символов")
    if password != getpass("Повторите пароль: "):
        raise SystemExit("Пароли различаются")
    teacher = Login(username=username, password=password)
    password_hash = hash_password(teacher.password)
    try:
        with db.connect(write=True) as connection:
            connection.execute(
                "INSERT INTO teachers (username, password_hash) VALUES (?, ?)", (teacher.username, password_hash)
            )
    except (sqlite3.IntegrityError, UniqueViolation):
        raise SystemExit("Преподаватель с таким логином уже существует") from None


def load_demo(db: Database, username: str):
    courses = (("demo-db", "Базы данных"), ("demo-da", "Анализ данных"))
    groups = (("demo-is21", "ИС-21"), ("demo-pi22", "ПИ-22"))
    today = lesson_time().date().isoformat()
    lessons = (
        ("demo-join", "demo-db", "demo-is21", today, "09:00", "10:30", "SQL JOIN", "практика", "А-305"),
        ("demo-pivot", "demo-da", "demo-pi22", today, "11:00", "12:30", "Сводные таблицы", "практика", "Б-204"),
    )
    with db.connect(write=True) as connection:
        teacher = connection.execute("SELECT id FROM teachers WHERE username = ?", (username,)).fetchone()
        if teacher is None:
            raise SystemExit("Сначала создайте преподавателя")
        if not db.dsn:
            for group in groups:
                connection.execute("INSERT INTO study_groups VALUES (?, ?) ON CONFLICT DO NOTHING", group)
        for course_id, course_name in courses:
            connection.execute("INSERT INTO courses VALUES (?, ?) ON CONFLICT DO NOTHING", (course_id, course_name))
            for group_id, group_name in groups:
                if db.dsn:
                    postgres.grant_course(connection, teacher["id"], course_id, group_id, group_name)
                else:
                    connection.execute(
                        "INSERT INTO teaching_access VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                        (teacher["id"], course_id, group_id),
                    )
        for lesson in lessons:
            connection.execute(
                """INSERT INTO lessons VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET day = excluded.day""",
                lesson,
            )
        if connection.execute("SELECT 1 FROM documents WHERE id = 'demo-sql'").fetchone() is None:
            index_document(
                connection, document_id="demo-sql", course_id="demo-db", group_id="demo-is21",
                kind="assignment", title="Практика SQL JOIN",
                body="Напишите два запроса: INNER JOIN и LEFT JOIN. Объясните разницу результатов.",
                rubric=json.dumps({"Запросы INNER JOIN и LEFT JOIN": 6, "Сравнение результатов": 4}, ensure_ascii=False),
            )
    print(f"Добавлены демонстрационные данные на {today} (Якутск).")


def grant_course(db: Database, username: str, course_id: str, group_id: str, group_name: str | None):
    if not db.dsn:
        raise SystemExit("Укажите LECTRA_DATABASE_URL для подключения к PostgreSQL")
    with db.connect(write=True) as connection:
        teacher = connection.execute("SELECT id FROM teachers WHERE username = %s", (username,)).fetchone()
        if teacher is None:
            raise SystemExit("Сначала создайте преподавателя")
        if connection.execute("SELECT 1 FROM courses WHERE id = %s", (course_id,)).fetchone() is None:
            raise SystemExit("Сначала загрузите материалы или создайте курс")
        postgres.grant_course(connection, teacher["id"], course_id, group_id, group_name or group_id)


def main(*, setup_checkpoints):
    parser = argparse.ArgumentParser(description="Локальное управление Lectra AI")
    commands = parser.add_subparsers(dest="action", required=True)
    for command in ("create-teacher", "load-demo"):
        commands.add_parser(command).add_argument("username")
    grant = commands.add_parser("grant-course")
    grant.add_argument("username")
    grant.add_argument("course_id")
    grant.add_argument("group_id")
    grant.add_argument("--group-name")
    args = parser.parse_args()
    load_dotenv()
    db = Database()
    db.initialize(setup_checkpoints=setup_checkpoints)
    if args.action == "grant-course":
        grant_course(db, args.username, args.course_id, args.group_id, args.group_name)
    else:
        commands = {"create-teacher": create_teacher, "load-demo": load_demo}
        commands[args.action](db, args.username)
