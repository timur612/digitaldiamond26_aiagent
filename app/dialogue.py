import re
from datetime import datetime

MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
COURSE_ALIASES = {
    "базы данных": ("базам данных", "баз данных"),
    "анализ данных": ("анализу данных", "анализа данных"),
}


def normalize(text):
    return re.sub(r"\s+", " ", re.sub(r"[‐‑–—−]", "-", text.casefold())).strip()


def scope_of(pair):
    return {key: pair[key] for key in ("course_id", "group_id")}


def scope_matches(text, pairs, *, short_reply=False):
    normalized = normalize(text).rstrip("?.! ")
    if short_reply:
        normalized = re.sub(r"^(?:а\s+)?(?:(?:у|по|для)\s+)?", "", normalized)
    by_course = []
    by_group = []
    for pair in pairs:
        course = normalize(pair["course"])
        names = {course, *COURSE_ALIASES.get(course, ())}
        group = normalize(pair["study_group"])
        if short_reply:
            if normalized in names:
                by_course.append(pair)
            if normalized == group:
                by_group.append(pair)
        elif any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", normalized) for name in names):
            by_course.append(pair)
        if not short_reply and re.search(rf"(?<!\w){re.escape(group)}(?!\w)", normalized):
            by_group.append(pair)
    if by_course and by_group:
        intersection = [pair for pair in by_group if pair in by_course]
        if not intersection:
            return by_course + by_group
        matches = intersection
    else:
        matches = by_group or by_course
    return [pair for pair in matches if pair["allowed"]] or matches


def search_terms(text):
    lower = text.casefold()
    if "оконн" in lower:
        return "оконные функции"
    if re.search(r"практик\w*\s+4\b", lower):
        return "Практика 4"
    if "join" in lower:
        return "SQL JOIN CSV" if "csv" in lower else "SQL JOIN"
    return text[:200]


def deadline_from(text, clock):
    time_match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", text)
    if not time_match:
        return None
    numeric = re.search(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?!\d)", text)
    word = re.search(r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")(?:\s+(\d{4}))?", text.casefold())
    if not numeric and not word:
        return None
    day, month, year = (numeric or word).groups()
    try:
        return datetime(
            int(year or clock.year), int(month) if numeric else MONTHS.index(month) + 1, int(day),
            int(time_match[1]), int(time_match[2]), tzinfo=clock.tzinfo,
        ).isoformat()
    except ValueError:
        return None
