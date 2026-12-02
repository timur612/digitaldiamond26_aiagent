import os
import re
from contextlib import contextmanager, nullcontext
from datetime import timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from threading import Lock
from time import monotonic, sleep, time
from typing import TypeVar
from urllib.parse import urlsplit

from dotenv import load_dotenv
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from openai import APIStatusError, OpenAIError, Timeout
from pydantic import BaseModel, ValidationError

# MODEL = "GigaChat/GigaChat-4-37B-A3"
GIGACHAT_708B = "GigaChat/GigaChat-4-708B-A41"
GIGACHAT_3 = "ai-sage/GigaChat3.5-432B-A28B"
MODEL = GIGACHAT_3
CONTEST_HOST = "contest.ctai.dev"
PAUSE_ENV = "LLM_GIGACHAT_708B_PAUSE_SECONDS"
READ_TIMEOUT_ENV = "LLM_READ_TIMEOUT_SECONDS"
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


def _retry_after_seconds(value: str | None) -> float:
    if not value:
        return 0
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            seconds = retry_at.timestamp() - time()
        except (ValueError, OverflowError, OSError):
            return 0
    return max(0, seconds) if isfinite(seconds) else 0


class _RequestPacer:
    def __init__(self):
        self.lock = Lock()
        self.next_request = 0.0

    @contextmanager
    def slot(self, pause: float):
        with self.lock:
            if (wait := self.next_request - monotonic()) > 0:
                sleep(wait)
            try:
                yield
            except APIStatusError as exc:
                if exc.status_code == 429:
                    pause = max(pause, _retry_after_seconds(exc.response.headers.get("Retry-After")))
                raise
            finally:
                self.next_request = monotonic() + pause


_GIGACHAT_708B_PACER = _RequestPacer()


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
        try:
            read_timeout = float(os.getenv(READ_TIMEOUT_ENV, "120"))
            if not isfinite(read_timeout) or read_timeout <= 0:
                raise ValueError
        except ValueError as exc:
            raise ModelError(f"В {READ_TIMEOUT_ENV} задайте положительное число секунд") from exc
        model_name = model_name or os.getenv("LLM_MODEL", MODEL)
        self._request_pause = None
        if model_name == GIGACHAT_708B:
            try:
                pause = float(os.getenv(PAUSE_ENV, "5"))
                if not isfinite(pause) or pause < 0:
                    raise ValueError
            except ValueError as exc:
                raise ModelError(f"В {PAUSE_ENV} задайте неотрицательное число секунд") from exc
            self._request_pause = pause
        self.client = ChatOpenAI(
            model=model_name,
            base_url=base_url,
            api_key=api_key,
            temperature=temperature,
            timeout=Timeout(40, read=read_timeout),
            max_retries=0,
        )

    def _invoke(self, runnable, messages, **kwargs):
        slot = (_GIGACHAT_708B_PACER.slot(self._request_pause) if self._request_pause is not None
                else nullcontext())
        try:
            with slot:
                return runnable.invoke(messages, **kwargs)
        except OpenAIError as exc:
            raise ModelError("Ошибка запроса к шлюзу модели") from exc

    def generate(self, instructions: str, data: str) -> str:
        response = self._invoke(self.client, [("system", instructions), ("human", data)])
        return message_text(response.content)

    def generate_structured(
        self, schema: type[Structured], instructions: str, data: str, *, local_example: Structured,
        local_format: str = "Верни один JSON-объект с оценкой текущей работы.",
    ) -> Structured:
        messages = [("system", instructions), ("human", data)]
        try:
            if self.native_schema:
                runnable = self.client.with_structured_output(schema, method="json_schema", include_raw=True)
                outcome = self._invoke(runnable, messages)
                if isinstance(outcome.get("parsed"), schema):
                    return outcome["parsed"]
                raise ModelOutputError("Шлюз не вернул ответ по схеме")

            messages[0] = (
                "system",
                instructions + "\nПример формата ответа для другой задачи:\n"
                + local_example.model_dump_json()
                + "\n" + local_format,
            )
            response = self._invoke(self.client, messages, response_format={"type": "json_object"})
            content = message_text(response.content)
            fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, flags=re.DOTALL | re.IGNORECASE)
            return schema.model_validate_json(fence[1] if fence else content)
        except (ValidationError, OutputParserException) as exc:
            raise ModelOutputError("Ответ модели не прошёл проверку схемы") from exc

    def tool_call(self, tools: list[dict], prompt: str, request: str):
        response = self._invoke(self.client.bind_tools(tools), [("system", prompt), ("human", request)])
        if response.invalid_tool_calls or len(response.tool_calls) != 1:
            return None
        return response.tool_calls[0]

    def converse(self, messages: list[BaseMessage], tools: list, config: RunnableConfig) -> AIMessage:
        runnable = self.client.bind_tools(tools) if tools else self.client
        return self._invoke(runnable, messages, config=config)
