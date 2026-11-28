"""Создать отдельную SQLite-базу с синтетическими данными Lectra AI."""
import argparse
from datetime import date
from pathlib import Path

from app.db import Database

from .mock_data import ACCOUNTS, DAY, seed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("mock.sqlite3"))
    parser.add_argument("--date", type=date.fromisoformat, default=DAY)
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    try:
        args.db.touch(exist_ok=False)
    except FileExistsError:
        parser.error(f"Файл {args.db} уже существует. Выберите новый путь через --db.")
    db = Database(args.db)
    try:
        db.initialize()
        draft, review = seed(db, args.date)
    except BaseException:
        args.db.unlink()
        raise

    print(f"База: {args.db.resolve()}\nРасписание на {args.date} (Якутск).")
    for username, password in ACCOUNTS.items():
        print(f"Тестовый вход: {username} / {password}")
    print(f"Сохранённая оценка для mock-alina: {review}")
    print(f"Предпросмотр для mock-alina: {draft}")


if __name__ == "__main__":
    main()
