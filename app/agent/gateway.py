import os
import re
from typing import TypeVar
from urllib.parse import urlsplit

from dotenv import load_dotenv
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from openai import OpenAIError
from pydantic import BaseModel, ValidationError

MODEL = "GigaChat/GigaChat-4-37B-A3"
CONTEST_HOST = "contest.ctai.dev"
Structured = TypeVar("Structured", bound=BaseModel)


class ModelError(Exception):
    pass


class ModelOutputError(ModelError):
    pass


def message_text(content: str | list) -> str:
    if isinstance(content, list):
        content = "".join(
            block if isinstance(block, str) else block.get("text", "")
            for block in content
            if isinstance(block, str) or block.get("type") == "text"
        )
    if not content.strip():
        raise ModelOutputError("Модель вернула пустой ответ")
    return content.strip()


def _invoke(runnable, messages, **kwargs):
    try:
        return runnable.invoke(messages, **kwargs)
    except OpenAIError as exc:
        raise ModelError("Ошибка запроса к шлюзу модели") from exc


class LLM:
    def __init__(self, base_url: str | None = None, temperature: float = 0, *, model_name: str | None = None):
        load_dotenv()
        base_url = base_url or os.getenv("LLM_BASE_URL", "http://localhost:8080/v1")
        hostname = urlsplit(base_url).hostname
        local = hostname in {"localhost", "127.0.0.1", "::1"}
        self.native_schema = hostname == CONTEST_HOST
        api_key = "local" if local else os.getenv("API_KEY")
        if not api_key:
            raise ModelError("Для удалённого шлюза задайте API_KEY")
        self.client = ChatOpenAI(
            model=model_name or os.getenv("LLM_MODEL", MODEL),
            base_url=base_url,
            api_key=api_key,
            temperature=temperature,
            timeout=40,
            max_retries=0,
        )

    def generate(self, instructions: str, data: str) -> str:
        response = _invoke(self.client, [("system", instructions), ("human", data)])
        return message_text(response.content)

    def generate_structured(
        self, schema: type[Structured], instructions: str, data: str, *, local_example: Structured,
        local_format: str = "Верни один JSON-объект с оценкой текущей работы.",
    ) -> Structured:
        messages = [("system", instructions), ("human", data)]
        try:
            if self.native_schema:
                runnable = self.client.with_structured_output(schema, method="json_schema", include_raw=True)
                outcome = _invoke(runnable, messages)
                if isinstance(outcome.get("parsed"), schema):
                    return outcome["parsed"]
                raise ModelOutputError("Шлюз не вернул ответ по схеме")

            messages[0] = (
                "system",
                instructions + "\nПример формата ответа для другой задачи:\n"
                + local_example.model_dump_json()
                + "\n" + local_format,
            )
            response = _invoke(self.client, messages, response_format={"type": "json_object"})
            content = message_text(response.content)
            fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, flags=re.DOTALL | re.IGNORECASE)
            return schema.model_validate_json(fence[1] if fence else content)
        except (ValidationError, OutputParserException) as exc:
            raise ModelOutputError("Ответ модели не прошёл проверку схемы") from exc

    def tool_call(self, tools: list[dict], prompt: str, request: str):
        response = _invoke(self.client.bind_tools(tools), [("system", prompt), ("human", request)])
        if response.invalid_tool_calls or len(response.tool_calls) != 1:
            return None
        return response.tool_calls[0]

    def converse(self, messages: list[BaseMessage], tools: list, config: RunnableConfig) -> AIMessage:
        runnable = self.client.bind_tools(tools) if tools else self.client
        return _invoke(runnable, messages, config=config)
