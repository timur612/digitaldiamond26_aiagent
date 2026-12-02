import re
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.util import Inches, Pt

from . import plan
from .catalog import CATALOG, LAYOUTS, REFERENCE, slot_limit
from .components import (
    ACCENT, ANCHORS, BG, BLUE, BORDER, DARK, FONT, LEFT, MINT, MUTED, PALE, PALE_BLUE,
    TEXT, WHITE, WIDTH, arrow, band, card, dark_block, grid, line, panel, placeholder, rgb, slot, table, text, wrap,
)

EYEBROWS = {
    "objectives": "ЦЕЛИ", "concept": "ПОНЯТИЕ", "comparison": "СРАВНЕНИЕ", "process": "ПРОЦЕСС",
    "hierarchy": "ИЕРАРХИЯ", "table": "ТАБЛИЦА", "bar_chart": "ДИАГРАММА", "line_chart": "ГРАФИК",
    "formula": "ФОРМУЛА", "worked_example": "РАЗБОР", "code": "КОД", "practice": "ПРАКТИКА",
    "rubric": "ОЦЕНИВАНИЕ", "summary": "ИТОГИ", "sources": "ИСТОЧНИКИ",
}


def heading(slide, layout_id: str, title: str):
    eyebrow = EYEBROWS.get(layout_id)
    if eyebrow:
        text(slide, "chrome.eyebrow", f"LECTRA  /  {eyebrow}", (.65, .34, 11.8, .26),
             size=12, color=ACCENT, bold=True)
    box = ANCHORS.get((layout_id, "title"), (.65, .84, 12, .95))
    if layout_id in ("bar_chart", "line_chart"):
        box = (.65, .79, 12, .84)
    slot(slide, layout_id, "title", title, box=box, size=34, minimum=12, bold=True)


def render_cover(slide, spec: plan.Cover, audience: str):
    panel(slide, (.65, .58, .13, 5.78), ACCENT, border=None, shape_type=MSO_SHAPE.RECTANGLE)
    text(slide, "chrome.eyebrow", "LECTRA  /  УЧЕБНЫЙ МОДУЛЬ", (.96, .65, 8.5, .4),
         size=15, color=MINT, bold=True)
    for i, (height, color) in enumerate(zip((1, 2.3, 1.55, 3.05, 3.75), (
        "30586C", "3B7180", "4C9695", "67BCB0", MINT,
    ))):
        panel(slide, (9.08 + i * .65, 5.85 - height, .44, height), color, border=None)
    slot(slide, "cover", "title", spec.title, box=(.96, 1.48, 7.9, 2.59),
         size=48, minimum=20, color=WHITE, bold=True)
    if spec.subtitle:
        slot(slide, "cover", "subtitle", spec.subtitle, size=24, color=WHITE)
    course = "  ·  ".join(filter(None, (spec.course, spec.session)))
    if course:
        slot(slide, "cover", "course", course, box=(.98, 5.60, 7.6, .55), size=16, color=MINT)
    slot(slide, "cover", "audience", audience, box=(.98, 6.22, 7.6, .49), size=15, color=MINT)


def render_objectives(slide, spec: plan.Objectives):
    heading(slide, spec.layout_id, spec.title)
    for i, ((x, width), item) in enumerate(zip(grid(len(spec.items), LEFT, WIDTH, .33), spec.items), 1):
        card(slide, (x, 2.08, width, 3.74), item.title, item.body, number=i)
    band(slide, spec.takeaway)


def render_section(slide, spec: plan.Section):
    text(slide, "chrome.eyebrow", "LECTRA  /  РАЗДЕЛ", (.72, .68, 11, .38), size=15, color=MINT, bold=True)
    slot(slide, "section", "title", spec.title, size=47, minimum=20, color=WHITE, bold=True)
    if spec.subtitle:
        slot(slide, "section", "subtitle", spec.subtitle, size=24, color=WHITE)
    panel(slide, (10.29, 1.49, 2.35, 4.78), "24485D", border=None)
    if spec.section_no:
        slot(slide, "section", "section_no", spec.section_no, box=(10.45, 2.75, 2.03, 1.45),
             size=53, color=MINT, bold=True, align=PP_ALIGN.CENTER)


def render_concept(slide, spec: plan.Concept):
    heading(slide, spec.layout_id, spec.title)
    panel(slide, (.65, 2.02, 6.05, 3.93))
    text(slide, "definition.label", "Определение", (.92, 2.20, 5.5, .39), size=19, color=ACCENT, bold=True)
    slot(slide, "concept", "definition", spec.definition, box=(.92, 2.70, 5.5, 1.35),
         size=23, anchor=MSO_ANCHOR.TOP)
    if spec.image_placeholder:
        panel(slide, (.88, 4.10, 5.58, 1.71), PALE_BLUE, border=None)
        text(slide, "example.title", spec.example.title, (1.03, 4.18, 5.27, .38), size=17, color=BLUE, bold=True)
        text(slide, "example.body", spec.example.body, (1.03, 4.59, 5.27, 1.12), size=16)
        placeholder(slide, ANCHORS["concept", "image_placeholder"], spec.image_placeholder)
    else:
        card(slide, (7, 2.02, 5.68, 3.93), spec.example.title, spec.example.body, fill=PALE_BLUE, accent=BLUE)
    band(slide, spec.takeaway)


def render_comparison(slide, spec: plan.Comparison):
    heading(slide, spec.layout_id, spec.title)
    for (x, width), column, accent, fill in zip(
        grid(2, LEFT, WIDTH, .30), spec.columns, (ACCENT, BLUE), (PALE, PALE_BLUE),
    ):
        card(slide, (x, 2.0, width, 3.95), column.title, column.body, accent=accent, heading_fill=fill)
    band(slide, spec.takeaway)


def render_process(slide, spec: plan.Process):
    heading(slide, spec.layout_id, spec.title)
    for i, ((x, width), step) in enumerate(zip(grid(len(spec.steps), LEFT, WIDTH, .42), spec.steps), 1):
        card(slide, (x, 2.40, width, 3.30), step.title, step.body, number=i)
        if i < len(spec.steps):
            arrow(slide, (x + width + .07, 3.76, .28, .24))
    band(slide, spec.takeaway)


def node(slide, name: str, label: str, box, fill: str, *, color: str = MUTED, size: int = 18):
    x, y, w, h = box
    panel(slide, box, fill, border=None)
    text(slide, name, label, (x + .09, y + .05, w - .18, h - .10), size=size, color=color,
         bold=True, align=PP_ALIGN.CENTER)


def render_hierarchy(slide, spec: plan.Hierarchy):
    heading(slide, spec.layout_id, spec.title)
    center = LEFT + WIDTH / 2
    line(slide, center, 2.73, center, 2.99)
    node(slide, "slot.root", spec.root, (center - 2, 1.98, 4, .75), DARK, color=WHITE)
    for (x, width), branch in zip(grid(len(spec.branches), LEFT, WIDTH, .62), spec.branches):
        branch_center = x + width / 2
        line(slide, center, 2.99, branch_center, 2.99)
        line(slide, branch_center, 2.99, branch_center, 3.23)
        node(slide, "branch.title", branch.title, (x, 3.23, width, .70), PALE, color=ACCENT)
        line(slide, branch_center, 3.93, branch_center, 4.31)
        for child, (child_x, child_width) in zip(branch.children, grid(len(branch.children), x, width, .16)):
            child_center = child_x + child_width / 2
            line(slide, branch_center, 4.31, child_center, 4.31)
            line(slide, child_center, 4.31, child_center, 4.60)
            node(slide, "branch.child", child, (child_x, 4.60, child_width, 1.0), PALE_BLUE, color=BLUE, size=17)
    band(slide, spec.takeaway)


def render_table(slide, spec: plan.Table):
    heading(slide, spec.layout_id, spec.title)
    table(slide, ANCHORS["table", "table"], spec.columns, spec.rows)
    band(slide, spec.takeaway)


def render_chart(slide, spec: plan.ChartSlide, chart_type: XL_CHART_TYPE):
    heading(slide, spec.layout_id, spec.title)
    if spec.subtitle:
        slot(slide, spec.layout_id, "subtitle", spec.subtitle, box=(.68, 1.65, 11.9, .48), size=17, color=MUTED)
    x, y, w, h = ANCHORS[spec.layout_id, "chart"]
    data = CategoryChartData()
    data.categories = spec.chart.categories
    for series in spec.chart.series:
        data.add_series(series.name, series.values)
    graphic = slide.shapes.add_chart(chart_type, *map(Inches, (x, max(y, 2.22), w, h - .16)), data)
    graphic.name = "slot.chart"
    chart = graphic.chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.legend.font.name, chart.legend.font.size = FONT, Pt(10)
    for axis in (chart.category_axis, chart.value_axis):
        axis.tick_labels.font.name, axis.tick_labels.font.size = FONT, Pt(10)
        axis.tick_labels.font.color.rgb = rgb(MUTED)
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    chart.value_axis.tick_labels.number_format = "General"
    labels = chart.category_axis._element.get_or_add_txPr()
    labels.bodyPr.set("rot", "-2700000")
    for series, color in zip(chart.series, (ACCENT, BLUE, "8D57AC")):
        if chart_type == XL_CHART_TYPE.COLUMN_CLUSTERED:
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = rgb(color)
        else:
            series.format.line.color.rgb = rgb(color)
            series.format.line.width = Pt(2.4)
            series.marker.format.fill.solid()
            series.marker.format.fill.fore_color.rgb = rgb(color)
    card(slide, (8.94, 2.29, 3.74, 3.78), "Вывод", spec.insight, fill=PALE)
    slot(slide, spec.layout_id, "data_note", plan.chart_note(spec), box=(.68, 6.29, 11.8, .47),
         size=13, color=MUTED)


def render_bar_chart(slide, spec: plan.BarChart):
    render_chart(slide, spec, XL_CHART_TYPE.COLUMN_CLUSTERED)


def render_line_chart(slide, spec: plan.LineChart):
    render_chart(slide, spec, XL_CHART_TYPE.LINE_MARKERS)


def render_formula(slide, spec: plan.Formula):
    heading(slide, spec.layout_id, spec.title)
    dark_block(slide, "formula", spec.formula, (.65, 2.03, WIDTH, 1.38),
               padding=(.20, .19), size=34, align=PP_ALIGN.CENTER)
    for (x, width), variable in zip(grid(len(spec.variables), LEFT, WIDTH, .30), spec.variables):
        card(slide, (x, 3.69, width, 2.12), variable.symbol, variable.meaning)
    band(slide, spec.condition, name="condition")


def render_worked_example(slide, spec: plan.WorkedExample):
    heading(slide, spec.layout_id, spec.title)
    count = max(len(spec.input), len(spec.output))
    for y, name, values in ((2.22, "Вход", spec.input), (4.22, "Результат", spec.output)):
        text(slide, "example.label", name, (.68, y, 7.55, .4), size=19, color=ACCENT, bold=True)
        for (x, width), value in zip(grid(count, LEFT, 7.6, .12), values):
            node(slide, "example.value", value, (x, y + .53, width, .77), PALE_BLUE, color=BLUE)
    arrow(slide, (4.2, 3.60, .40, .42), down=True)
    card(slide, (8.56, 2.10, 4.12, 3.68), "Разбор", spec.explanation)
    band(slide, spec.takeaway)


def render_code(slide, spec: plan.Code):
    heading(slide, spec.layout_id, spec.title)
    dark_block(slide, "code", spec.code, (.65, 2.02, 7.22, 3.98),
               padding=(.26, .335), size=19, minimum=6, mono=True)
    card(slide, (8.12, 2.02, 4.56, 3.98), "Ключевой момент", spec.explanation)
    band(slide, spec.takeaway)


def horizontal_items(slide, items: list[plan.Card], box):
    x, y, w, h = box
    for i, ((top, height), item) in enumerate(zip(grid(len(items), y, h, .15), items), 1):
        panel(slide, (x, top, w, height))
        node(slide, "item.number", f"{i:02}", (x + .20, top + .16, .54, .46), PALE, color=ACCENT, size=16)
        text(slide, "item.title", item.title, (x + .95, top + .08, w - 1.17, .41),
             size=20, color=TEXT, bold=True)
        text(slide, "item.body", item.body, (x + .95, top + .51, w - 1.17, height - .59), size=17)


def render_practice(slide, spec: plan.Practice):
    heading(slide, spec.layout_id, spec.title)
    card(slide, (.65, 2.06, 4.31, 3.85), "Ситуация", spec.scenario, fill=PALE)
    horizontal_items(slide, spec.steps, (5.20, 2.06, 7.48, 3.85))
    band(slide, spec.deliverable, name="deliverable")


def render_rubric(slide, spec: plan.Rubric):
    heading(slide, spec.layout_id, spec.title)
    table(slide, (LEFT, 2.03, WIDTH, 3.73), ["Критерий", "Признак", "Баллы"],
          [[item.title, item.description, str(item.points)] for item in spec.criteria], [.28, .59, .13])
    band(slide, f"Итого — {spec.total} б. {spec.takeaway}")


def render_summary(slide, spec: plan.Summary):
    heading(slide, spec.layout_id, spec.title)
    horizontal_items(slide, spec.items, (LEFT, 2.03, WIDTH, 3.88))
    band(slide, spec.next_step, name="next_step")


def source_location(source: dict) -> str:
    pages = ", ".join(map(str, source.get("pages") or []))
    headings = source.get("headings") or []
    location = f"стр./слайды {pages}" if pages else (headings[-1] if headings else "")
    return " · ".join(filter(None, (f"[{source['citation_id']}]", location)))


def render_sources(slide, title: str, sources: list[dict], indices: dict[str, int]):
    heading(slide, "sources", title)
    for source, (y, height) in zip(sources, grid(len(sources), 2.03, 4.47, .12)):
        panel(slide, (LEFT, y, WIDTH, height))
        ordinal = indices[source["citation_id"]]
        node(slide, "source.number", str(ordinal), (.86, y + .17, .61, .48), PALE, color=ACCENT, size=17)
        title_box = (1.69, y + .04, 10.74, .55)
        text(slide, "source.title", " ".join(source["title"].split()), title_box, size=20, minimum=9, bold=True)
        detail = source_location(source)
        detail_box = (1.69, y + .60, 10.74, height - .64)
        lines = wrap(detail, detail_box[2], 9)
        if len(lines) * 9 * 1.24 > detail_box[3] * 72 - 2:
            # Keep long locators available in the slide's editable speaker notes.
            notes = slide.notes_slide.notes_text_frame
            notes.add_paragraph().text = detail
            visible_lines = int((detail_box[3] * 72 - 2) // (9 * 1.24))
            detail = "\n".join(lines[:visible_lines - 1] + ["Полная ссылка в заметках"])
        text(slide, "source.location", detail, detail_box, size=13, minimum=9, color=MUTED)


RENDER = {
    "cover": render_cover, "objectives": render_objectives, "section": render_section, "concept": render_concept,
    "comparison": render_comparison, "process": render_process, "hierarchy": render_hierarchy, "table": render_table,
    "bar_chart": render_bar_chart, "line_chart": render_line_chart, "formula": render_formula,
    "worked_example": render_worked_example, "code": render_code, "practice": render_practice,
    "rubric": render_rubric, "summary": render_summary, "sources": render_sources,
}


def empty_deck():
    deck = Presentation(REFERENCE)
    # Retain the reference theme and masters, and unlink the example slides and thumbnail.
    for slide_id in list(deck.slides._sldIdLst):
        deck.slides._sldIdLst.remove(slide_id)
        deck.part.drop_rel(slide_id.rId)
    package = deck.part.package
    thumbnail = next((rel for rel in package.iter_rels() if rel.reltype == RT.THUMBNAIL), None)
    if thumbnail:
        package.drop_rel(thumbnail.rId)
    deck.slide_width, deck.slide_height = map(Inches, CATALOG["canvas_inches"])
    return deck


def add_slide(deck, *, dark: bool = False):
    slide = deck.slides.add_slide(deck.slide_layouts.get_by_name("Blank"))
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = rgb(DARK if dark else BG)
    return slide


def footer(slide, page: int, refs: list[str], targets: dict, indices: dict, *, dark: bool):
    panel(slide, (.65, 6.96, WIDTH, .015), "365166" if dark else BORDER,
          border=None, shape_type=MSO_SHAPE.RECTANGLE)
    text(slide, "chrome.footer", "LECTRA", (.65, 7.04, 1.0, .28), size=10, color=MINT if dark else MUTED)
    text(slide, "chrome.page", f"{page:02}", (11.79, 7.04, .89, .28),
         size=10, color=MINT if dark else MUTED, align=PP_ALIGN.RIGHT)
    for i, source_id in enumerate(dict.fromkeys(refs)):
        if source_id in targets:
            link = text(slide, f"citation.{source_id}", f"[{indices[source_id]}]", (1.78 + i * .44, 7.02, .38, .32),
                        size=11, color=MINT if dark else ACCENT, bold=True)
            link.click_action.target_slide = targets[source_id]


def render_text_slides(deck, item: dict):
    lines = wrap(item["body"], 11.45, 20)
    title = " ".join(item["title"].split())
    for start in range(0, len(lines), 13):
        slide = add_slide(deck)
        heading(slide, "", title + (" — продолжение" if start else ""))
        text(slide, "slot.body", "\n".join(lines[start:start + 13]), (.92, 1.97, 11.45, 4.62),
             size=20, anchor=MSO_ANCHOR.TOP)
        yield slide


def stable_package(blob: bytes) -> bytes:
    # PowerPoint and embedded Excel packages otherwise carry generation timestamps.
    output = BytesIO()
    with ZipFile(BytesIO(blob)) as source, ZipFile(output, "w") as target:
        for name in sorted(source.namelist()):
            data = source.read(name)
            if name.endswith(".xlsx"):
                data = stable_package(data)
            elif name == "docProps/core.xml":
                data = re.sub(rb"(<dcterms:(?:created|modified)\b[^>]*>)[^<]*(</dcterms:(?:created|modified)>)",
                              rb"\g<1>2000-01-01T00:00:00Z\g<2>", data)
            entry = ZipInfo(name)
            target.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def pptx_bytes(preview: dict) -> bytes:
    deck = empty_deck()
    saved = preview.get(plan.SLIDE_PLAN_KEY, {})
    audience = saved.get("audience", "")
    deck.core_properties.title = preview.get("title") or saved.get("title", "")
    deck.core_properties.subject = audience
    deck.core_properties.author = "Lectra"
    sources = {source["citation_id"]: source for source in preview.get("sources", [])}
    indices = {source_id: i for i, source_id in enumerate(sources, 1)}
    targets = {}
    footers = []

    for item, spec in zip(preview["slides"], plan.matching_slides(preview)):
        if spec is None:
            refs = [source_id for source_id in sources if f"[{source_id}]" in item["body"]]
            footers.extend((slide, refs, False) for slide in render_text_slides(deck, item))
            continue
        dark = isinstance(spec, (plan.Cover, plan.Section))
        slide = add_slide(deck, dark=dark)
        renderer = RENDER[spec.layout_id]
        if isinstance(spec, plan.Cover):
            renderer(slide, spec, audience)
        elif isinstance(spec, plan.Sources):
            ids = [source_id for source_id in dict.fromkeys(spec.sources) if source_id in sources]
            if ids:
                renderer(slide, spec.title, [sources[source_id] for source_id in ids], indices)
                for source_id in ids:
                    targets.setdefault(source_id, slide)
            else:
                heading(slide, spec.layout_id, spec.title)
        else:
            renderer(slide, spec)
        refs = [source_id for source_id in spec.evidence_ids if targets.get(source_id) != slide]
        footers.append((slide, refs, dark))

    remaining = [source for source_id, source in sources.items() if source_id not in targets]
    page_size = slot_limit("sources", "sources", "max_items")
    for start in range(0, len(remaining), page_size):
        entries = remaining[start:start + page_size]
        slide = add_slide(deck)
        render_sources(slide, "Источники" if not start else "Источники — продолжение", entries, indices)
        targets.update((source["citation_id"], slide) for source in entries)
        footers.append((slide, [], False))
    for page, (slide, refs, dark) in enumerate(footers, 1):
        footer(slide, page, refs, targets, indices, dark=dark)

    output = BytesIO()
    deck.save(output)
    return stable_package(output.getvalue())


assert RENDER.keys() == LAYOUTS.keys()
