from __future__ import annotations

import os
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest import mock

import httpx

from novel_translator.api_client import (
    ApiClient,
    parse_retry_after,
    retry_delay_seconds,
    list_api_models,
    test_api_connection,
)
from novel_translator.api_providers import (
    PROTOCOL_ANTHROPIC_MESSAGES,
    PROTOCOL_GOOGLE_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
)
from novel_translator.config import AppConfig
from novel_translator.errors import ApiError, PipelineCancelled, ResponseTruncated

from tests.http_stub import ApiStubServer

SECRET = "sk-test-secret-123456"


def chat_payload(
    content: str = "[BLK:0]\n测试译文",
    *,
    finish_reason: str = "stop",
    usage: dict | None = None,
) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": usage
        or {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
    }


def responses_payload(
    text: str = "[BLK:0]\n测试译文",
    *,
    status: str = "completed",
    incomplete_reason: str | None = None,
    usage: dict | None = None,
) -> dict:
    payload = {
        "id": "resp-test",
        "object": "response",
        "status": status,
        "output": [
            {"type": "reasoning", "summary": []},
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}],
            },
        ],
        "usage": usage
        or {
            "input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 15,
            "input_tokens_details": {"cached_tokens": 3},
            "output_tokens_details": {"reasoning_tokens": 1},
        },
    }
    if incomplete_reason:
        payload["incomplete_details"] = {"reason": incomplete_reason}
    return payload


def anthropic_payload(
    blocks: list[dict] | None = None,
    *,
    stop_reason: str = "end_turn",
    usage: dict | None = None,
) -> dict:
    return {
        "id": "msg-test",
        "type": "message",
        "role": "assistant",
        "model": "test-model",
        "content": blocks
        if blocks is not None
        else [
            {"type": "thinking", "thinking": "ignored reasoning"},
            {"type": "text", "text": "[BLK:0]\n"},
            {"type": "text", "text": "测试译文"},
        ],
        "stop_reason": stop_reason,
        "usage": usage
        or {
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_read_input_tokens": 4,
            "cache_creation_input_tokens": 1,
        },
    }


def gemini_payload(
    parts: list[dict] | None = None,
    *,
    finish_reason: str = "STOP",
    usage: dict | None = None,
) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": parts
                    if parts is not None
                    else [
                        {"text": "[BLK:0]\n"},
                        {"text": "ignored thought", "thought": True},
                        {"text": "测试译文"},
                    ],
                },
                "finishReason": finish_reason,
            }
        ],
        "usageMetadata": usage
        or {
            "promptTokenCount": 8,
            "candidatesTokenCount": 6,
            "totalTokenCount": 14,
            "thoughtsTokenCount": 2,
        },
    }


class ApiClientTestBase(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(
            os.environ,
            {
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "HTTP_PROXY": "",
                "HTTPS_PROXY": "",
                "ALL_PROXY": "",
                "http_proxy": "",
                "https_proxy": "",
                "all_proxy": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.stub = ApiStubServer()
        self.addCleanup(self.stub.close)

    def make_client(self, *, protocol: str = PROTOCOL_OPENAI_CHAT, **overrides) -> ApiClient:
        options = {
            "api_key": SECRET,
            "base_url": self.stub.base_url,
            "model": "test-model",
            "temperature": 0.35,
            "max_output_tokens": 64,
            "timeout_seconds": 10,
            "retries": 0,
            "protocol": protocol,
            "provider": "custom",
            "max_retry_wait_seconds": 60,
            # Keep these protocol-shape tests on the legacy auto request
            # shape; the default high thinking mode is covered in
            # test_reasoning.py.
            "reasoning_mode": "auto",
        }
        options.update(overrides)
        client = ApiClient(**options)
        self.addCleanup(client.close)
        return client


class ProtocolShapeTests(ApiClientTestBase):
    def test_openai_chat_request_and_usage(self) -> None:
        self.stub.queue(200, chat_payload())
        client = self.make_client()
        self.assertEqual(client.complete("系统提示", "用户提示"), "[BLK:0]\n测试译文")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["prompt_tokens"], 12)
        self.assertEqual(client.usage["completion_tokens"], 7)
        self.assertEqual(client.usage["total_tokens"], 19)
        record = self.stub.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/chat/completions")
        self.assertEqual(record["headers"]["authorization"], f"Bearer {SECRET}")
        self.assertEqual(record["body"]["model"], "test-model")
        self.assertEqual(record["body"]["temperature"], 0.35)
        self.assertEqual(record["body"]["max_tokens"], 64)
        self.assertEqual(record["body"]["messages"][0], {"role": "system", "content": "系统提示"})
        self.assertEqual(record["body"]["messages"][1], {"role": "user", "content": "用户提示"})
        self.assertNotIn("thinking", record["body"])

    def test_openai_responses_request_parse_and_usage(self) -> None:
        self.stub.queue(200, responses_payload())
        client = self.make_client(protocol=PROTOCOL_OPENAI_RESPONSES)
        self.assertEqual(client.complete("系统提示", "用户提示"), "[BLK:0]\n测试译文")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["prompt_tokens"], 10)
        self.assertEqual(client.usage["completion_tokens"], 5)
        self.assertEqual(client.usage["total_tokens"], 15)
        self.assertEqual(client.usage["prompt_cache_hit_tokens"], 3)
        self.assertEqual(client.usage["reasoning_tokens"], 1)
        record = self.stub.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/responses")
        self.assertEqual(record["headers"]["authorization"], f"Bearer {SECRET}")
        body = record["body"]
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["instructions"], "系统提示")
        self.assertEqual(body["input"][0]["role"], "user")
        self.assertEqual(body["input"][0]["content"][0], {"type": "input_text", "text": "用户提示"})
        self.assertEqual(body["max_output_tokens"], 64)
        self.assertEqual(body["temperature"], 0.35)

    def test_anthropic_messages_request_parse_and_usage(self) -> None:
        self.stub.queue(200, anthropic_payload())
        client = self.make_client(protocol=PROTOCOL_ANTHROPIC_MESSAGES)
        self.assertEqual(client.complete("系统提示", "用户提示"), "[BLK:0]\n测试译文")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["prompt_tokens"], 15)
        self.assertEqual(client.usage["completion_tokens"], 5)
        self.assertEqual(client.usage["total_tokens"], 20)
        self.assertEqual(client.usage["prompt_cache_hit_tokens"], 4)
        self.assertEqual(client.usage["prompt_cache_miss_tokens"], 1)
        record = self.stub.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1/messages")
        self.assertEqual(record["headers"]["x-api-key"], SECRET)
        self.assertEqual(record["headers"]["anthropic-version"], "2023-06-01")
        self.assertNotIn("authorization", record["headers"])
        body = record["body"]
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["system"], "系统提示")
        self.assertEqual(body["messages"], [{"role": "user", "content": "用户提示"}])
        self.assertEqual(body["max_tokens"], 64)
        self.assertEqual(body["temperature"], 0.35)
        self.assertNotIn("thinking", body)

    def test_gemini_request_parse_and_usage(self) -> None:
        self.stub.queue(200, gemini_payload())
        client = self.make_client(
            protocol=PROTOCOL_GOOGLE_GEMINI,
            base_url=self.stub.base_url + "/v1beta",
            model="gemini-2.5-flash",
        )
        self.assertEqual(client.complete("系统提示", "用户提示"), "[BLK:0]\n测试译文")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["prompt_tokens"], 8)
        self.assertEqual(client.usage["completion_tokens"], 6)
        self.assertEqual(client.usage["total_tokens"], 14)
        self.assertEqual(client.usage["reasoning_tokens"], 2)
        record = self.stub.requests[0]
        self.assertEqual(record["method"], "POST")
        self.assertEqual(record["path"], "/v1beta/models/gemini-2.5-flash:generateContent")
        self.assertEqual(record["headers"]["x-goog-api-key"], SECRET)
        body = record["body"]
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "系统提示")
        self.assertEqual(body["contents"][0]["parts"][0]["text"], "用户提示")
        self.assertEqual(body["generationConfig"]["maxOutputTokens"], 64)
        self.assertEqual(body["generationConfig"]["temperature"], 0.35)

    def test_history_is_sent_as_native_multi_turn_messages_for_all_protocols(self) -> None:
        history = [
            {"role": "user", "content": "源文一"},
            {"role": "assistant", "content": "[BLK:0]\n译文一"},
        ]
        payloads = {
            PROTOCOL_OPENAI_CHAT: chat_payload(),
            PROTOCOL_OPENAI_RESPONSES: responses_payload(),
            PROTOCOL_ANTHROPIC_MESSAGES: anthropic_payload(),
            PROTOCOL_GOOGLE_GEMINI: gemini_payload(),
        }
        for protocol, payload in payloads.items():
            with self.subTest(protocol=protocol):
                self.stub.queue(200, payload)
                client = self.make_client(protocol=protocol)
                client.complete("系统", "当前用户提示", history=history)
                body = self.stub.requests[-1]["body"]
                if protocol == PROTOCOL_OPENAI_CHAT:
                    self.assertEqual(
                        [(item["role"], item["content"]) for item in body["messages"]],
                        [
                            ("system", "系统"),
                            ("user", "源文一"),
                            ("assistant", "[BLK:0]\n译文一"),
                            ("user", "当前用户提示"),
                        ],
                    )
                elif protocol == PROTOCOL_OPENAI_RESPONSES:
                    self.assertEqual(
                        [item["role"] for item in body["input"]],
                        ["user", "assistant", "user"],
                    )
                    self.assertEqual(
                        body["input"][1]["content"][0],
                        {"type": "output_text", "text": "[BLK:0]\n译文一"},
                    )
                    self.assertEqual(body["input"][2]["content"][0]["text"], "当前用户提示")
                elif protocol == PROTOCOL_ANTHROPIC_MESSAGES:
                    self.assertEqual(
                        [(item["role"], item["content"]) for item in body["messages"]],
                        [
                            ("user", "源文一"),
                            ("assistant", "[BLK:0]\n译文一"),
                            ("user", "当前用户提示"),
                        ],
                    )
                else:
                    self.assertEqual(
                        [item["role"] for item in body["contents"]],
                        ["user", "model", "user"],
                    )
                    self.assertEqual(
                        body["contents"][1]["parts"][0]["text"], "[BLK:0]\n译文一"
                    )

    def test_truncation_raises_response_truncated_for_all_protocols(self) -> None:
        totals = {
            PROTOCOL_OPENAI_CHAT: 19,
            PROTOCOL_OPENAI_RESPONSES: 15,
            PROTOCOL_ANTHROPIC_MESSAGES: 20,
            PROTOCOL_GOOGLE_GEMINI: 14,
        }
        cases = {
            PROTOCOL_OPENAI_CHAT: chat_payload("[BLK:0]\n半截", finish_reason="length"),
            PROTOCOL_OPENAI_RESPONSES: responses_payload(
                "[BLK:0]\n半截", status="incomplete", incomplete_reason="max_output_tokens"
            ),
            PROTOCOL_ANTHROPIC_MESSAGES: anthropic_payload(
                [{"type": "text", "text": "[BLK:0]\n半截"}], stop_reason="max_tokens"
            ),
            PROTOCOL_GOOGLE_GEMINI: gemini_payload(
                [{"text": "[BLK:0]\n半截"}], finish_reason="MAX_TOKENS"
            ),
        }
        for protocol, payload in cases.items():
            with self.subTest(protocol=protocol):
                self.stub.queue(200, payload)
                client = self.make_client(protocol=protocol)
                with self.assertRaises(ResponseTruncated):
                    client.complete("系统", "用户")
                self.assertEqual(client.calls, 0)
                self.assertEqual(client.usage["total_tokens"], totals[protocol])

    def test_deepseek_thinking_is_disabled_by_explicit_auto(self) -> None:
        cases = {
            PROTOCOL_OPENAI_CHAT: chat_payload(),
            PROTOCOL_OPENAI_RESPONSES: responses_payload(),
            PROTOCOL_ANTHROPIC_MESSAGES: anthropic_payload(),
        }
        for protocol, payload in cases.items():
            with self.subTest(protocol=protocol):
                self.stub.queue(200, payload)
                client = self.make_client(
                    protocol=protocol, provider="deepseek", temperature=1.7
                )
                self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
                body = self.stub.requests[-1]["body"]
                if protocol == PROTOCOL_OPENAI_CHAT:
                    self.assertEqual(body["thinking"], {"type": "disabled"})
                    self.assertEqual(body["temperature"], 1.7)
                elif protocol == PROTOCOL_OPENAI_RESPONSES:
                    self.assertEqual(body["reasoning"], {"effort": "none"})
                else:
                    self.assertEqual(body["thinking"], {"type": "disabled"})
                    # DeepSeek's Anthropic-compatible endpoint accepts 0..2.
                    self.assertEqual(body["temperature"], 1.7)

    def test_official_anthropic_temperature_is_clamped(self) -> None:
        self.stub.queue(200, anthropic_payload())
        client = self.make_client(
            protocol=PROTOCOL_ANTHROPIC_MESSAGES, provider="anthropic", temperature=1.9
        )
        client.complete("系统", "用户")
        self.assertEqual(self.stub.requests[-1]["body"]["temperature"], 1.0)


class RetryTests(ApiClientTestBase):
    def test_parse_retry_after_values(self) -> None:
        self.assertEqual(parse_retry_after("2"), 2.0)
        self.assertEqual(parse_retry_after("0.5"), 0.5)
        self.assertEqual(parse_retry_after("-4"), 0.0)
        self.assertIsNone(parse_retry_after("not-a-date"))
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after(float("inf")))
        future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
        parsed = parse_retry_after(future)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertGreater(parsed, 25.0)
        self.assertLessEqual(parsed, 31.0)
        past = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=30), usegmt=True)
        self.assertEqual(parse_retry_after(past), 0.0)

    def test_retry_delay_cap_jitter_and_fallback(self) -> None:
        class FakeFailure(Exception):
            pass

        failure = FakeFailure()
        failure.status_code = 429  # type: ignore[attr-defined]
        failure.headers = {"Retry-After": "3600"}  # type: ignore[attr-defined]
        with mock.patch("novel_translator.api_client.random.uniform", return_value=0.0):
            self.assertEqual(
                retry_delay_seconds(failure, 0, max_wait_seconds=60), 60.0
            )
        failure.headers = {"Retry-After": "7"}  # type: ignore[attr-defined]
        with mock.patch("novel_translator.api_client.random.uniform", return_value=0.35):
            delay = retry_delay_seconds(failure, 0, max_wait_seconds=60)
            self.assertAlmostEqual(delay, 7.35)
        failure.headers = {  # type: ignore[attr-defined]
            "retry-after": format_datetime(
                datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True
            )
        }
        with mock.patch("novel_translator.api_client.random.uniform", return_value=0.0):
            self.assertEqual(retry_delay_seconds(failure, 0, max_wait_seconds=30), 30.0)
        failure.headers = {}  # type: ignore[attr-defined]
        failure.status_code = 500  # type: ignore[attr-defined]
        with mock.patch("novel_translator.api_client.random.uniform", return_value=0.0):
            self.assertEqual(retry_delay_seconds(failure, 0), 5.0)
            self.assertEqual(retry_delay_seconds(failure, 1), 10.0)
            self.assertEqual(
                retry_delay_seconds(failure, 99, max_wait_seconds=12), 12.0
            )
            self.assertEqual(retry_delay_seconds(failure, 0, max_wait_seconds=0), 0.0)

    def test_429_retry_after_numeric_is_used_and_logged(self) -> None:
        self.stub.queue(
            429,
            {"error": {"message": "slow down", "type": "rate_limit_error"}},
            headers={"Retry-After": "7"},
        )
        self.stub.queue(200, chat_payload())
        sleep = mock.Mock()
        logs: list[str] = []
        with mock.patch("novel_translator.api_client.time.sleep", sleep), mock.patch(
            "novel_translator.api_client.random.uniform", return_value=0.0
        ):
            client = self.make_client(retries=1, on_log=logs.append)
            self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
        self.assertEqual(sleep.call_args_list, [mock.call(7.0)])
        self.assertEqual(client.calls, 1)
        self.assertEqual(len(self.stub.requests), 2)
        self.assertTrue(any("rate_limit" in line and "重试" in line for line in logs))
        self.assertTrue(all(SECRET not in line for line in logs))

    def test_retry_after_cap_applies_in_real_retry(self) -> None:
        self.stub.queue(
            429,
            {"error": {"message": "slow down", "type": "rate_limit_error"}},
            headers={"Retry-After": "3600"},
        )
        self.stub.queue(200, chat_payload())
        sleep = mock.Mock()
        with mock.patch("novel_translator.api_client.time.sleep", sleep), mock.patch(
            "novel_translator.api_client.random.uniform", return_value=0.0
        ):
            client = self.make_client(retries=1, max_retry_wait_seconds=5)
            client.complete("系统", "用户")
        self.assertEqual(sleep.call_args_list, [mock.call(5.0)])

    def test_empty_response_retries_then_succeeds(self) -> None:
        self.stub.queue(200, {"choices": []})
        self.stub.queue(200, chat_payload())
        sleep = mock.Mock()
        logs: list[str] = []
        with mock.patch("novel_translator.api_client.time.sleep", sleep):
            client = self.make_client(retries=1, on_log=logs.append)
            self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
        self.assertEqual(len(self.stub.requests), 2)
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["total_tokens"], 19)
        self.assertEqual(len(sleep.call_args_list), 1)
        self.assertTrue(any("empty_response" in line for line in logs))

    def test_empty_answer_still_counts_billed_usage(self) -> None:
        self.stub.queue(
            200,
            chat_payload(
                "",
                usage={"prompt_tokens": 4, "completion_tokens": 0, "total_tokens": 4},
            ),
        )
        self.stub.queue(200, chat_payload())
        with mock.patch("novel_translator.api_client.time.sleep", mock.Mock()):
            client = self.make_client(retries=1)
            self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
        self.assertEqual(client.usage["total_tokens"], 23)

    def test_non_json_200_is_retried(self) -> None:
        self.stub.queue(200, body="<html>gateway error</html>", headers={"Content-Type": "text/html"})
        self.stub.queue(200, chat_payload())
        sleep = mock.Mock()
        logs: list[str] = []
        with mock.patch("novel_translator.api_client.time.sleep", sleep):
            client = self.make_client(retries=1, on_log=logs.append)
            self.assertEqual(client.complete("系统", "用户"), "[BLK:0]\n测试译文")
        self.assertEqual(len(self.stub.requests), 2)
        self.assertTrue(any("bad_response" in line for line in logs))

    def test_cancel_before_request_and_during_retry_wait(self) -> None:
        stop = threading.Event()
        stop.set()
        client = self.make_client(retries=1, stop_event=stop)
        with self.assertRaises(PipelineCancelled):
            client.complete("系统", "用户")
        self.assertEqual(self.stub.requests, [])

        stop.clear()
        self.stub.queue(
            429, {"error": {"message": "slow", "type": "rate_limit_error"}}
        )
        client = self.make_client(retries=1, stop_event=stop, max_retry_wait_seconds=60)
        timer = threading.Timer(0.1, stop.set)
        timer.start()
        try:
            started = time.perf_counter()
            with self.assertRaises(PipelineCancelled):
                client.complete("系统", "用户")
            elapsed = time.perf_counter() - started
        finally:
            timer.cancel()
        self.assertEqual(len(self.stub.requests), 1)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(client.calls, 0)


class ErrorClassificationTests(ApiClientTestBase):
    def test_http_error_kinds_and_redaction(self) -> None:
        cases = [
            (
                401,
                {"error": {"message": f"invalid key {SECRET}", "type": "authentication_error"}},
                "auth",
                False,
                "认证",
            ),
            (402, {"error": {"message": "Insufficient Balance"}}, "quota", False, "余额"),
            (
                429,
                {"error": {"message": "rate limit exceeded", "type": "rate_limit_error"}},
                "rate_limit",
                True,
                "限流",
            ),
            (404, {"error": {"message": "Not Found"}}, "model_not_found", False, "模型"),
            (
                400,
                {"error": {"message": "Model Not Exist", "code": "model_not_found"}},
                "model_not_found",
                False,
                "模型",
            ),
            (
                400,
                {"error": {"message": "API key not valid. Please pass a valid API key."}},
                "auth",
                False,
                "认证",
            ),
            (422, {"error": {"message": "invalid temperature"}}, "bad_request", False, "参数"),
            (403, {"error": {"message": "forbidden"}}, "auth", False, "认证"),
            (500, {"error": {"message": "server exploded"}}, "server", True, "服务端"),
            (
                429,
                {"error": {"message": "You exceeded your current quota", "code": "insufficient_quota"}},
                "quota",
                False,
                "配额",
            ),
        ]
        for status, payload, kind, retryable, keyword in cases:
            with self.subTest(status=status, kind=kind):
                before = len(self.stub.requests)
                self.stub.queue(status, payload)
                client = self.make_client(retries=0)
                with self.assertRaises(ApiError) as context:
                    client.complete("系统", "用户")
                error = context.exception
                self.assertEqual(error.kind, kind)
                self.assertEqual(error.retryable, retryable)
                self.assertEqual(error.status, status)
                self.assertIn(keyword, str(error))
                self.assertNotIn(SECRET, str(error))
                self.assertEqual(len(self.stub.requests) - before, 1)

    def test_network_error_is_classified_and_retried(self) -> None:
        stub = ApiStubServer()
        base_url = stub.base_url
        stub.close()
        client = ApiClient(
            SECRET,
            base_url=base_url,
            model="test-model",
            protocol=PROTOCOL_OPENAI_CHAT,
            provider="custom",
            retries=0,
            timeout_seconds=3,
        )
        self.addCleanup(client.close)
        with self.assertRaises(ApiError) as context:
            client.complete("系统", "用户")
        self.assertEqual(context.exception.kind, "network")
        self.assertTrue(context.exception.retryable)
        self.assertIn("网络", str(context.exception))
        self.assertNotIn(SECRET, str(context.exception))

    def test_timeout_error_is_classified(self) -> None:
        client = self.make_client(retries=0)
        with mock.patch.object(
            client._client, "request", side_effect=httpx.ReadTimeout("timed out")
        ):
            with self.assertRaises(ApiError) as context:
                client.complete("系统", "用户")
        self.assertEqual(context.exception.kind, "timeout")
        self.assertTrue(context.exception.retryable)

    def test_auth_error_is_not_retried(self) -> None:
        self.stub.queue(401, {"error": {"message": "bad key", "type": "authentication_error"}})
        sleep = mock.Mock()
        with mock.patch("novel_translator.api_client.time.sleep", sleep):
            client = self.make_client(retries=3)
            with self.assertRaises(ApiError) as context:
                client.complete("系统", "用户")
        self.assertEqual(context.exception.kind, "auth")
        self.assertEqual(len(self.stub.requests), 1)
        sleep.assert_not_called()


class ModelsAndProbeTests(ApiClientTestBase):
    def test_list_models_openai_protocols(self) -> None:
        for protocol in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
            with self.subTest(protocol=protocol):
                self.stub.queue(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {"id": "model-b", "name": "Model B", "owned_by": "acme", "context_window": 1000, "max_output_tokens": 100},
                            {"id": "model-a"},
                            {"id": "model-b"},
                        ],
                    },
                )
                client = self.make_client(protocol=protocol)
                models = client.list_models()
                self.assertEqual([item["id"] for item in models], ["model-a", "model-b"])
                self.assertEqual(models[0]["name"], "model-a")
                self.assertEqual(models[1]["name"], "Model B")
                self.assertEqual(models[1]["context_window"], 1000)
                record = self.stub.requests[-1]
                self.assertEqual(record["method"], "GET")
                self.assertEqual(record["path"], "/models")
                self.assertEqual(record["headers"]["authorization"], f"Bearer {SECRET}")
                self.assertIsNone(record["body"])

    def test_list_models_openai_v1_base_url(self) -> None:
        self.stub.queue(200, {"object": "list", "data": [{"id": "gpt-x"}]})
        client = self.make_client(base_url=self.stub.base_url + "/v1")
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["gpt-x"])
        self.assertEqual(self.stub.requests[-1]["path"], "/v1/models")

    def test_list_models_anthropic(self) -> None:
        self.stub.queue(
            200,
            {
                "data": [
                    {"id": "claude-x", "display_name": "Claude X", "type": "model"},
                    {"id": "claude-a", "display_name": "Claude A"},
                ],
                "has_more": False,
            },
        )
        client = self.make_client(protocol=PROTOCOL_ANTHROPIC_MESSAGES, provider="anthropic")
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["claude-a", "claude-x"])
        self.assertEqual(models[1]["name"], "Claude X")
        record = self.stub.requests[-1]
        self.assertEqual(record["method"], "GET")
        self.assertEqual(record["path"], "/v1/models?limit=1000")
        self.assertEqual(record["headers"]["x-api-key"], SECRET)
        self.assertEqual(record["headers"]["anthropic-version"], "2023-06-01")

    def test_list_models_gemini_filters_non_generate_content(self) -> None:
        self.stub.queue(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-pro",
                        "displayName": "Gemini Pro",
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                        "inputTokenLimit": 2000,
                        "outputTokenLimit": 100,
                    },
                    {
                        "name": "models/embedding-001",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            },
        )
        client = self.make_client(
            protocol=PROTOCOL_GOOGLE_GEMINI,
            provider="google",
            base_url=self.stub.base_url + "/v1beta",
        )
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["gemini-pro"])
        self.assertEqual(models[0]["name"], "Gemini Pro")
        self.assertEqual(models[0]["context_window"], 2000)
        self.assertEqual(models[0]["max_output_tokens"], 100)
        record = self.stub.requests[-1]
        self.assertEqual(record["path"], "/v1beta/models?pageSize=1000")
        self.assertEqual(record["headers"]["x-goog-api-key"], SECRET)

    def test_list_models_404_is_models_unavailable(self) -> None:
        self.stub.queue(404, {"error": {"message": "Not Found"}})
        client = self.make_client()
        with self.assertRaises(ApiError) as context:
            client.list_models()
        self.assertEqual(context.exception.kind, "models_unavailable")
        self.assertFalse(context.exception.retryable)
        self.assertIn("手动", str(context.exception))

    def test_deepseek_models_use_root_bearer_even_with_anthropic_protocol(self) -> None:
        self.stub.queue(200, {"object": "list", "data": [{"id": "deepseek-flash"}]})
        client = self.make_client(
            protocol=PROTOCOL_ANTHROPIC_MESSAGES,
            provider="deepseek",
            base_url=self.stub.base_url + "/anthropic",
        )
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["deepseek-flash"])
        record = self.stub.requests[-1]
        self.assertEqual(record["path"], "/models")
        self.assertEqual(record["headers"]["authorization"], f"Bearer {SECRET}")
        self.assertNotIn("x-api-key", record["headers"])

    def test_model_list_pagination_for_anthropic_and_gemini(self) -> None:
        self.stub.queue(
            200,
            {"data": [{"id": "claude-a"}], "has_more": True, "last_id": "claude-a"},
        )
        self.stub.queue(
            200,
            {"data": [{"id": "claude-b"}], "has_more": False, "last_id": "claude-b"},
        )
        client = self.make_client(protocol=PROTOCOL_ANTHROPIC_MESSAGES, provider="anthropic")
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["claude-a", "claude-b"])
        self.assertEqual(
            [record["path"] for record in self.stub.requests[-2:]],
            ["/v1/models?limit=1000", "/v1/models?limit=1000&after_id=claude-a"],
        )

        self.stub.queue(
            200,
            {"models": [{"name": "models/gemini-a"}], "nextPageToken": "next"},
        )
        self.stub.queue(200, {"models": [{"name": "models/gemini-b"}]})
        client = self.make_client(
            protocol=PROTOCOL_GOOGLE_GEMINI,
            provider="google",
            base_url=self.stub.base_url + "/v1beta",
        )
        models = client.list_models()
        self.assertEqual([item["id"] for item in models], ["gemini-a", "gemini-b"])
        self.assertEqual(
            [record["path"] for record in self.stub.requests[-2:]],
            [
                "/v1beta/models?pageSize=1000",
                "/v1beta/models?pageSize=1000&pageToken=next",
            ],
        )

    def test_list_models_bad_shape_raises_bad_response(self) -> None:
        self.stub.queue(200, {"object": "list"})
        client = self.make_client()
        with self.assertRaises(ApiError) as context:
            client.list_models()
        self.assertEqual(context.exception.kind, "bad_response")

    def test_probe_sends_tiny_request_and_accepts_truncated(self) -> None:
        self.stub.queue(200, chat_payload("", finish_reason="length"))
        client = self.make_client(retries=3)
        result = client.probe()
        self.assertTrue(result["connected"])
        self.assertEqual(result["provider"], "custom")
        self.assertEqual(result["protocol"], PROTOCOL_OPENAI_CHAT)
        self.assertEqual(result["model"], "test-model")
        self.assertEqual(result["base_url"], self.stub.base_url)
        self.assertGreaterEqual(result["latency_ms"], 0)
        self.assertEqual(client.calls, 0)
        self.assertEqual(client.usage["total_tokens"], 0)
        self.assertEqual(len(self.stub.requests), 1)
        body = self.stub.requests[0]["body"]
        self.assertLessEqual(body["max_tokens"], 32)
        self.assertLessEqual(body["max_tokens"], client.max_output_tokens)
        self.assertEqual(len(body["messages"]), 2)

    def test_probe_validates_each_protocol_shape(self) -> None:
        cases = {
            PROTOCOL_OPENAI_CHAT: chat_payload("OK"),
            PROTOCOL_OPENAI_RESPONSES: responses_payload("OK"),
            PROTOCOL_ANTHROPIC_MESSAGES: anthropic_payload([{"type": "text", "text": "OK"}]),
            PROTOCOL_GOOGLE_GEMINI: gemini_payload([{"text": "OK"}]),
        }
        for protocol, payload in cases.items():
            with self.subTest(protocol=protocol):
                self.stub.queue(200, payload)
                client = self.make_client(protocol=protocol)
                self.assertTrue(client.probe()["connected"])

    def test_probe_model_not_found(self) -> None:
        self.stub.queue(404, {"error": {"message": "model not found", "code": "model_not_found"}})
        client = self.make_client()
        with self.assertRaises(ApiError) as context:
            client.probe()
        self.assertEqual(context.exception.kind, "model_not_found")
        self.assertIn("模型", str(context.exception))

    def test_usage_is_accumulated_over_calls(self) -> None:
        self.stub.queue(200, chat_payload(usage={"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}))
        self.stub.queue(200, chat_payload(usage={"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}))
        client = self.make_client()
        client.complete("a", "b")
        client.complete("c", "d")
        self.assertEqual(client.calls, 2)
        self.assertEqual(client.usage["prompt_tokens"], 12)
        self.assertEqual(client.usage["completion_tokens"], 23)
        self.assertEqual(client.usage["total_tokens"], 35)

    def test_convenience_helpers_never_save_or_leak(self) -> None:
        config = AppConfig()
        config.api.provider = "custom"
        config.api.protocol = PROTOCOL_OPENAI_CHAT
        config.api.base_url = self.stub.base_url
        config.api.model = "test-model"
        config.api.timeout_seconds = 15
        self.stub.queue(200, chat_payload("OK"))
        result = test_api_connection(config, SECRET)
        self.assertTrue(result["connected"])
        self.assertNotIn(SECRET, str(result))
        self.stub.queue(200, {"data": [{"id": "m1"}, {"id": "m2"}]})
        listing = list_api_models(config, SECRET)
        self.assertEqual([item["id"] for item in listing["models"]], ["m1", "m2"])
        self.assertEqual(listing["provider"], "custom")
        self.assertNotIn(SECRET, str(listing))

        missing = AppConfig().normalize()
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            with self.assertRaises(ApiError) as context:
                test_api_connection(missing)
        self.assertEqual(context.exception.kind, "auth")
        self.assertIn("API Key", str(context.exception))


if __name__ == "__main__":
    unittest.main()
