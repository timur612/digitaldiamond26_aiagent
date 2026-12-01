import re
from datetime import date, datetime

from .structure import Block, clean_text, plain_heading, unwrap_prose


def cells(values):
    return [clean_text(str(value)).strip() if value is not None else "" for value in values]


def table_rows(rows, **location):
    header = rows[0] if rows else []
    for number, row in enumerate(rows, 1):
        if any(row):
            use_header = number > 1 and len(header) == len(row)
            text = " | ".join(f"{label or f'Столбец {i}'}: {value}"
                              for i, (label, value) in enumerate(zip(header, row), 1)) if use_header else " | ".join(row)
            yield Block(text, "table_row", locations=({**location, "row": number, "header_assumed": use_header},))


def docx_blocks(path):
    from docx import Document
    from docx.table import Table

    doc = Document(path)
    for position, item in enumerate(doc.iter_inner_content(), 1):
        location = {"body_index": position}
        if isinstance(item, Table):
            yield from table_rows([cells(cell.text for cell in row.cells) for row in item.rows], **location)
            continue
        style = item.style.name if item.style else ""
        if heading := re.search(r"(?:Heading|Заголовок)\s*(\d+)", style, re.IGNORECASE):
            yield Block(plain_heading(item.text), "heading", int(heading[1]), locations=(location,))
        else:
            kind = "list-item" if "list" in style.casefold() or "список" in style.casefold() else "paragraph"
            body = unwrap_prose(item.text)
            if body and kind == "list-item" and not re.match(r"[-•*]|\d+[.)]", body):
                body = f"- {body}"
            yield Block(body, kind, locations=(location,))


def pptx_blocks(path):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def shapes(items):
        for item in items:
            if item.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shapes(item.shapes)
            else:
                yield item

    for number, slide in enumerate(Presentation(path).slides, 1):
        location = {"slide": number}
        yield Block("", "break")
        title_shape = slide.shapes.title
        title = plain_heading(title_shape.text) if title_shape is not None else ""
        items = list(shapes(slide.shapes))
        lines = [clean_text(item.text).strip() for item in items if item.has_text_frame and item.text.strip()]
        label = title or (lines[0].splitlines()[0] if lines else f"Слайд {number}")
        yield Block(label, "heading", 1, (number,), (location,))
        body = "\n".join(lines)
        if body:
            yield Block(body, "slide", pages=(number,), locations=(location,))
        for item in items:
            if item.has_table:
                for block in table_rows([cells(cell.text for cell in row.cells) for row in item.table.rows],
                                        **location, shape_id=item.shape_id):
                    yield Block(block.text, block.kind, pages=(number,), locations=block.locations)


def calendar_day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    value = str(value).strip()
    try:
        return date.fromisoformat(value)
    except ValueError:
        return datetime.strptime(value, "%d.%m.%Y").date()


def calendar_blocks(sheet):
    headers = list(sheet.iter_rows(min_row=3, max_row=4, max_col=11, values_only=True))
    if headers[0][2] != "Семинарские занятия" or headers[0][6] != "Лекционные занятия":
        raise ValueError(f"Unrecognized calendar layout in {sheet.title}")
    for number, row in enumerate(sheet.iter_rows(min_row=5, max_col=11, values_only=True), 5):
        week, period, *_, assessment = cells(row)
        if not isinstance(row[0], int):
            summary = " | ".join(value for value in cells(row) if value)
            if summary:
                yield Block(summary, "calendar_summary", locations=({"sheet": sheet.title, "row": number},))
            continue
        for kind, offset, columns in (("Семинар", 2, "C:F"), ("Лекция", 6, "G:J")):
            day, time, hours, title = cells(row[offset:offset + 4])
            if not title:
                continue
            start, end = columns.split(":")
            location = {"sheet": sheet.title, "row": number, "lesson_kind": kind,
                        "lesson_time": time, "lesson_title": title, "lesson_hours": hours,
                        "assessment": assessment,
                        "ranges": [f"A{number}:B{number}", f"{start}{number}:{end}{number}", f"K{number}"]}
            if match := re.match(rf"{kind}\s*№?\s*(\d+)", title, re.IGNORECASE):
                location["lesson_number"] = int(match[1])
            if day:
                location["lesson_day"] = calendar_day(row[offset]).isoformat()
            text = (f"Неделя: {week} | Период: {period} | Вид: {kind}\n"
                    f"Дата: {day} | Время: {time} | Академические часы: {hours} | Тема: {title}\n"
                    f"Текущий контроль: {assessment}")
            yield Block(text, "calendar_event", locations=(location,))


def xlsx_blocks(path, *, calendar=False):
    from openpyxl import load_workbook

    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        for sheet in workbook:
            if sheet.max_row and sheet.max_column and sheet.max_row * sheet.max_column > 1_000_000:
                raise ValueError(f"Oversized sheet: {sheet.title}")
            yield Block(sheet.title, "heading", 1)
            if calendar:
                yield from calendar_blocks(sheet)
            else:
                for number, row in enumerate(sheet.values, 1):
                    values = cells(row)
                    if any(values):
                        yield Block(" | ".join(values), "table_row", locations=({"sheet": sheet.title, "row": number},))
    finally:
        workbook.close()
