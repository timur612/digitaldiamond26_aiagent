import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch

import httpx2
from langchain_core.messages import AIMessage
from openai import RateLimitError

from app.agent import gateway


class GatewayPacingTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.object(gateway, "_GIGACHAT_708B_PACER", gateway._RequestPacer()).start()
        self.chat_openai = patch.object(gateway, "ChatOpenAI").start()

    def test_read_timeout_defaults_to_120_and_can_be_changed(self):
        with patch.dict(os.environ), patch.object(gateway, "load_dotenv"):
            os.environ.pop(gateway.READ_TIMEOUT_ENV, None)
            gateway.LLM(base_url="http://localhost/v1", model_name="other-model")
            self.assertEqual(self.chat_openai.call_args.kwargs["timeout"].as_dict(),
                             {"read": 120, "connect": 40, "write": 40, "pool": 40})
            os.environ[gateway.READ_TIMEOUT_ENV] = "180"
            gateway.LLM(base_url="http://localhost/v1", model_name="other-model")
            self.assertEqual(self.chat_openai.call_args.kwargs["timeout"].read, 180)

    def test_waits_after_completion_and_honors_retry_after_without_resending(self):
        now = 100.0
        starts = []

        def wait(seconds):
            nonlocal now
            now += seconds

        def invoke(*args, **kwargs):
            nonlocal now
            starts.append(now)
            now += 3
            if len(starts) == 2:
                request = httpx2.Request("POST", "http://localhost/v1/chat/completions")
                response = httpx2.Response(429, request=request, headers={"Retry-After": "12"})
                raise RateLimitError("rate limit", response=response, body=None)
            return AIMessage(content="Готово")

        self.chat_openai.return_value.invoke.side_effect = invoke
        with patch.dict(os.environ, {gateway.PAUSE_ENV: "5"}), patch.object(
            gateway, "monotonic", side_effect=lambda: now,
        ), patch.object(gateway, "sleep", side_effect=wait):
            first = gateway.LLM(base_url="http://localhost/v1", model_name=gateway.GIGACHAT_708B)
            second = gateway.LLM(base_url="http://localhost/v1", model_name=gateway.GIGACHAT_708B)
            self.assertEqual(first.generate("Пример", "Данные"), "Готово")
            with self.assertRaises(gateway.ModelError):
                second.converse([], [], {})
            self.assertEqual(second.generate("Пример", "Данные"), "Готово")
        self.assertEqual(starts, [100, 108, 123])
        self.assertTrue(all(call.kwargs["max_retries"] == 0 for call in self.chat_openai.call_args_list))

    def test_serializes_model_instances_and_leaves_other_models_independent(self):
        first_entered, release, second_queued, second_entered = Event(), Event(), Event(), Event()
        first_client, second_client, other_client = Mock(), Mock(), Mock()
        self.chat_openai.side_effect = [first_client, second_client, other_client]

        def first_response(*args, **kwargs):
            first_entered.set()
            if not release.wait(5):
                raise TimeoutError("Первый запрос ожидал разрешения завершиться")
            return AIMessage(content="Первый")

        def second_response(*args, **kwargs):
            second_entered.set()
            return AIMessage(content="Второй")

        first_client.invoke.side_effect = first_response
        second_client.invoke.side_effect = second_response
        other_client.invoke.return_value = AIMessage(content="Другая модель")
        with patch.dict(os.environ, {gateway.PAUSE_ENV: "0"}):
            first = gateway.LLM(base_url="http://localhost/v1", model_name=gateway.GIGACHAT_708B)
            second = gateway.LLM(base_url="http://localhost/v1", model_name=gateway.GIGACHAT_708B)
            other = gateway.LLM(base_url="http://localhost/v1", model_name="other-model")

        def run_second():
            second_queued.set()
            return second.generate("Пример", "Данные")

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending_first = pool.submit(first.generate, "Пример", "Данные")
            try:
                self.assertTrue(first_entered.wait(2))
                pending_second = pool.submit(run_second)
                self.assertTrue(second_queued.wait(2))
                self.assertEqual(other.generate("Пример", "Данные"), "Другая модель")
                self.assertFalse(second_entered.wait(.05))
            finally:
                release.set()
            self.assertEqual(pending_first.result(timeout=2), "Первый")
            self.assertEqual(pending_second.result(timeout=2), "Второй")
