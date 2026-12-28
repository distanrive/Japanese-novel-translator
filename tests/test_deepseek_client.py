from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from novel_translator.errors import ResponseTruncated, TranslationError
from novel_translator.translator import DeepSeekClient


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.requests.append(json.loads(body.decode("utf-8")))
        self.server.call_count += 1
        if self.server.fail_status and self.server.call_count == 1:
            payload = {"error": {"message": "simulated server failure", "type": "server_error"}}
            self._send(self.server.fail_status, payload)
            return
        payload = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": self.server.content},
                    "finish_reason": self.server.finish_reason,
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
        }
        self._send(200, payload)

    def _send(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # keep test output quiet
        return


class DeepSeekClientTests(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(
            os.environ,
            {
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "HTTP_PROXY": "",
                "HTTPS_PROXY": "",
                "ALL_PROXY": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.requests = []
        self.server.call_count = 0
        self.server.fail_status = 0
        self.server.content = "[BLK:0]\n测试"
        self.server.finish_reason = "stop"
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def make_client(self, *, retries: int = 0) -> DeepSeekClient:
        return DeepSeekClient(
            "sk-test",
            base_url=self.base_url,
            model="deepseek-flash",
            temperature=0.35,
            max_output_tokens=32,
            timeout_seconds=10,
            retries=retries,
        )

    def test_successful_completion_and_request_payload(self) -> None:
        client = self.make_client()
        self.addCleanup(client.close)
        text = client.complete("系统提示", "用户提示")
        self.assertEqual(text, "[BLK:0]\n测试")
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.usage["prompt_tokens"], 12)
        self.assertEqual(client.usage["total_tokens"], 19)
        request = self.server.requests[0]
        self.assertEqual(request["model"], "deepseek-flash")
        self.assertEqual(request["max_tokens"], 32)
        # The current default is max thinking: DeepSeek receives the thinking
        # switch plus effort, and sampling temperature is omitted.
        self.assertEqual(request["thinking"], {"type": "enabled"})
        self.assertEqual(request["reasoning_effort"], "max")
        self.assertNotIn("temperature", request)
        self.assertEqual(request["messages"][0], {"role": "system", "content": "系统提示"})
        self.assertEqual(request["messages"][1], {"role": "user", "content": "用户提示"})

    def test_length_finish_reason_raises_truncated(self) -> None:
        self.server.finish_reason = "length"
        client = self.make_client()
        self.addCleanup(client.close)
        with self.assertRaises(ResponseTruncated):
            client.complete("系统", "用户")
        self.assertEqual(client.calls, 0)

    def test_transient_500_is_retried(self) -> None:
        self.server.fail_status = 500
        client = self.make_client(retries=1)
        self.addCleanup(client.close)
        with mock.patch("novel_translator.translator.time.sleep", return_value=None):
            text = client.complete("系统", "用户")
        self.assertEqual(text, "[BLK:0]\n测试")
        self.assertEqual(self.server.call_count, 2)
        self.assertEqual(client.calls, 1)

    def test_authentication_error_is_not_retried(self) -> None:
        self.server.fail_status = 401
        client = self.make_client(retries=3)
        self.addCleanup(client.close)
        with mock.patch("novel_translator.translator.time.sleep", return_value=None):
            with self.assertRaises(TranslationError):
                client.complete("系统", "用户")
        self.assertEqual(self.server.call_count, 1)


if __name__ == "__main__":
    unittest.main()
