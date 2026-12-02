import json
import os
import time
import unittest
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.enum.chart import XL_CHART_TYPE
from pydantic import ValidationError

from app.backend.db.database import Database
from app.backend.services.presentations.catalog import LAYOUTS
from app.backend.services.presentations.plan import SLIDE_PLAN_KEY, SlidePlan, slide_text
from app.backend.services.presentations.renderer import pptx_bytes
from app.main import create_app
from evaluation.fixtures import DB_SCOPE, PASSWORD, USERNAME, seed_fixture

SOURCE = {"citation_id": "chunk-123", "id": "chunk-123", "title": "Учебный материал", "pages": [2, 5]}
CARD = {"title": "Денежный поток", "body": "Вычтите расходы из поступлений за период."}
TAKEAWAY = "Сопоставляйте варианты за одинаковый период."
CHART = {
    "chart": {"categories": ["Проект А", "Проект Б"], "series": [{"name": "NPV, тыс. руб.", "values": [120, -40]}]},
    "subtitle": "NPV проектов за год",
    "insight": "NPV проекта А положительный.",
    "data_note": "Суммы приведены в тысячах рублей.",
}
LAYOUT_CONTENT = {
    "cover": {"subtitle": "От поступлений к оценке проекта", "course": "Финансы", "session": "Лекция"},
    "objectives": {"items": [CARD] * 3, "takeaway": TAKEAWAY},
    "section": {"subtitle": "Раздел о расчётах", "section_no": "01"},
    "concept": {"definition": "Чистая приведённая стоимость — сумма дисконтированных потоков.",
                "example": CARD, "image_placeholder": "Схема денежных потоков", "takeaway": TAKEAWAY},
    "comparison": {"columns": [CARD] * 2, "takeaway": TAKEAWAY},
    "process": {"steps": [CARD] * 4, "takeaway": TAKEAWAY},
    "hierarchy": {"root": "Потоки", "branches": [{"title": "Приток", "children": ["Выручка", "Проценты"]}],
                  "takeaway": TAKEAWAY},
    "table": {"columns": ["Год", "Поток"], "rows": [["2026", "120"]] * 5, "takeaway": TAKEAWAY},
    "bar_chart": CHART,
    "line_chart": CHART,
    "formula": {"formula": "NPV = Σ CFₜ / (1 + r)ᵗ", "variables": [{"symbol": "r", "meaning": "Ставка"}],
                "condition": "Потоки известны за каждый период."},
    "worked_example": {"input": ["80", "-40"], "output": ["40"], "explanation": "Сложите потоки.",
                       "takeaway": TAKEAWAY},
    "code": {"code": "for flow in flows:\n    total += flow", "explanation": "Суммируем потоки.",
             "takeaway": TAKEAWAY},
    "practice": {"scenario": "Сравните проекты двух районов.", "steps": [CARD] * 3, "deliverable": "Расчёт в таблице."},
    "rubric": {"criteria": [{"title": "Расчёт", "description": "Учтены все потоки.", "points": 10}],
               "total": 10, "takeaway": TAKEAWAY},
    "summary": {"items": [CARD] * 3, "next_step": "Оцените свой проект."},
    "sources": {"sources": ["chunk-123"]},
}


def build_preview(ids, *, evidence_ids=(), source=SOURCE):
    plan = SlidePlan.model_validate({
        "title": "Оценка проектов",
        "audience": "Магистратура",
        "slides": [
            {"layout_id": layout, "title": "Оценка проектов", "evidence_ids": list(evidence_ids), **LAYOUT_CONTENT[layout]}
            for layout in ids
        ],
    })
    plan.check_evidence([source])
    return {
        "title": plan.title, "slides": [slide_text(spec) for spec in plan.slides], "sources": [source],
        SLIDE_PLAN_KEY: plan.model_dump(mode="json", exclude_none=True),
    }


def shape_named(slide, name):
    return next(shape for shape in slide.shapes if shape.name == name)


class PresentationTests(unittest.TestCase):
    def test_all_catalog_layouts_render_as_editable_shapes(self):
        self.assertEqual(LAYOUT_CONTENT.keys(), LAYOUTS.keys())
        for layout in LAYOUTS:
            with self.subTest(layout=layout):
                preview = build_preview([layout])
                data = pptx_bytes(preview)
                self.assertEqual(data, pptx_bytes(preview))
                deck = Presentation(BytesIO(data))
                slide = deck.slides[0]
                self.assertEqual(shape_named(slide, "slot.title").text, "Оценка проектов")
                for shape in slide.shapes:
                    self.assertLessEqual(shape.left + shape.width, deck.slide_width)
                    self.assertLessEqual(shape.top + shape.height, deck.slide_height)
                if layout in {"table", "rubric"}:
                    self.assertTrue(shape_named(slide, "slot.table").has_table)
                if layout in {"bar_chart", "line_chart"}:
                    chart = shape_named(slide, "slot.chart").chart
                    chart_type = XL_CHART_TYPE.COLUMN_CLUSTERED if layout == "bar_chart" else XL_CHART_TYPE.LINE_MARKERS
                    self.assertEqual(chart.chart_type, chart_type)
                    self.assertEqual(tuple(chart.series[0].values), (120, -40))
                    with ZipFile(BytesIO(data)) as package:
                        self.assertTrue(any(name.endswith(".xlsx") for name in package.namelist()))
                        self.assertFalse(any(name.startswith("ppt/media/") for name in package.namelist()))
                if layout == "code":
                    self.assertEqual(shape_named(slide, "slot.code").text, LAYOUT_CONTENT["code"]["code"])

    def test_rejects_coordinates_malformed_data_and_unretrieved_evidence(self):
        saved = build_preview(["bar_chart"], evidence_ids=["chunk-123"])[SLIDE_PLAN_KEY]
        slide = saved["slides"][0]
        with self.assertRaises(ValidationError):
            SlidePlan.model_validate({**saved, "slides": [{**slide, "x": 4.0}]})
        with self.assertRaises(ValidationError):
            SlidePlan.model_validate({**saved, "slides": [
                {**slide, "chart": {"categories": ["А", "Б"], "series": [{"name": "NPV", "values": [120]}]}},
            ]})
        with self.assertRaises(ValueError):
            SlidePlan.model_validate(saved).check_evidence([])

    def test_dense_cells_and_code_fit_without_dropping_content(self):
        tall_word = "Щ" * 55
        code = "\n".join(["    " + "Ш" * 56, *["    x += 1"] * 8])
        slide = {"title": "Проверка длинного текста", "evidence_ids": [], "takeaway": TAKEAWAY}
        plan = SlidePlan.model_validate({
            "title": slide["title"], "audience": "Магистратура",
            "slides": [
                {**slide, "layout_id": "table", "columns": ["А", "Б", "В", "Г"],
                 "rows": [[tall_word, tall_word, "Значение", "Отчёт"]] * 5},
                {**slide, "layout_id": "code", "code": code, "explanation": "Пример с отступами."},
            ],
        })
        data = pptx_bytes({SLIDE_PLAN_KEY: plan.model_dump(), "slides": [slide_text(item) for item in plan.slides]})
        deck = Presentation(BytesIO(data))
        table = shape_named(deck.slides[0], "slot.table").table
        self.assertEqual(table.cell(5, 1).text.replace("\n", ""), tall_word)
        self.assertEqual(shape_named(deck.slides[1], "slot.code").text, code)

    def test_sources_links_and_legacy_edit_do_not_discard_other_layouts(self):
        preview = build_preview(["objectives", "bar_chart", "sources"], evidence_ids=["chunk-123"])
        preview["slides"][0] = {"title": "Ручная правка", "body": "\n".join(f"Строка {i}" for i in range(25))}
        preview["slides"][1]["title"] = "Новый заголовок диаграммы"
        deck = Presentation(BytesIO(pptx_bytes(preview)))
        self.assertIn("Строка 24", shape_named(deck.slides[1], "slot.body").text)
        chart_slide, sources = deck.slides[2], deck.slides[3]
        self.assertEqual(shape_named(chart_slide, "slot.title").text, "Новый заголовок диаграммы")
        self.assertTrue(shape_named(chart_slide, "slot.chart").has_chart)
        self.assertEqual(shape_named(chart_slide, "citation.chunk-123").click_action.target_slide, sources)
        self.assertIn("2, 5", shape_named(sources, "source.location").text)

    def test_api_drafts_and_worker_export_through_existing_routes(self):
        class FixtureLLM:
            def generate_structured(self, schema, _instructions, data, **_kwargs):
                request = json.loads(data)
                source = next(item for item in request["sources"] if item["citation_id"] == "db-p4")
                self_data = build_preview(["bar_chart"], source=source, evidence_ids=["db-p4"])
                return schema.model_validate(self_data[SLIDE_PLAN_KEY])

        with TemporaryDirectory() as directory, patch.dict(os.environ, {"LECTRA_ARTIFACT_PATH": directory}):
            db = Database(Path(directory) / "test.sqlite3")
            seed_fixture(db, "base", datetime(2026, 12, 2))
            with TestClient(create_app(db, model=FixtureLLM)) as client:
                token = client.post("/auth/login", json={"username": USERNAME, "password": PASSWORD})
                token.raise_for_status()
                client.headers["Authorization"] = f"Bearer {token.json()['access_token']}"
                response = client.post("/agent", json={
                    "action": "draft", "kind": "presentation", "scope": DB_SCOPE,
                    "title": "Практика 4: SQL JOIN", "instructions": "Слайды по SQL JOIN.",
                })
                response.raise_for_status()
                draft = response.json()
                self.assertEqual(set(draft["preview"]["slides"][0]), {"title", "body"})
                self.assertNotIn(SLIDE_PLAN_KEY, draft["preview"])
                revised = client.patch(f"/approvals/{draft['approval_id']}", json={"instructions": "Уточни пример"})
                revised.raise_for_status()
                approval = revised.json()["approval_id"]
                path = f"/approvals/{approval}/export"
                self.assertEqual(client.post(path).status_code, 202)
                for _ in range(40):
                    status = client.get(path).json()["status"]
                    if status in {"succeeded", "failed"}:
                        break
                    time.sleep(.1)
                self.assertEqual(status, "succeeded")
                downloaded = client.get(f"{path}/download")
                downloaded.raise_for_status()
                deck = Presentation(BytesIO(downloaded.content))
                self.assertTrue(shape_named(deck.slides[0], "slot.chart").has_chart)
                self.assertEqual(shape_named(deck.slides[0], "citation.db-p4").click_action.target_slide, deck.slides[1])
