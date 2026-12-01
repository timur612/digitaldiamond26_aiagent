import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter

from app.backend.schemas import Input, Title, Workflow
from .gateway import LLM, ModelError

Action = Literal["schedule", "retrieval", "review", "draft", "clarify"]
Route = Workflow | Literal["schedule"]

ROUTE_PATTERNS: tuple[tuple[Route, str], ...] = (
    ("analytics", r"агрегат|статистик|типичн\w* ошиб|част\w* ошиб|ошиб\w*.*(?:чаще|часто)"),
    ("publication", r"опублик|публикаци|утверди|подтверди"),
    ("presentation", r"презентаци|слайд|pptx"),
    ("submission_review", r"(?:пров[её]р|оцен|выстав\w* балл)\w*.*(?:работ|сдач|студент|решен|ответ)"),
    ("lesson_preparation", r"(?:подготов|состав|созда|сдела|напиш|сгенериру|придум|спланиру|разработ|сформиру)\w*.*"
     r"(?:заняти|задани|домаш|практик|упражнени|урок|лекци|план|объявл|черновик|\bпар[ауые]\b)|"
     r"план (?:заняти|урок|пары|практик)"),
    ("draft_management", r"черновик|сократи|переформулируй|перепиши"),
    ("information", r"материал|источник|задани|домаш|критери|дедлайн|что сда|срок|"
     r"сдать|сдачи|в каком формате|формат (?:сдач|выполнени)|практик\w*\s+№?\s*\d+|поиск|chunk-\d+"),
    ("schedule", r"расписани|аудитори|во сколько|ближайш|^(?:пары|занятия)\b|"
     r"(?:пар|заняти|лекци)\w* (?:у |в |на |сегодня|завтра)|"
     r"(?:какие|когда|где|сколько)\b.*(?:пар|заняти)|что у меня|что (?:было|будет|сегодня|завтра)"),
    ("information", r"^открой\b|курс|дисциплин|заняти|лекци|(?:найди|поищи|пример) по "),
)


def route_turn(text: str) -> Route:
    request = re.split(r"\n\n(?:Контекст:|Файл «)", text, maxsplit=1)[0].casefold()
    return next((route for route, pattern in ROUTE_PATTERNS if re.search(pattern, request)), "direct_response")


def workflow_for(route: Route) -> Workflow:
    return "information" if route == "schedule" else route


class Example(Input):
    text: Title
    action: Action


Examples = TypeAdapter(list[Example])
BASELINE = (
    Example(text="Во сколько сегодня пары у ИС-21?", action="schedule"),
    Example(text="Найди в материалах курса задания по индексам", action="retrieval"),
    Example(text="Проверь присланную студентом работу и выставь баллы", action="review"),
    Example(text="Подготовь новое задание по агрегациям", action="draft"),
    Example(text="Помоги мне с курсом", action="clarify"),
)
DESCRIPTIONS = {
    "schedule": "Посмотреть расписание, аудиторию или время занятия.",
    "retrieval": "Найти существующие лекции или задания.",
    "review": "Предварительно оценить сданную студентом работу.",
    "draft": "Подготовить новый учебный материал или задание.",
    "clarify": "Уточнить запрос, если действие отсутствует, неоднозначно или действий несколько.",
}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    }
    for name, description in DESCRIPTIONS.items()
]


def load_examples() -> tuple[Example, ...]:
    path = os.getenv("LECTRA_TOOL_DEMOS_PATH")
    if path is None:
        return BASELINE
    try:
        examples = tuple(Examples.validate_json(Path(path).read_bytes()))
        if len(examples) != len(DESCRIPTIONS) or {e.action for e in examples} != DESCRIPTIONS.keys():
            raise ValueError("Ожидается по одному примеру на действие")
        return examples
    except (OSError, ValueError) as exc:
        raise ModelError("Не удалось загрузить few-shot-примеры") from exc


def choose_action(model: LLM, text: str, examples: tuple[Example, ...]) -> Action | None:
    demonstrations = "\n".join(
        f"Запрос: {json.dumps(example.text, ensure_ascii=False)}\n"
        f"Действие: вызвать {example.action}()"
        for example in examples
    )
    prompt = (
        "Ты маршрутизатор запросов преподавателя. Выполни ровно один настоящий вызов функции "
        "из списка доступных инструментов. Функции принимают пустой объект аргументов. "
        "Если действие неясно, вне списка или их несколько, вызови clarify()."
    )
    if demonstrations:
        prompt += "\nПримеры:\n" + demonstrations
    call = model.tool_call(TOOLS, prompt, text)
    if call and call["name"] in DESCRIPTIONS and call["args"] == {}:
        return call["name"]
    return None
