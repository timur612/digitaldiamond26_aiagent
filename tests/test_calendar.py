import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api.http import create_app
from app.auth import hash_password
from app.db import Database


class CalendarTests(unittest.TestCase):
    def test_calendar_export_uses_edited_schedule_and_keeps_unscheduled_dates(self):
        with TemporaryDirectory() as root:
            db = Database(Path(root) / "calendar.sqlite3")
            with patch.dict(os.environ, {"LECTRA_MATERIAL_PATH": root}), TestClient(create_app(db)) as client:
                password_hash = hash_password("calendar-test-password")
                with db.connect(write=True) as conn:
                    conn.executemany("INSERT INTO teachers VALUES (?, ?, ?)", [(1, "teacher", password_hash),
                                                                               (2, "other", password_hash)])
                    conn.execute("INSERT INTO courses VALUES ('course', 'Курс')")
                    conn.execute("INSERT INTO study_groups VALUES ('m1', 'М-1'), ('m2', 'М-2')")
                    conn.execute("INSERT INTO teaching_access VALUES (1, 'course', 'm1'), (2, 'course', 'm2')")

                def auth(username):
                    login = client.post("/auth/login", json={"username": username, "password": "calendar-test-password"})
                    return {"Authorization": f"Bearer {login.raise_for_status().json()['access_token']}"}

                headers, other = auth("teacher"), auth("other")
                scope = {"course_id": "course", "group_id": "m1"}
                title = "Лекция 1. Длинная тема с запятой, точкой с запятой; и кириллицей"
                fields = {"title": title, "day": "2026-10-28", "kind": "лекция", "start_time": "09:00",
                          "end_time": "10:30", "room": "А-101"}
                created = client.post("/lessons", headers=headers, json={**fields, "scope": scope}).raise_for_status().json()
                lesson_path = f"/lessons/{created['id']}"
                self.assertEqual(client.patch(lesson_path, headers=other, json=fields).status_code, 404)
                self.assertEqual(client.patch(lesson_path, headers=headers, json={**fields, "end_time": "08:00"}).status_code, 422)
                updated = client.patch(lesson_path, headers=headers, json={
                    **fields, "day": "2026-10-29", "start_time": "10:15", "end_time": "11:45", "room": "А-202",
                }).raise_for_status().json()
                self.assertEqual(updated["room"], "А-202")

                workbook = Workbook()
                sheet = workbook.active
                sheet["C3"], sheet["G3"] = "Семинарские занятия", "Лекционные занятия"
                for number, values in enumerate((
                    [1, "", None, None, None, None, "28.10.2026", "по расписанию", 2, title],
                    [2, "", "2026-11-02", "по расписанию", 2, "Семинар 1. Практика"],
                    [3, "", "2026-11-09", "9:00–10:30", 2, "Семинар 2. Практика"],
                ), 5):
                    for column, value in enumerate(values, 1):
                        sheet.cell(row=number, column=column, value=value)
                output = io.BytesIO()
                workbook.save(output)
                plan = client.post("/materials", headers=headers, data={"metadata": json.dumps({
                    **scope, "id": "plan", "title": "КТП", "type": "calendar_plan", "education_level": "master",
                    "language": "ru",
                })}, files={"file": ("plan.xlsx", output.getvalue())}).raise_for_status().json()
                ics_path = f"/materials/{plan['id']}/calendar"
                response = client.get(ics_path, headers=headers, params=scope).raise_for_status()
                self.assertIn("text/calendar", response.headers["content-type"])
                self.assertIn(".ics", response.headers["content-disposition"])
                self.assertTrue(all(len(line) <= 75 for line in response.content.split(b"\r\n")))
                text = response.content.decode("utf-8").replace("\r\n ", "")
                self.assertEqual(text.count("BEGIN:VEVENT"), 3)
                self.assertIn("DTSTART:20261029T011500Z", text)
                self.assertIn("DTEND:20261029T024500Z", text)
                self.assertIn("LOCATION:А-202", text)
                self.assertIn("DTSTART;VALUE=DATE:20261102", text)
                self.assertIn("DTSTART:20261109T000000Z", text)
                self.assertIn("с запятой\\, точкой с запятой\\;", text)
                self.assertEqual(client.get(ics_path, headers=other, params={**scope, "group_id": "m2"}).status_code, 404)
                self.assertEqual(client.delete(lesson_path, headers=other).status_code, 404)
                self.assertEqual(client.delete(lesson_path, headers=headers).status_code, 204)
                lessons = client.get("/courses/course/lessons", headers=headers).raise_for_status().json()
                self.assertEqual(lessons["lessons"], [])
                with db.connect() as conn:
                    self.assertIsNotNone(conn.execute("SELECT id FROM lessons WHERE id = ?", (created["id"],)).fetchone())
