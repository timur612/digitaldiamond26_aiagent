import json
import os
from pathlib import Path
from typing import Literal

from pydantic import TypeAdapter

from ..model import Input, Title
from .gateway import LLM, ModelError

Action = Literal["schedule", "retrieval", "review", "draft", "clarify"]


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
