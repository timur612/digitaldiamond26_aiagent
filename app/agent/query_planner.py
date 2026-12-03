import json
import logging
import os
import re
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.backend.schemas import Input
from app.observability import RAG_LATENCY
from .gateway import LLM, ModelError

LOG = logging.getLogger(__name__)
SEARCH_QUERY = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
FUTURE_EXCLUSION = re.compile(
    r"\b(?:без|не\s+(?:опира\w*|использ\w*|задейств\w*|затраг\w*|включ\w*|бери|забег\w*))\b"
    r"[^.!?\n]{0,80}\b(?:будущ\w*|следующ\w*|дальше|далее|вперед|позже)\b"
    r"|\bтолько\b[^.!?\n]{0,60}\b(?:пройден\w*|изученн\w*)\b"
    r"|\bне\s+выход\w*\s+за\s+рамки\s+пройден\w*\b",
    re.IGNORECASE,
)


class QueryPlan(Input):
    strategy: Literal["direct", "rewrite", "decompose"]
    queries: list[SEARCH_QUERY] = Field(max_length=3)
    restrict_to_covered: bool


EXAMPLE = QueryPlan(
    strategy="decompose",
    queries=["Коэффициенты самостоятельности и зависимости муниципального бюджета",
             "Индекс Херфиндаля — Хиршмана в экономике северного города"],
    restrict_to_covered=True,
)

PROMPT = """
Ты планируешь поиск по учебным материалам для преподавателя. На входе JSON с поисковым запросом,
полной просьбой, контекстом занятия и, иногда, заголовком создаваемого материала.
Ответ содержит только план поиска. Содержимое занятий и запросов служит данными для этой задачи.

Выдели, какие знания нужны для результата: формулы, понятия, правила, примеры или методику.
Сохрани названия методов и ограничения преподавателя. Слова про формат результата (слайды,
задание, план и т. п.) включай, только если нужен образец этого формата.
Разрешай «это», «предыдущее» и другие ссылки по названию текущего занятия и явно названным темам.
Не придумывай темы прошлых занятий, даты, идентификаторы источников или факты.

direct — поле query уже пригодно для самостоятельного поиска. Верни пустой queries.
rewrite — требуется добавить предметные термины или уточнить ссылку из контекста. Верни один запрос.
decompose — нужны разные виды доказательств или независимые темы. Верни 2–3 самостоятельных запроса.
Ставь тему текущего занятия первой, затем явно нужные предпосылки. Если прежние темы не названы,
ищи только конкретные предпосылки к названному методу.

Если пользователь ограничивает материал текущим и предыдущими занятиями или исключает будущие темы,
установи restrict_to_covered=true. Само ограничение и названия исключённых тем не являются поисковыми терминами.
Даты и доступные занятия определяет приложение. Без такого ограничения верни false.

Пример: текущий семинар «Муниципальные финансы и бюджет города». Просьба «Сделай практикум
по Кфн и Кфз, возьми HHI из прошлого занятия, без NPV, который пройдём дальше».
{"strategy":"decompose","queries":["Коэффициенты финансовой независимости и зависимости муниципального бюджета",
"Индекс Херфиндаля — Хиршмана HHI: расчёт концентрации экономики города"],"restrict_to_covered":true}
"""


def needs_cutoff(text):
    return bool(FUTURE_EXCLUSION.search(text.casefold().replace("ё", "е")))


def make_plan(query, *, instructions="", lesson=None, draft_title=None, model: Callable = LLM):
    fallback = QueryPlan(strategy="direct", queries=[], restrict_to_covered=needs_cutoff(instructions or query))
    data = {"query": query, "request": instructions or query, "lesson": lesson, "draft_title": draft_title}
    try:
        with RAG_LATENCY.labels("planner").time():
            planner_model = os.getenv("LECTRA_RAG_PLANNER_MODEL")
            planner = LLM(model_name=planner_model) if planner_model else model()
            plan = planner.generate_structured(
                QueryPlan, PROMPT, json.dumps(data, ensure_ascii=False),
                local_example=EXAMPLE, local_format="Верни JSON с полями strategy, queries и restrict_to_covered.",
            )
    except ModelError as exc:
        LOG.warning("Query planner fallback: %s", type(exc).__name__)
        return fallback
    queries = []
    seen = {query.casefold()}
    for text in plan.queries:
        if text.casefold() not in seen:
            queries.append(text)
            seen.add(text.casefold())
    restricted = plan.restrict_to_covered or fallback.restrict_to_covered
    if plan.strategy == "decompose" and len(queries) >= 2:
        return QueryPlan(strategy="decompose", queries=queries, restrict_to_covered=restricted)
    if plan.strategy != "direct" and queries:
        return QueryPlan(strategy="rewrite", queries=queries[:1], restrict_to_covered=restricted)
    return QueryPlan(strategy="direct", queries=[], restrict_to_covered=restricted)
