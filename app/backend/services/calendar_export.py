import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

from app.rag.ingestion.native import xlsx_blocks
from app.rag.ingestion.structure import clean_text

from ..clock import YAKUTSK
from ..db.database import NotFound, require_scope
from .materials import InvalidMaterial
from .schedule import list_lessons

TIME = r"\d{1,2}:\d{2}(?::\d{2})?"
PLAN_SLOT = re.compile(rf"({TIME})(?:\s*[-–—]\s*({TIME}))?")


def plan_source(db, teacher_id, scope, document_id):
    with db.connect() as conn:
        require_scope(conn, teacher_id, scope)
        if db.dsn:
            row = conn.execute(
                """SELECT f.storage_path FROM current_document_versions v
                   JOIN documents d ON d.id = v.document_id JOIN files f ON f.id = v.file_id
                   WHERE d.id = %s AND d.course_id = %s AND (d.group_id IS NULL OR d.group_id = %s)
                     AND d.archived_at IS NULL AND f.format = '.xlsx'
                     AND v.structured->'manifest'->>'type' = 'calendar_plan'""",
                (document_id, scope.course_id, scope.group_id),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT f.storage_path FROM material_uploads m
                   JOIN documents d ON d.id = m.document_id JOIN files f ON f.id = m.file_id
                   WHERE d.id = ? AND d.course_id = ? AND d.group_id = ?
                     AND f.format = '.xlsx' AND json_extract(m.manifest, '$.type') = 'calendar_plan'""",
                (document_id, scope.course_id, scope.group_id),
            ).fetchone()
    if not row or not (path := Path(row["storage_path"])).is_file():
        raise NotFound("Календарно-тематический план не найден")
    return path


def normalize(value):
    return " ".join(re.findall(r"[^\W_]+", value.casefold().replace("ё", "е")))


def lesson_kind(value):
    if normalize(value) in {"лекция", "lecture"}:
        return "Лекция"
    if normalize(value) in {"семинар", "seminar", "практика", "practice", "практическое занятие"}:
        return "Семинар"
    return None


def local_datetime(day: date, value: str):
    hour, rest = value.split(":", 1)
    return datetime.combine(day, time.fromisoformat(f"{hour.zfill(2)}:{rest}"), YAKUTSK)


def workbook_slot(day: date, raw_time: str, raw_hours: str):
    match = PLAN_SLOT.fullmatch(raw_time.strip())
    if not match:
        return None, None
    try:
        start = local_datetime(day, match[1])
        if match[2]:
            end = local_datetime(day, match[2])
            return (start, end) if end > start else (start, None)
        hours = float(raw_hours.replace(",", ".")) if raw_hours else 0
        return start, start + timedelta(minutes=45 * hours) if 0 < hours <= 24 else None
    except ValueError:
        return None, None


def escape_text(value):
    return (clean_text(value).replace("\\", "\\\\").replace("\n", "\\n")
            .replace(";", "\\;").replace(",", "\\,"))


def content_line(value):
    row, size = [], 0
    for char in value:
        length = len(char.encode("utf-8"))
        if size + length > 75:
            row.append("\r\n ")
            size = 1
        row.append(char)
        size += length
    return "".join(row)


def utc_stamp(value):
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def export_plan(db, teacher_id, scope, document_id) -> bytes:
    path = plan_source(db, teacher_id, scope, document_id)
    try:
        events = [block.locations[0] for block in xlsx_blocks(path, calendar=True)
                  if block.kind == "calendar_event" and "lesson_day" in block.locations[0]]
    except (ValueError, KeyError, BadZipFile) as exc:
        raise InvalidMaterial("Не удалось прочитать даты из календарно-тематического плана.") from exc
    if not events:
        raise InvalidMaterial("В календарно-тематическом плане нет занятий с датами.")

    by_title = defaultdict(list)
    by_day_kind = defaultdict(list)
    for lesson in list_lessons(db, teacher_id, scope=scope):
        by_title[normalize(lesson["title"])].append(lesson)
        by_day_kind[lesson["day"], lesson_kind(lesson["kind"])].append(lesson)
    now = utc_stamp(datetime.now(timezone.utc))
    plan_titles = Counter(normalize(event["lesson_title"]) for event in events)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Lectra AI//Course calendar//RU", "CALSCALE:GREGORIAN"]
    for event in events:
        title, day = event["lesson_title"], date.fromisoformat(event["lesson_day"])
        key_title = normalize(title)
        exact = [lesson for lesson in by_title[key_title]
                 if plan_titles[key_title] == 1 or lesson["day"] == event["lesson_day"]]
        candidates = exact if len(exact) == 1 else by_day_kind[event["lesson_day"], event["lesson_kind"]]
        room = ""
        if len(candidates) == 1:
            lesson = candidates[0]
            day = date.fromisoformat(lesson["day"])
            start = local_datetime(day, lesson["start_time"])
            end = local_datetime(day, lesson["end_time"])
            room = lesson["room"]
        else:
            start, end = workbook_slot(day, event["lesson_time"], event["lesson_hours"])

        identity = [scope.course_id, scope.group_id, document_id, event["sheet"], str(event["row"]), event["lesson_kind"]]
        key = sha256("\0".join(identity).encode()).hexdigest()
        lines += ["BEGIN:VEVENT", f"UID:{key}@lectra", f"DTSTAMP:{now}", f"SUMMARY:{escape_text(title)}"]
        if start:
            lines.append(f"DTSTART:{utc_stamp(start)}")
            if end:
                lines.append(f"DTEND:{utc_stamp(end)}")
        else:
            lines += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
        if room:
            lines.append(f"LOCATION:{escape_text(room)}")
        if event["assessment"]:
            lines.append(f"DESCRIPTION:{escape_text(event['assessment'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return ("\r\n".join(map(content_line, lines)) + "\r\n").encode("utf-8")
