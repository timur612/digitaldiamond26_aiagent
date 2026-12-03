import re
from datetime import datetime
from io import BytesIO
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote

import pymupdf
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from openpyxl import load_workbook
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from ..clock import YAKUTSK
from .lesson_content import draft_markdown

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
BLUE = RGBColor.from_string("002FA7")
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])


def filename_header(name: str):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:200] or "lectra"
    return f"attachment; filename=lectra.docx; filename*=UTF-8''{quote(cleaned + '.docx', safe='')}"


def save(document):
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def new_document(title):
    title = INVALID_XML.sub("", title)
    document = Document()
    document.core_properties.title = title
    document.styles["Normal"].font.name = "Calibri"
    document.styles["Normal"].font.size = Pt(11)
    document.styles["Title"].font.color.rgb = BLUE
    for level in range(1, 10):
        document.styles[f"Heading {level}"].font.color.rgb = BLUE
    code = document.styles.add_style("Lectra Code", WD_STYLE_TYPE.PARAGRAPH)
    code.font.name = "Consolas"
    code.font.size = Pt(10)
    code.paragraph_format.space_after = Pt(7)
    if title:
        document.add_heading(title, 0)
    return document


def inline(paragraph, nodes, **formatting):
    for node in nodes:
        match node.type:
            case "text" | "code_inline":
                run = paragraph.add_run(node.content)
                for name, value in formatting.items():
                    if name == "color":
                        run.font.color.rgb = value
                    else:
                        setattr(run.font, name, value)
                if node.type == "code_inline":
                    run.font.name = "Consolas"
            case "softbreak":
                paragraph.add_run(" ")
            case "hardbreak":
                paragraph.add_run().add_break()
            case "strong" | "em" | "s":
                flag = {"strong": "bold", "em": "italic", "s": "strike"}[node.type]
                inline(paragraph, node.children, **(formatting | {flag: True}))
            case "image":
                inline(paragraph, node.children, **formatting)
            case "link":
                url = node.attrs["href"]
                if not url.lower().startswith(("https://", "http://", "mailto:")):
                    inline(paragraph, node.children, **formatting)
                    continue
                hyperlink = OxmlElement("w:hyperlink")
                hyperlink.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
                count = len(paragraph._p)
                inline(paragraph, node.children, **(formatting | {"color": BLUE, "underline": True}))
                for item in list(paragraph._p)[count:]:
                    hyperlink.append(item)
                paragraph._p.append(hyperlink)


def styled_table(container, rows, header=True):
    table = container.add_table(rows=0, cols=len(rows[0]))
    table.style = "Light Shading Accent 1"
    for index, row in enumerate(rows):
        entry = table.add_row()
        if index == 0 and header:
            entry._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, value in zip(entry.cells, row):
            if isinstance(value, str):
                cell.text = INVALID_XML.sub("", value)
            else:
                inline(cell.paragraphs[0], value[0].children)
    return table


def list_number(document, ordered, start):
    numbering = document.part.numbering_part.element
    style = document.styles["List Number" if ordered else "List Bullet"]
    base = numbering.num_having_numId(style.element.pPr.numPr.numId.val)
    num = numbering.add_num(base.abstractNumId.val)
    if ordered:
        num.add_lvlOverride(0).add_startOverride(start)
    return num.numId


def blocks(container, nodes, *, depth=0, quotation=False, number=None):
    for node in nodes:
        paragraph = None
        match node.type:
            case "paragraph" | "heading":
                style = f"Heading {node.tag[1:]}" if node.type == "heading" else "Quote" if quotation else None
                paragraph = container.add_paragraph(style=style)
                inline(paragraph, node.children[0].children)
            case "bullet_list" | "ordered_list":
                num_id = list_number(container, node.type == "ordered_list", int(node.attrs.get("start", 1)))
                for item in node.children:
                    blocks(container, item.children, depth=depth + 1, quotation=quotation, number=num_id)
            case "blockquote":
                blocks(container, node.children, depth=depth, quotation=True)
            case "fence" | "code_block":
                paragraph = container.add_paragraph(node.content.rstrip("\n"), style="Lectra Code")
            case "table":
                rows = [[cell.children for cell in row.children] for section in node.children for row in section.children]
                if rows:
                    styled_table(container, rows)
            case "hr":
                paragraph = container.add_paragraph()
                border = OxmlElement("w:pBdr")
                line = OxmlElement("w:bottom")
                line.set(qn("w:val"), "single")
                line.set(qn("w:color"), "CCD3E2")
                border.append(line)
                paragraph._p.get_or_add_pPr().append(border)
        if paragraph is not None and depth:
            paragraph.paragraph_format.left_indent = Inches(0.25 * depth)
            if number is not None:
                paragraph.paragraph_format.first_line_indent = Inches(-0.2)
                numbering = paragraph._p.get_or_add_pPr().get_or_add_numPr()
                numbering.get_or_add_ilvl().val = 0
                numbering.get_or_add_numId().val = number
                number = None


def add_markdown(document, text):
    tree = SyntaxTreeNode(MARKDOWN.parse(INVALID_XML.sub("", text)))
    blocks(document, tree.children)


def approval_docx(result):
    preview = result["preview"]
    title = preview.get("title") or preview.get("assignment_title") or "Отзыв о работе"
    document = new_document(title)
    if result["action"] == "review":
        if preview.get("submission_name"):
            document.add_paragraph(preview["submission_name"])
        if preview.get("points") is not None:
            document.add_paragraph(f"{preview['points']} / {preview['max_points']} баллов")
        add_markdown(document, preview.get("body") or "")
        if criteria := preview.get("criteria"):
            styled_table(document, [["Критерий", "Баллы", "Комментарий"], *[
                [name, f"{item['points']} / {item['max_points']}", item["feedback"]] for name, item in criteria.items()
            ]])
    else:
        if due := preview.get("due_at"):
            date = datetime.fromisoformat(due).astimezone(YAKUTSK)
            document.add_paragraph(f"Срок сдачи по Якутску: {date:%d.%m.%Y %H:%M}")
        if date := preview.get("event_date"):
            document.add_paragraph(f"Дата события: {date}")
        if slides := preview.get("slides"):
            for index, slide in enumerate(slides, 1):
                if index > 1:
                    document.add_page_break()
                document.add_heading(f"{index}. {slide['title']}", 1)
                add_markdown(document, slide["body"])
        else:
            add_markdown(document, draft_markdown(preview | {"sources": []}))
        if rubric := preview.get("rubric"):
            document.add_heading("Критерии оценивания", 1)
            styled_table(document, [["Критерий", "Баллы"], *[[name, str(points)] for name, points in rubric.items()]])
        if sources := preview.get("sources"):
            document.add_heading("Источники", 1)
            for source in sources:
                location = ", ".join(str(page) for page in source.get("pages") or [])
                line = [source.get("title"), f"с. {location}" if location else "", source.get("citation_id")]
                document.add_paragraph(" · ".join(filter(None, line)), style="List Bullet")
    return save(document), title


def add_image(document, stream, width, height):
    section = document.sections[-1]
    ratio = min((section.page_width - section.left_margin - section.right_margin) / width,
                (section.page_height - section.top_margin - section.bottom_margin - Inches(0.35)) / height)
    document.add_picture(stream, width=int(width * ratio), height=int(height * ratio))


def pdf_docx(path):
    document = new_document("")
    with pymupdf.open(path) as source:
        for index, page in enumerate(source):
            if index:
                document.add_page_break()
            image = page.get_pixmap(dpi=130, alpha=False)
            add_image(document, BytesIO(image.tobytes("png")), image.width, image.height)
    return document


def pptx_shapes(document, shapes, title):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            pptx_shapes(document, shape.shapes, None)
        elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            add_image(document, BytesIO(shape.image.blob), shape.width, shape.height)
        elif shape.has_table:
            styled_table(document, [[cell.text for cell in row.cells] for row in shape.table.rows])
        elif shape.has_chart:
            for plot in shape.chart.plots:
                series = plot.series
                if series:
                    data = zip_longest(plot.categories, *(item.values for item in series))
                    rows = [[category.label if category is not None else str(index),
                             *("" if value is None else str(value) for value in values)]
                            for index, (category, *values) in enumerate(data, 1)]
                    if rows:
                        styled_table(document, [["Категория", *(item.name or "" for item in series)], *rows])
        elif shape.has_text_frame and shape.shape_id != title and shape.text.strip():
            document.add_paragraph(shape.text)


def xlsx_docx(document, path):
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        for sheet in workbook:
            document.add_heading(sheet.title, 1)
            if sheet.max_row and sheet.max_column and sheet.max_row * sheet.max_column > 1_000_000:
                raise ValueError("Лист слишком большой для экспорта в DOCX")
            rows = [[str(value) if value is not None else "" for value in row] for row in sheet.values]
            width = max((index for row in rows for index, value in enumerate(row, 1) if value), default=0)
            for start in range(0, width, 15):
                if start:
                    document.add_heading(f"Столбцы {start + 1}–{min(start + 15, width)}", 2)
                styled_table(document, [row[start:min(start + 15, width)] for row in rows], header=False)
    finally:
        workbook.close()


def material_docx(path: Path, filename: str, body: str):
    title = Path(filename).stem
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return path.read_bytes(), title
    if suffix == ".pdf":
        return save(pdf_docx(path)), title
    document = new_document(title)
    if suffix == ".pptx":
        for index, slide in enumerate(Presentation(path).slides, 1):
            if index > 1:
                document.add_page_break()
            heading = slide.shapes.title
            label = heading.text.strip() if heading is not None else ""
            document.add_heading(label or f"Слайд {index}", 1)
            pptx_shapes(document, slide.shapes, heading.shape_id if heading is not None else None)
    elif suffix == ".xlsx":
        xlsx_docx(document, path)
    elif suffix in {".txt", ".md"}:
        content = path.read_text(encoding="utf-8-sig")
        if suffix == ".md":
            add_markdown(document, content)
        else:
            document.add_paragraph(INVALID_XML.sub("", content))
    elif suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff"}:
        from PIL import Image, ImageOps, ImageSequence

        with Image.open(path) as source:
            for index, frame in enumerate(ImageSequence.Iterator(source)):
                if index:
                    document.add_page_break()
                image = ImageOps.exif_transpose(frame).convert("RGB")
                stream = BytesIO()
                image.save(stream, format="PNG")
                stream.seek(0)
                add_image(document, stream, image.width, image.height)
    elif body.strip():
        add_markdown(document, body)
    else:
        raise ValueError("В материале нет текста для преобразования в DOCX")
    return save(document), title
