import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf
from docx import Document
from fastapi.testclient import TestClient
from pptx import Presentation

from app.api.http import create_app
from app.auth import hash_password
from app.db import Database


class MaterialUploadTests(unittest.TestCase):
    def test_supported_files_appear_in_catalog_and_search(self):
        with TemporaryDirectory() as root:
            db = Database(Path(root) / "mock.sqlite3")
            with patch.dict(os.environ, {"LECTRA_MATERIAL_PATH": root}), TestClient(create_app(db)) as client:
                with db.connect(write=True) as connection:
                    connection.execute("INSERT INTO teachers VALUES (1, 'teacher', ?)", (hash_password("test-password"),))
                    connection.execute("INSERT INTO courses VALUES ('course', 'Курс')")
                    connection.execute("INSERT INTO study_groups VALUES ('m1', 'М-1'), ('m2', 'М-2')")
                    connection.execute("INSERT INTO teaching_access VALUES (1, 'course', 'm1')")
                token = client.post("/auth/login", json={"username": "teacher", "password": "test-password"}).raise_for_status().json()
                headers = {"Authorization": f"Bearer {token['access_token']}"}
                metadata = {
                    "course_id": "course", "group_id": "m1", "title": "Barycenter and gravity", "type": "lecture",
                    "education_level": "master", "language": "en", "topic_tags": ["gravity", "gravity"],
                }
                for extension, content in self.samples():
                    with self.subTest(format=extension):
                        result = client.post("/materials", headers=headers, data={"metadata": json.dumps({
                            **metadata, "id": extension, "taught_on": "2026-10-28", "seminar": 6,
                        })}, files={"file": (f"Gravity.{extension}", content)}).raise_for_status().json()
                        self.assertEqual(result["manifest"]["format"], extension)
                        self.assertEqual(result["manifest"]["topic_tags"], ["gravity"])
                        self.assertEqual(result["manifest"]["classification_source"], "human")
                        self.assertEqual(result["manifest"]["course_title"], "Курс")
                        source = client.get(f"/sources/{result['citation_id']}", headers=headers).raise_for_status().json()
                        self.assertIn("barycenter", source["body"].lower())
                catalog = client.get("/materials", headers=headers, params={
                    "course_id": "course", "group_id": "m1",
                }).raise_for_status().json()
                self.assertEqual(len(catalog["materials"]), 4)
                result = client.post("/agent", headers=headers, json={
                    "action": "retrieval", "scope": {"course_id": "course", "group_id": "m1"}, "query": "barycenter gravity",
                }).raise_for_status().json()
                self.assertEqual(len(result["sources"]), 4)
                with pymupdf.open() as pdf:
                    pdf.new_page()
                    scan = client.post("/materials", headers=headers, data={"metadata": json.dumps({
                        **metadata, "id": "scan",
                    })}, files={"file": ("scan.pdf", pdf.tobytes())}).raise_for_status().json()
                    self.assertIsNone(scan["citation_id"])
                self.assertEqual(client.get("/materials", headers=headers, params={
                    "course_id": "course", "group_id": "m2",
                }).status_code, 403)
                self.assertEqual(client.post("/materials", headers=headers, data={"metadata": json.dumps({
                    **metadata, "id": "out-of-scope", "group_id": "m2",
                })}, files={"file": ("blocked.txt", b"course material")}).status_code, 403)
                self.assertEqual(client.post("/materials", headers=headers, data={"metadata": json.dumps({
                    **metadata, "id": "broken",
                })}, files={"file": ("broken.docx", b"not a docx")}).status_code, 422)

    @staticmethod
    def samples():
        text = "The barycenter is the point about which two bodies orbit."
        yield "txt", text.encode()
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((72, 72), text)
            yield "pdf", pdf.tobytes()
        docx = Document()
        docx.add_paragraph(text)
        document = io.BytesIO()
        docx.save(document)
        yield "docx", document.getvalue()
        pptx = Presentation()
        slide = pptx.slides.add_slide(pptx.slide_layouts[1])
        slide.shapes.title.text = "Gravity"
        slide.placeholders[1].text = text
        slides = io.BytesIO()
        pptx.save(slides)
        yield "pptx", slides.getvalue()
