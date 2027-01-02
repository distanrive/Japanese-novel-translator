from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import websockets

from novel_translator.api_providers import PROVIDERS
from novel_translator.config import CONFIG_SCHEMA_VERSION
from tests.http_stub import ApiStubServer
from websockets.exceptions import ConnectionClosed

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "godot_gui" / "backend" / "main.py"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def auth_proof(token: str, kind: str, server_nonce: str, client_nonce: str) -> str:
    return hmac.new(
        token.encode("utf-8"),
        f"{kind}|{server_nonce}|{client_nonce}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


class GodotBackendProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        logging.getLogger("websockets").setLevel(logging.CRITICAL)
        self.temp_dir = tempfile.TemporaryDirectory(prefix="jnt_backend_test_")
        self.addCleanup(self.temp_dir.cleanup)
        self.config_path = Path(self.temp_dir.name) / "config.json"
        self.auth_token = "test-token-" + secrets.token_urlsafe(32)
        self.auth_nonce = secrets.token_hex(32)
        self.auth_token_path = Path(self.temp_dir.name) / "backend_auth.token"
        self.auth_token_path.write_text(self.auth_token, encoding="utf-8")
        self.backend_log = Path(self.temp_dir.name) / "backend.log"
        self.port = free_port()
        self.next_id = 0
        env = os.environ.copy()
        env["NOVEL_TRANSLATOR_CONFIG"] = str(self.config_path)
        # Empty-but-present so a developer's .env key cannot leak into tests.
        env["DEEPSEEK_API_KEY"] = ""
        for name in {name for spec in PROVIDERS for name in spec.env_vars} | {
            "NOVEL_TRANSLATOR_API_KEY",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        }:
            env[name] = ""
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        env["PYTHONUTF8"] = "1"
        self.process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(BACKEND),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--exit-with-last-client",
            "--linger-sec",
            "0.2",
            "--auth-token-file",
            str(self.auth_token_path),
            "--log-file",
            str(self.backend_log),
            cwd=str(ROOT),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        self.ws = None
        self.addAsyncCleanup(self._cleanup)
        for _ in range(100):
            try:
                self.ws = await websockets.connect(f"ws://127.0.0.1:{self.port}")
                break
            except OSError:
                await asyncio.sleep(0.05)
        if self.ws is None:
            self.fail("Godot backend did not start listening")
        messages = await self._recv_until(
            lambda item: item.get("type") == "auth_challenge"
        )
        self.server_nonce = messages[-1]["nonce"]
        client_nonce = secrets.token_hex(32)
        await self.ws.send(
            json.dumps(
                {
                    "type": "hello",
                    "nonce": client_nonce,
                    "proof": auth_proof(
                        self.auth_token, "client", self.server_nonce, client_nonce
                    ),
                }
            )
        )
        messages = await self._recv_until(lambda item: item.get("type") == "hello_ack")
        self.assertEqual(messages[-1]["type"], "hello_ack")
        self.assertEqual(messages[-1]["server"], "novel-translator-backend")
        self.assertEqual(messages[-1]["nonce"], client_nonce)
        self.assertEqual(messages[-1]["server_nonce"], self.server_nonce)
        self.assertEqual(
            messages[-1]["proof"],
            auth_proof(
                self.auth_token, "server", self.server_nonce, client_nonce
            ),
        )

    async def _cleanup(self) -> None:
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:  # noqa: BLE001 - best-effort test cleanup
                pass
            self.ws = None
        if self.process.returncode is None:
            try:
                await asyncio.wait_for(self.process.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()

    async def _recv_until(self, predicate, timeout: float = 10.0):
        received = []
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                self.fail(f"Timed out waiting for backend message; got {received[-3:]}")
            raw = await asyncio.wait_for(self.ws.recv(), remaining)
            message = json.loads(raw)
            received.append(message)
            if predicate(message):
                return received

    async def _challenge_on(self, ws) -> str:
        message = json.loads(await asyncio.wait_for(ws.recv(), 3))
        self.assertEqual(message.get("type"), "auth_challenge")
        return str(message["nonce"])

    def _client_hello(self, token: str, server_nonce: str) -> tuple[dict, str, str]:
        client_nonce = secrets.token_hex(32)
        return (
            {
                "type": "hello",
                "nonce": client_nonce,
                "proof": auth_proof(token, "client", server_nonce, client_nonce),
            },
            server_nonce,
            client_nonce,
        )

    async def _read_hello_ack(self, ws) -> dict:
        for _ in range(8):
            message = json.loads(await asyncio.wait_for(ws.recv(), 3))
            if message.get("type") == "hello_ack":
                return message
        self.fail("no hello_ack received")

    async def _command(self, cmd: str, args: dict | None = None, timeout: float = 10.0):
        self.next_id += 1
        command_id = self.next_id
        await self.ws.send(
            json.dumps(
                {
                    "type": "command",
                    "id": command_id,
                    "cmd": cmd,
                    "args": args or {},
                }
            )
        )
        messages = await self._recv_until(
            lambda item: item.get("type") == "ack" and item.get("id") == command_id,
            timeout=timeout,
        )
        ack = messages[-1]
        self.assertEqual(messages[-1]["type"], "ack")
        return ack, messages

    @staticmethod
    def _last(messages: list[dict], kind: str) -> dict:
        return [item for item in messages if item.get("type") == kind][-1]

    async def test_config_and_environment_probe(self) -> None:
        ack, messages = await self._command("config_get")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertFalse(config_data["has_key"])
        self.assertTrue(config_data["key_ok"])
        self.assertFalse(config_data["env_key"])
        self.assertEqual(config_data["config_path"], str(self.config_path))
        self.assertEqual(config_data["config"]["api"]["model"], "deepseek-flash")
        self.assertEqual(config_data["config"]["api"]["provider"], "deepseek")
        self.assertEqual(config_data["config"]["api"]["protocol"], "openai_chat")
        self.assertEqual(config_data["config"]["api"]["max_retry_wait_seconds"], 60)
        self.assertEqual(config_data["config"]["ocr"]["backend"], "ndlocr48")
        self.assertEqual(config_data["config"]["ocr"]["ndlocr48_device"], "auto")
        self.assertEqual(config_data["config"]["ocr"]["lanes"], 1)
        for retired in (
            "ndlocr_python",
            "device",
            "lang",
            "use_orientation",
            "auto_retry",
            "retry_timeout_seconds",
            "model_cache_dir",
        ):
            self.assertNotIn(retired, config_data["config"]["ocr"])
        self.assertEqual(config_data["config"]["translation"]["context_paragraphs"], 100)
        self.assertEqual(config_data["config"]["translation"]["max_source_chars"], 9000)
        self.assertEqual(config_data["config"]["translation"]["max_blocks"], 200)
        self.assertEqual(config_data["config"]["translation"]["concurrency"], 64)
        self.assertEqual(config_data["config"]["paragraph_merge"]["concurrency"], 64)
        self.assertEqual(config_data["config"]["api"]["max_output_tokens"], 65536)
        self.assertEqual(config_data["config"]["api"]["max_concurrency"], 256)
        self.assertFalse(config_data["config"]["translation"]["extract_glossary"])
        self.assertTrue(config_data["config"]["glossary_generation"]["enabled"])
        self.assertEqual(config_data["config"]["runtime"]["log_keep"], 20)
        provider_ids = {item["id"] for item in config_data["providers"]}
        self.assertEqual(provider_ids, {"deepseek"})
        self.assertEqual({item["id"] for item in config_data["protocols"]}, {"openai_chat"})
        self.assertEqual(config_data["stored_key_states"], {})
        self.assertEqual(config_data["env_key_providers"], [])

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {"temperature": 0.4},
                    "ocr": {
                        "backend": "paddle",
                        "device": "cpu",
                        "strict_gate": True,
                    },
                }
            },
        )
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertAlmostEqual(config_data["config"]["api"]["temperature"], 0.4)
        self.assertTrue(config_data["config"]["ocr"]["strict_gate"])
        # Legacy backend/device values from older clients are normalized or
        # ignored; 2.0.0 always stores the single ndlocr48 backend.
        self.assertEqual(config_data["config"]["ocr"]["backend"], "ndlocr48")
        self.assertNotIn("device", config_data["config"]["ocr"])
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertAlmostEqual(on_disk["api"]["temperature"], 0.4)
        self.assertTrue(on_disk["ocr"]["strict_gate"])

        ack, messages = await self._command("env_probe", timeout=30.0)
        self.assertTrue(ack["ok"])
        env_info = self._last(messages, "env_info")
        self.assertEqual(env_info.get("id"), ack["id"])
        self.assertEqual(Path(env_info["python"]).name.lower(), Path(sys.executable).name.lower())
        self.assertEqual(env_info["project_root"], str(ROOT))
        self.assertEqual(env_info["config_path"], str(self.config_path))
        self.assertEqual(env_info["version"], (ROOT / "version").read_text(encoding="utf-8").strip())
        self.assertNotEqual(env_info["websockets"], "未安装")
        self.assertIn("model_status", env_info)
        self.assertIn("models", env_info["model_status"])

        ack, messages = await self._command("config_restore")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertAlmostEqual(config_data["config"]["api"]["temperature"], 0.35)
        self.assertFalse(config_data["config"]["ocr"]["strict_gate"])
        self.assertEqual(config_data["config"]["ocr"]["backend"], "ndlocr48")

    async def test_filename_hint_library_config_roundtrip(self) -> None:
        ack, messages = await self._command("config_get")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        defaults = config_data["filename_hint_defaults"]
        self.assertIn("*cover*", defaults["cover"])
        self.assertIn("*fmatter*", defaults["illustration"])
        self.assertNotIn("*bookwalker*", defaults["blank"])
        self.assertEqual(config_data["config"]["filename_hints"], defaults)

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "filename_hints": {
                        "cover": ["  customcover ", "CUSTOMCOVER", ""],
                        "illustration": ["*カスタム*", "*custom*"],
                        "blank": ["*gallery*"],
                    }
                }
            },
        )
        self.assertTrue(ack["ok"], ack)
        config_data = self._last(messages, "config_data")
        hints = config_data["config"]["filename_hints"]
        self.assertEqual(hints["cover"], ["customcover"])
        self.assertEqual(hints["illustration"], ["*カスタム*", "*custom*"])
        self.assertEqual(hints["blank"], ["*gallery*"])
        self.assertEqual(hints["toc"], defaults["toc"])
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["filename_hints"]["blank"], ["*gallery*"])

        ack, _messages = await self._command(
            "config_set",
            {"config": {"filename_hints": {"cover": ["ok", 5]}}},
        )
        self.assertFalse(ack["ok"])
        self.assertIn("filename_hints.cover", ack["error"])
        error_message = self._last(_messages, "error")
        self.assertEqual(error_message.get("id"), ack["id"])
        self.assertEqual(error_message.get("cmd"), "config_set")
        unchanged = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(unchanged["filename_hints"]["cover"], ["customcover"])

        ack, messages = await self._command("config_restore")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertEqual(config_data["config"]["filename_hints"], defaults)

    async def test_total_concurrency_config_validation_and_model_bounds(self) -> None:
        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {"model": "deepseek-v4-pro", "max_concurrency": 401}
                }
            },
        )
        self.assertFalse(ack["ok"])
        self.assertIn("400", ack["error"])

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {"max_concurrency": 64},
                    "translation": {"concurrency": 64},
                }
            },
        )
        self.assertFalse(ack["ok"])
        self.assertIn("必须大于", ack["error"])

        # Neither rejected save may have changed the persisted configuration.
        ack, messages = await self._command("config_get")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertEqual(config_data["config"]["api"]["max_concurrency"], 256)
        self.assertEqual(config_data["config"]["api"]["model"], "deepseek-flash")

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {
                        "model": "deepseek-v4-pro",
                        "max_concurrency": 400,
                    },
                    "translation": {"concurrency": 64},
                    "paragraph_merge": {"concurrency": 64},
                }
            },
        )
        self.assertTrue(ack["ok"], ack)
        config_data = self._last(messages, "config_data")
        self.assertEqual(config_data["config"]["api"]["max_concurrency"], 400)
        self.assertEqual(config_data["config"]["api"]["model"], "deepseek-v4-pro")

        ack, _messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {"model": "deepseek-flash", "max_concurrency": 2001}
                }
            },
        )
        self.assertFalse(ack["ok"])
        self.assertIn("2000", ack["error"])

        ack, messages = await self._command("config_restore")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertEqual(config_data["config"]["api"]["max_concurrency"], 256)

    async def test_reasoning_and_paragraph_merge_config_roundtrip_and_job_guard(self) -> None:
        ack, messages = await self._command("config_get")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertEqual(config_data["config"]["api"]["reasoning_mode"], "max")
        self.assertEqual(config_data["config"]["api"]["reasoning_budget_tokens"], 0)
        self.assertEqual(config_data["config"]["ocr"]["ndlocr48_device"], "auto")
        self.assertFalse(config_data["config"]["paragraph_merge"]["enabled"])
        self.assertEqual(
            config_data["config"]["paragraph_merge"]["api_source"], "translation"
        )
        self.assertEqual(
            config_data["config"]["paragraph_merge"]["reasoning_mode"], "high"
        )
        self.assertEqual(
            [item["id"] for item in config_data["reasoning_modes"]],
            ["off", "low", "high", "max"],
        )
        self.assertTrue(config_data["config"]["glossary_generation"]["enabled"])

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {
                        "provider": "ollama",
                        "protocol": "anthropic_messages",
                        "base_url": "http://127.0.0.1:11434/v1",
                        "model": "qwen2.5:7b",
                        "reasoning_mode": "medium",
                        "reasoning_budget_tokens": 2048,
                    },
                    "glossary_generation": {"enabled": False},
                    "translation": {"concurrency": 32},
                    "ocr": {
                        "ndlocr48_device": "cpu",
                        "lanes": 2,
                        "retry_timeout_seconds": 45,
                    },
                    "paragraph_merge": {
                        "enabled": True,
                        "api_source": "secondary",
                        "provider": "openai",
                        "protocol": "openai_chat",
                        "base_url": "https://api.openai.com/v1",
                        "model": "merge-model",
                        "reasoning_mode": "low",
                        "reasoning_budget_tokens": 1024,
                        "batch_blocks": 20,
                        "concurrency": 12,
                    },
                }
            },
        )
        self.assertTrue(ack["ok"], ack)
        config_data = self._last(messages, "config_data")
        api_payload = config_data["config"]["api"]
        self.assertEqual(api_payload["provider"], "deepseek")
        self.assertEqual(api_payload["protocol"], "openai_chat")
        self.assertEqual(api_payload["base_url"], "https://api.deepseek.com")
        self.assertEqual(api_payload["model"], "deepseek-flash")
        self.assertEqual(config_data["config"]["api"]["reasoning_mode"], "high")
        self.assertEqual(config_data["config"]["api"]["reasoning_budget_tokens"], 0)
        self.assertFalse(config_data["config"]["glossary_generation"]["enabled"])
        self.assertEqual(config_data["config"]["translation"]["concurrency"], 32)
        self.assertEqual(config_data["config"]["ocr"]["ndlocr48_device"], "cpu")
        self.assertEqual(config_data["config"]["ocr"]["lanes"], 2)
        self.assertNotIn("retry_timeout_seconds", config_data["config"]["ocr"])
        merge_payload = config_data["config"]["paragraph_merge"]
        self.assertTrue(merge_payload["enabled"])
        self.assertEqual(merge_payload["api_source"], "secondary")
        self.assertEqual(merge_payload["provider"], "deepseek")
        self.assertEqual(merge_payload["protocol"], "openai_chat")
        self.assertEqual(merge_payload["base_url"], "https://api.deepseek.com")
        self.assertEqual(merge_payload["model"], "")
        self.assertEqual(merge_payload["reasoning_mode"], "low")
        self.assertEqual(merge_payload["reasoning_budget_tokens"], 0)
        self.assertEqual(merge_payload["batch_blocks"], 20)
        self.assertEqual(merge_payload["concurrency"], 12)
        self.assertNotIn("api_key", merge_payload)

        # The non-DeepSeek second model is cleared by normalization; with no
        # DeepSeek main key configured, job_start rejects before a worker.
        from PIL import Image

        book = Path(self.temp_dir.name) / "book"
        book.mkdir()
        Image.new("RGB", (32, 48), (255, 255, 255)).save(book / "001.jpg")
        ack, _messages = await self._command("job_start", {"path": str(book)})
        self.assertFalse(ack["ok"])
        self.assertIn("API Key", ack["error"])

    async def test_model_status_command_reports_manifest_without_network(self) -> None:
        # Default OCR is NDLOCR+48px. Point it at a guaranteed-missing venv so
        # the status is not-ready even when the developer's real venv exists.
        ack, _messages = await self._command(
            "config_set",
            {
                "config": {
                    "ocr": {
                        "ndlocr48_python": str(
                            Path(self.temp_dir.name) / "missing-models"
                        )
                    }
                }
            },
        )
        self.assertTrue(ack["ok"], ack)
        ack, messages = await self._command("model_status")
        self.assertTrue(ack["ok"], ack)
        result = ack["result"]
        self.assertIn("models", result)
        self.assertEqual(result.get("backend"), "ndlocr48")
        self.assertEqual(len(result["models"]), 5)
        self.assertFalse(result["ready"])
        self.assertTrue(result["official_models_dir"])

    async def test_unauthenticated_and_wrong_token_clients_cannot_run_commands(self) -> None:
        with self.assertRaises(ConnectionClosed):
            self.auth_token_path.write_text("overwritten-by-losing-launcher", encoding="utf-8")
            async with websockets.connect(f"ws://127.0.0.1:{self.port}") as extra:
                await self._challenge_on(extra)
                await extra.send(
                    json.dumps(
                        {
                            "type": "command",
                            "id": 999,
                            "cmd": "config_set",
                            "args": {
                                "config": {"api": {"model": "unauthorized-model"}},
                                "api_key": "sk-unauthorized",
                            },
                        }
                    )
                )
                error = json.loads(await asyncio.wait_for(extra.recv(), 3))
                self.assertEqual(error["type"], "error")
                self.assertIn("认证", error["message"])
                await asyncio.wait_for(extra.recv(), 3)

        with self.assertRaises(ConnectionClosed):
            async with websockets.connect(f"ws://127.0.0.1:{self.port}") as extra:
                server_nonce = await self._challenge_on(extra)
                hello, _server_nonce, _client_nonce = self._client_hello(
                    "wrong-" + self.auth_token, server_nonce
                )
                await extra.send(
                    json.dumps(hello)
                )
                error = json.loads(await asyncio.wait_for(extra.recv(), 3))
                self.assertEqual(error["type"], "error")
                self.assertNotIn(self.auth_token, error["message"])
                await asyncio.wait_for(extra.recv(), 3)
        self.assertEqual(self.auth_token_path.read_text(encoding="utf-8"), self.auth_token)

        self.assertFalse(self.config_path.exists())
        ack, _messages = await self._command("config_get")
        self.assertTrue(ack["ok"])
        self.assertEqual(ack.get("error_kind"), "")
        log_text = self.backend_log.read_text(encoding="utf-8", errors="replace")
        self.assertNotIn(self.auth_token, log_text)
        self.assertIn("认证失败", log_text)

    async def test_hello_without_valid_challenge_nonce_is_rejected(self) -> None:
        with self.assertRaises(ConnectionClosed):
            async with websockets.connect(f"ws://127.0.0.1:{self.port}") as extra:
                await self._challenge_on(extra)
                await extra.send(
                    json.dumps({"type": "hello", "nonce": "not-a-valid-proof"})
                )
                error = json.loads(await asyncio.wait_for(extra.recv(), 3))
                self.assertEqual(error["type"], "error")
                self.assertIn("认证失败", error["message"])
                await asyncio.wait_for(extra.recv(), 3)

    async def test_broken_config_is_visible_and_only_explicit_recover_overwrites(self) -> None:
        self.config_path.write_text("{broken json", encoding="utf-8")
        ack, messages = await self._command("config_get")
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["error_kind"], "config_invalid")
        event = self._last(messages, "config_error")
        self.assertEqual(event["path"], str(self.config_path))
        self.assertTrue(event["can_recover"])
        self.assertTrue(Path(event["backup_path"]).is_file())
        self.assertIn("config.json", ack["error"])
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), "{broken json")

        ack, _messages = await self._command(
            "config_set", {"config": {"api": {"model": "would-not-save"}}}
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), "{broken json")

        ack, messages = await self._command("config_recover")
        self.assertTrue(ack["ok"], ack)
        self.assertTrue(ack["result"]["recovered"])
        self.assertTrue(Path(ack["result"]["backup_path"]).is_file())
        self.assertTrue(self._last(messages, "config_data")["config"]["api"]["model"])
        self.assertEqual(
            json.loads(self.config_path.read_text(encoding="utf-8"))["schema_version"],
            CONFIG_SCHEMA_VERSION,
        )

    async def test_origin_must_be_loopback_when_present(self) -> None:
        with self.assertRaises(ConnectionClosed):
            async with websockets.connect(
                f"ws://127.0.0.1:{self.port}", origin="https://evil.example"
            ) as evil:
                message = json.loads(await asyncio.wait_for(evil.recv(), 3))
                self.assertEqual(message["type"], "error")
                await asyncio.wait_for(evil.recv(), 3)
        async with websockets.connect(
            f"ws://127.0.0.1:{self.port}", origin="http://localhost:5173"
        ) as local:
            server_nonce = await self._challenge_on(local)
            hello, _server_nonce, _client_nonce = self._client_hello(
                self.auth_token, server_nonce
            )
            await local.send(json.dumps(hello))
            ack = await self._read_hello_ack(local)
            self.assertEqual(ack["type"], "hello_ack")

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    async def test_deepseek_only_provider_keys_survive_restore(self) -> None:
        ack, messages = await self._command(
            "config_set_api_key", {"key": "sk-deepseek-one", "provider": "deepseek"}
        )
        self.assertTrue(ack["ok"])
        data = self._last(messages, "config_data")
        self.assertTrue(data["has_key"])
        self.assertTrue(data["stored_key_states"]["deepseek"]["ok"])

        ack, messages = await self._command(
            "config_set",
            {
                "config": {
                    "api": {
                        "provider": "openai",
                        "protocol": "anthropic_messages",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-4o-mini",
                    }
                }
            },
        )
        self.assertTrue(ack["ok"])
        data = self._last(messages, "config_data")
        self.assertEqual(data["config"]["api"]["provider"], "deepseek")
        self.assertEqual(data["config"]["api"]["protocol"], "openai_chat")
        self.assertEqual(data["config"]["api"]["base_url"], "https://api.deepseek.com")
        self.assertEqual(data["config"]["api"]["model"], "deepseek-flash")
        self.assertTrue(data["has_key"])
        self.assertEqual(set(data["stored_key_states"]), {"deepseek"})

        ack, messages = await self._command(
            "config_set_api_key", {"key": "sk-openai-two", "provider": "openai"}
        )
        self.assertFalse(ack["ok"])
        self.assertIn("DeepSeek", ack["error"])
        raw = self.config_path.read_text(encoding="utf-8")
        self.assertNotIn("sk-deepseek-one", raw)
        self.assertNotIn("sk-openai-two", raw)
        on_disk = json.loads(raw)
        self.assertEqual(set(on_disk["api"]["api_keys_encrypted"]), {"deepseek"})

        ack, messages = await self._command("config_restore")
        self.assertTrue(ack["ok"])
        data = self._last(messages, "config_data")
        self.assertEqual(data["config"]["api"]["provider"], "deepseek")
        self.assertTrue(data["has_key"])
        self.assertEqual(set(data["stored_key_states"]), {"deepseek"})

        ack, messages = await self._command(
            "config_clear_api_key", {"provider": "openai"}
        )
        self.assertFalse(ack["ok"])
        self.assertIn("DeepSeek", ack["error"])
        ack, messages = await self._command("config_clear_api_key")
        self.assertTrue(ack["ok"])
        data = self._last(messages, "config_data")
        self.assertFalse(data["has_key"])
        self.assertEqual(data["stored_key_states"], {})

    async def test_api_probe_and_models_use_draft_without_saving_or_jobs(self) -> None:
        stub = ApiStubServer()
        self.addCleanup(stub.close)
        draft = {
            "provider": "deepseek",
            "protocol": "openai_chat",
            "base_url": stub.base_url,
            "model": "deepseek-flash",
            "timeout_seconds": 15,
        }
        secret = "sk-draft-test-secret"

        stub.queue(
            200,
            {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )
        ack, messages = await self._command(
            "api_test_connection",
            {"api": draft, "key": secret},
            timeout=30.0,
        )
        self.assertTrue(ack["ok"], ack)
        result = ack["result"]
        self.assertTrue(result["connected"])
        self.assertEqual(result["provider"], "deepseek")
        self.assertEqual(result["protocol"], "openai_chat")
        self.assertEqual(result["model"], "deepseek-flash")
        self.assertIsInstance(result["latency_ms"], int)
        self.assertNotIn(secret, json.dumps(messages, ensure_ascii=False))
        self.assertFalse(self.config_path.exists())
        self.assertFalse(
            any(
                str(item.get("type", "")).startswith("job_")
                for item in messages
            )
        )
        request = stub.requests[-1]
        self.assertEqual(request["path"], "/chat/completions")
        self.assertEqual(request["headers"]["authorization"], f"Bearer {secret}")

        stub.queue(
            200,
            {
                "object": "list",
                "data": [
                    {"id": "model-b", "name": "Model B"},
                    {"id": "model-a"},
                ],
            },
        )
        ack, messages = await self._command(
            "api_list_models",
            {"api": draft, "key": secret},
            timeout=30.0,
        )
        self.assertTrue(ack["ok"], ack)
        result = ack["result"]
        self.assertEqual([item["id"] for item in result["models"]], ["model-a", "model-b"])
        self.assertEqual(result["provider"], "deepseek")
        self.assertNotIn(secret, json.dumps(messages, ensure_ascii=False))
        self.assertFalse(self.config_path.exists())
        self.assertEqual(stub.requests[-1]["path"], "/models")
        self.assertFalse(
            any(
                str(item.get("type", "")).startswith("job_")
                for item in messages
            )
        )

        stub.queue(
            401,
            {"error": {"message": f"invalid api key {secret}", "type": "authentication_error"}},
        )
        ack, messages = await self._command(
            "api_test_connection",
            {"api": draft, "key": secret},
            timeout=30.0,
        )
        self.assertFalse(ack["ok"])
        self.assertEqual(ack["error_kind"], "auth")
        self.assertIn("认证", ack["error"])
        self.assertNotIn(secret, ack["error"])
        self.assertFalse(self.config_path.exists())
        self.assertFalse(
            any(
                str(item.get("type", "")).startswith("job_")
                for item in messages
            )
        )

        # A saved key for the draft provider is used when the input field is empty.
        ack, _messages = await self._command(
            "config_set",
            {
                "config": {"api": draft},
                "api_key": secret,
            },
        )
        self.assertTrue(ack["ok"])
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["api"]["provider"], "deepseek")
        self.assertNotIn(secret, self.config_path.read_text(encoding="utf-8"))
        stub.queue(
            200,
            {
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "OK"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )
        ack, messages = await self._command(
            "api_test_connection", {"api": draft}, timeout=30.0
        )
        self.assertTrue(ack["ok"], ack)
        self.assertEqual(stub.requests[-1]["headers"]["authorization"], f"Bearer {secret}")
        self.assertFalse(
            any(
                str(item.get("type", "")).startswith("job_")
                for item in messages
            )
        )

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    async def test_api_key_dpapi_save_and_clear_roundtrip(self) -> None:
        ack, messages = await self._command(
            "config_set_api_key", {"key": "sk-test-one"}
        )
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertTrue(config_data["has_key"])
        self.assertTrue(config_data["key_ok"])
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        first_cipher = on_disk["api"]["api_key_encrypted"]
        self.assertTrue(first_cipher)
        self.assertNotIn("sk-test-one", self.config_path.read_text(encoding="utf-8"))

        ack, messages = await self._command(
            "config_set",
            {
                "config": {"api": {"temperature": 0.45}},
                "api_key": "sk-test-two",
            },
        )
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertTrue(config_data["has_key"])
        self.assertAlmostEqual(config_data["config"]["api"]["temperature"], 0.45)
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertNotEqual(on_disk["api"]["api_key_encrypted"], first_cipher)
        self.assertNotIn("sk-test-two", self.config_path.read_text(encoding="utf-8"))

        ack, messages = await self._command("config_restore")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertTrue(config_data["has_key"])
        self.assertAlmostEqual(config_data["config"]["api"]["temperature"], 0.35)

        ack, messages = await self._command("config_clear_api_key")
        self.assertTrue(ack["ok"])
        config_data = self._last(messages, "config_data")
        self.assertFalse(config_data["has_key"])
        on_disk = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["api"]["api_key_encrypted"], "")

    async def test_job_start_without_api_key_is_rejected_before_worker(self) -> None:
        ack, messages = await self._command(
            "job_start",
            {
                "path": str(ROOT / "examples" / "sample_book"),
                "parse_only": False,
                "force_ocr": True,
            },
        )
        self.assertFalse(ack["ok"])
        self.assertIn("API Key", ack["error"])
        status = self._last(messages, "job_status")
        self.assertEqual(status["status"], "error")
        finished = self._last(messages, "job_finished")
        self.assertFalse(finished["ok"])

    async def test_job_start_rejects_conflicting_option_flags_before_worker(self) -> None:
        path = str(ROOT / "examples" / "sample_book")
        for opts in (
            {"parse_only": True, "translate_only": True},
            {"translate_only": True, "export_only": True},
            {"force_ocr": True, "reuse_ocr": True},
            {"force_ocr": True, "export_only": True},
        ):
            with self.subTest(opts=opts):
                ack, messages = await self._command(
                    "job_start", {"path": path, **opts}
                )
                self.assertFalse(ack["ok"])
                self.assertIn("互斥", ack["error"])
                self.assertFalse(
                    any(item.get("type") == "job_status" and item.get("status") == "queued" for item in messages)
                )


if __name__ == "__main__":
    unittest.main()
