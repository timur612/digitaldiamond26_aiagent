import argparse
import json
import sqlite3
from datetime import datetime
from getpass import getpass
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from .auth import hash_password
from .db import Database
from .model import Login
from .tools.retrieval import index_document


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
    except sqlite3.IntegrityError:
        raise SystemExit("Преподаватель с таким логином уже существует") from None


def load_demo(db: Database, username: str):
    with db.connect(write=True) as connection:
        teacher = connection.execute("SELECT id FROM teachers WHERE username = ?", (username,)).fetchone()
        if teacher is None:
            raise SystemExit("Сначала создайте преподавателя")
        connection.execute("INSERT OR IGNORE INTO courses VALUES ('demo-db', 'Базы данных')")
        connection.execute("INSERT OR IGNORE INTO study_groups VALUES ('demo-is21', 'ИС-21')")
        connection.execute(
            "INSERT OR IGNORE INTO teaching_access VALUES (?, 'demo-db', 'demo-is21')", (teacher["id"],)
        )
        today = datetime.now(ZoneInfo("Asia/Yakutsk")).date().isoformat()
        connection.execute(
            """INSERT INTO lessons
               VALUES ('demo-join', 'demo-db', 'demo-is21', ?, '09:00', '10:30', 'SQL JOIN', 'практика', 'А-305')
               ON CONFLICT(id) DO UPDATE SET day = excluded.day""",
            (today,),
        )
        if connection.execute("SELECT 1 FROM documents WHERE id = 'demo-sql'").fetchone() is None:
            index_document(
                connection, document_id="demo-sql", course_id="demo-db", group_id="demo-is21",
                kind="assignment", title="Практика SQL JOIN",
                body="Напишите два запроса: INNER JOIN и LEFT JOIN. Объясните разницу результатов.",
                rubric=json.dumps({"Запросы INNER JOIN и LEFT JOIN": 6, "Сравнение результатов": 4}, ensure_ascii=False),
            )
    print(f"Добавлены демонстрационные данные на {today} (Якутск).")


def main():
    parser = argparse.ArgumentParser(description="Локальное управление Lectra AI")
    commands = parser.add_subparsers(dest="action", required=True)
    for command in ("create-teacher", "load-demo"):
        commands.add_parser(command).add_argument("username")
    args = parser.parse_args()
    load_dotenv()
    db = Database()
    db.initialize()
    commands = {"create-teacher": create_teacher, "load-demo": load_demo}
    commands[args.action](db, args.username)


if __name__ == "__main__":
    main()
