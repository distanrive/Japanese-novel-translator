from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from novel_translator.cli import default_output_dir, main
from novel_translator.config import AppConfig, save_config
from novel_translator.errors import MissingApiKeyError
from novel_translator.pipeline import PipelineResult
from novel_translator.quality import QualityGateError
from tests.http_stub import ApiStubServer


class CliTests(unittest.TestCase):
    def test_default_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            self.assertEqual(default_output_dir(input_dir), Path(tmp).resolve() / "book_output")

    def test_missing_input_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(
                    [
                        "--input",
                        str(Path(tmp) / "missing"),
                        "--config",
                        str(Path(tmp) / "config.json"),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("输入文件夹不存在", stderr.getvalue())

    def test_successful_parse_only_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            output_dir = Path(tmp) / "out"
            config_path = Path(tmp) / "config.json"
            dummy = PipelineResult(
                input_dir=input_dir,
                output_dir=output_dir,
                jp_markdown=output_dir / "book_jp.md",
                zh_markdown=None,
                assets_dir=None,
                reports_dir=output_dir / "work" / "reports",
                page_count=4,
                text_blocks=3,
                translated_blocks=0,
                image_count=0,
                chunks=0,
                parse_only=True,
                warnings=["仅解析模式"],
                elapsed_seconds=1.2,
            )
            captured: dict = {}

            def fake_run_pipeline(*args, **kwargs):
                captured["args"] = args
                captured["kwargs"] = kwargs
                return dummy

            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(
                        [
                            "--input",
                            str(input_dir),
                            "--output",
                            str(output_dir),
                            "--parse-only",
                            "--config",
                            str(config_path),
                            "--ndlocr48-device",
                            "cuda",
                            "--model",
                            "deepseek-v4-pro",
                            "--strict",
                        ]
                    )
            self.assertEqual(code, 0)
            self.assertEqual(stderr.getvalue(), "")
            self.assertIn("全部完成", stdout.getvalue())
            self.assertEqual(captured["kwargs"]["parse_only"], True)
            self.assertEqual(captured["args"][0], input_dir)
            self.assertEqual(captured["args"][1], output_dir)
            config = captured["args"][2]
            self.assertEqual(config.ocr.ndlocr48_device, "cuda")
            self.assertTrue(config.ocr.strict_gate)
            self.assertEqual(config.api.model, "deepseek-v4-pro")
            self.assertTrue(callable(captured["kwargs"]["log_callback"]))

    def test_removed_legacy_ocr_flags_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            config_path = Path(tmp) / "config.json"
            for extra in (
                ["--device", "cpu"],
                ["--ocr-backend", "paddle"],
                ["--ndlocr-python", "old-python.exe"],
                ["--ocr-concurrency", "2"],
                ["--no-retry"],
                ["--retry-timeout-seconds", "30"],
            ):
                with self.subTest(args=extra):
                    with self.assertRaises(SystemExit) as context, redirect_stderr(io.StringIO()):
                        main(
                            [
                                "--input",
                                str(input_dir),
                                "--parse-only",
                                "--config",
                                str(config_path),
                                *extra,
                            ]
                        )
                    self.assertEqual(context.exception.code, 2)

    def test_auto_glossary_flag_overrides_config_for_this_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_dir = root / "book"
            input_dir.mkdir()
            captured: list = []

            def fake_run_pipeline(*args, **kwargs):
                captured.append(args[2])
                return SimpleNamespace(
                    jp_markdown=root / "book_jp.md",
                    zh_markdown=None,
                    reports_dir=root / "reports",
                    page_count=1,
                    text_blocks=0,
                    image_count=0,
                    elapsed_seconds=0.1,
                    warnings=[],
                )

            with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
                with redirect_stdout(io.StringIO()):
                    code = main(
                        [
                            "--input",
                            str(input_dir),
                            "--config",
                            str(root / "config.json"),
                            "--parse-only",
                            "--no-auto-glossary",
                        ]
                    )
                    self.assertEqual(code, 0)
                    self.assertFalse(captured[-1].glossary_generation.enabled)
                    code = main(
                        [
                            "--input",
                            str(input_dir),
                            "--config",
                            str(root / "config.json"),
                            "--parse-only",
                            "--auto-glossary",
                        ]
                    )
                    self.assertEqual(code, 0)
                    self.assertTrue(captured[-1].glossary_generation.enabled)
                    # The CLI override is for this run only; no config file
                    # was written by these parse-only test commands.
                    self.assertFalse((root / "config.json").exists())

    def test_quality_gate_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            error = QualityGateError([2], Path(tmp) / "ocr_retry.csv")
            stderr = io.StringIO()
            with mock.patch("novel_translator.cli.run_pipeline", side_effect=error):
                with redirect_stderr(stderr):
                    code = main(
                        [
                            "--input",
                            str(input_dir),
                            "--parse-only",
                            "--config",
                            str(Path(tmp) / "config.json"),
                        ]
                    )
            self.assertEqual(code, 2)
            self.assertIn("需要人工复核", stderr.getvalue())

    def test_stage_prompt_and_glossary_overrides_are_forwarded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_dir = root / "book"
            input_dir.mkdir()
            output_dir = root / "out"
            config_path = root / "config.json"
            captured: dict = {}

            def fake_run_pipeline(*args, **kwargs):
                captured["args"] = args
                captured["kwargs"] = kwargs
                return PipelineResult(
                    input_dir=input_dir,
                    output_dir=output_dir,
                    jp_markdown=output_dir / "book_jp.md",
                    zh_markdown=output_dir / "book_zh.md",
                    assets_dir=None,
                    reports_dir=output_dir / "work" / "reports",
                    page_count=4,
                    text_blocks=2,
                    translated_blocks=2,
                    image_count=0,
                    chunks=1,
                    parse_only=False,
                )

            with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
                code = main(
                    [
                        "--input",
                        str(input_dir),
                        "--output",
                        str(output_dir),
                        "--config",
                        str(config_path),
                        "--continue-on-page-error",
                        "--reuse-ocr",
                        "--translate-only",
                        "--prompt",
                        "custom_prompt.json",
                        "--style-notes",
                        "style.txt",
                        "--series-glossary",
                        "series.json",
                        "--context-paragraphs",
                        "3",
                        "--max-source-chars",
                        "6000",
                        "--max-blocks",
                        "120",
                        "--translation-concurrency",
                        "32",
                        "--max-concurrency",
                        "100",
                        "--ocr-lanes",
                        "2",
                        "--extract-glossary",
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            kwargs = captured["kwargs"]
            self.assertTrue(kwargs["continue_on_page_error"])
            self.assertTrue(kwargs["reuse_ocr"])
            self.assertTrue(kwargs["translate_only"])
            self.assertFalse(kwargs["export_only"])
            self.assertNotIn("import_review", kwargs)
            config = captured["args"][2]
            self.assertEqual(config.translation.prompt_path, "custom_prompt.json")
            self.assertEqual(config.translation.style_notes_path, "style.txt")
            self.assertEqual(config.translation.series_glossary_path, "series.json")
            self.assertEqual(config.translation.context_paragraphs, 3)
            self.assertEqual(config.translation.max_source_chars, 6000)
            self.assertEqual(config.translation.max_blocks, 120)
            self.assertEqual(config.translation.concurrency, 32)
            self.assertEqual(config.api.max_concurrency, 100)
            self.assertEqual(config.ocr.lanes, 2)
            self.assertTrue(config.translation.extract_glossary)

    def test_broken_config_has_readable_cli_error_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.json"
            config_path.write_text("{broken", encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(["--config", str(config_path), "--check-models"])
            self.assertEqual(code, 1)
            text = stderr.getvalue()
            self.assertIn("配置文件", text)
            self.assertIn("备份", text)
            self.assertTrue(list(Path(tmp).glob("config.json.bak.*")))

    def test_total_concurrency_cli_validation_rejects_equal_single_book_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(
                    [
                        "--config",
                        str(Path(tmp) / "missing-config.json"),
                        "--max-concurrency",
                        "64",
                        "--translation-concurrency",
                        "64",
                        "--input",
                        str(Path(tmp) / "missing-book"),
                    ]
                )
            self.assertEqual(code, 1)
            self.assertIn("总最大并发数", stderr.getvalue())

    def test_missing_api_key_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            stderr = io.StringIO()
            with mock.patch(
                "novel_translator.cli.run_pipeline",
                side_effect=MissingApiKeyError("no key"),
            ):
                with redirect_stderr(stderr):
                    code = main(
                        [
                            "--input",
                            str(input_dir),
                            "--config",
                            str(Path(tmp) / "config.json"),
                        ]
                    )
            self.assertEqual(code, 1)
            self.assertIn("no key", stderr.getvalue())


class CliApiUtilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = ApiStubServer()
        self.addCleanup(self.stub.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config_path = Path(self.temp.name) / "config.json"
        self.common = ["--config", str(self.config_path)]
        env = {
            "NOVEL_TRANSLATOR_API_KEY": "",
            "DEEPSEEK_API_KEY": "sk-cli-secret",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "HTTP_PROXY": "",
            "HTTPS_PROXY": "",
            "ALL_PROXY": "",
            "http_proxy": "",
            "https_proxy": "",
            "all_proxy": "",
        }
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _write_stub_config(self) -> None:
        # DeepSeek standard settings with a local compatible endpoint for this
        # offline HTTP stub (config normalization preserves an explicit
        # DeepSeek Chat endpoint URL).
        config = AppConfig()
        config.api.base_url = self.stub.base_url
        config.api.model = "deepseek-flash"
        save_config(config, self.config_path)

    @staticmethod
    def _chat_reply() -> dict:
        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "OK"},
                    "finish_reason": "stop",
                }
            ]
        }

    def test_test_connection_success_json_and_failure(self) -> None:
        self.stub.queue(200, self._chat_reply())
        self._write_stub_config()
        before = self.config_path.read_text(encoding="utf-8")
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(self.common + ["--test-connection"])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertIn("连接成功", stdout.getvalue())
        self.assertIn("deepseek-flash", stdout.getvalue())
        self.assertNotIn("sk-cli-secret", stdout.getvalue() + stderr.getvalue())
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), before)
        request = self.stub.requests[-1]
        self.assertEqual(request["headers"]["authorization"], "Bearer sk-cli-secret")
        self.assertLessEqual(request["body"]["max_tokens"], 32)

        self.stub.queue(200, self._chat_reply())
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(self.common + ["--test-connection", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["connected"])
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["provider"], "deepseek")
        self.assertNotIn("sk-cli-secret", stdout.getvalue())

        self.stub.queue(
            401,
            {"error": {"message": "invalid key sk-cli-secret", "type": "authentication_error"}},
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(self.common + ["--test-connection"])
        self.assertEqual(code, 1)
        self.assertIn("认证", stderr.getvalue())
        self.assertNotIn("sk-cli-secret", stderr.getvalue())

        self.stub.queue(401, {"error": {"message": "bad key", "type": "authentication_error"}})
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(self.common + ["--test-connection", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(stdout.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_kind"], "auth")

    def test_list_models_plain_and_json(self) -> None:
        self._write_stub_config()
        self.stub.queue(200, {"data": [{"id": "model-b"}, {"id": "model-a"}]})
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(self.common + ["--list-models"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().splitlines(), ["model-a", "model-b"])
        self.assertEqual(self.stub.requests[-1]["path"], "/models")
        self.assertTrue(self.config_path.exists())

        self.stub.queue(200, {"data": [{"id": "model-b"}, {"id": "model-a"}]})
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = main(self.common + ["--list-models", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual([item["id"] for item in payload["models"]], ["model-a", "model-b"])
        self.assertEqual(payload["provider"], "deepseek")

    def test_non_deepseek_provider_and_protocol_flags_are_rejected(self) -> None:
        input_dir = Path(self.temp.name) / "book"
        input_dir.mkdir()
        for extra in (
            ["--provider", "openai"],
            ["--protocol", "openai_responses"],
            ["--base-url", self.stub.base_url],
            ["--merge-provider", "openai"],
            ["--merge-protocol", "anthropic_messages"],
            ["--merge-base-url", self.stub.base_url],
            ["--reasoning-budget-tokens", "1024"],
            ["--model", "gpt-4o-mini"],
            ["--reasoning-mode", "auto"],
        ):
            with self.subTest(args=extra):
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as context:
                    main(
                        [
                            "--input",
                            str(input_dir),
                            "--parse-only",
                            "--config",
                            str(self.config_path),
                            *extra,
                        ]
                    )
                self.assertEqual(context.exception.code, 2)

    def test_missing_input_without_utility_mode_is_an_error(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(["--config", str(self.config_path)])
        self.assertEqual(code, 1)
        self.assertIn("--input", stderr.getvalue())

    def test_reasoning_and_paragraph_merge_overrides_are_forwarded(self) -> None:
        input_dir = Path(self.temp.name) / "book"
        input_dir.mkdir()
        captured: dict = {}

        def fake_run_pipeline(*args, **kwargs):
            captured["config"] = args[2]
            return SimpleNamespace(
                jp_markdown=Path(self.temp.name) / "book_jp.md",
                zh_markdown=Path(self.temp.name) / "book_zh.md",
                reports_dir=Path(self.temp.name) / "reports",
                page_count=1,
                text_blocks=2,
                image_count=0,
                elapsed_seconds=0.1,
                warnings=[],
                paragraph_merge={
                    "source_blocks": 2,
                    "paragraphs": 1,
                    "api_calls": 1,
                    "cache_hits": 0,
                    "failed_batches": 0,
                },
            )

        stdout = io.StringIO()
        with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
            with redirect_stdout(stdout):
                code = main(
                    [
                        "--input",
                        str(input_dir),
                        "--output",
                        str(Path(self.temp.name) / "out"),
                        "--config",
                        str(self.config_path),
                        "--reasoning-mode",
                        "high",
                        "--merge-paragraphs",
                        "--merge-source",
                        "secondary",
                        "--merge-model",
                        "deepseek-v4-pro",
                        "--merge-reasoning-mode",
                        "low",
                        "--merge-batch-blocks",
                        "15",
                        "--merge-concurrency",
                        "12",
                    ]
                )
        self.assertEqual(code, 0, stdout.getvalue())
        config = captured["config"]
        self.assertEqual(config.api.reasoning_mode, "high")
        self.assertEqual(config.api.reasoning_budget_tokens, 0)
        self.assertEqual(config.api.provider, "deepseek")
        self.assertEqual(config.api.protocol, "openai_chat")
        self.assertEqual(config.api.base_url, "https://api.deepseek.com")
        self.assertTrue(config.paragraph_merge.enabled)
        self.assertEqual(config.paragraph_merge.api_source, "secondary")
        self.assertEqual(config.paragraph_merge.provider, "deepseek")
        self.assertEqual(config.paragraph_merge.protocol, "openai_chat")
        self.assertEqual(config.paragraph_merge.base_url, "https://api.deepseek.com")
        self.assertEqual(config.paragraph_merge.model, "deepseek-v4-pro")
        self.assertEqual(config.paragraph_merge.reasoning_mode, "low")
        self.assertEqual(config.paragraph_merge.reasoning_budget_tokens, 0)
        self.assertEqual(config.paragraph_merge.batch_blocks, 15)
        self.assertEqual(config.paragraph_merge.concurrency, 12)
        self.assertIn("段落合并：2 个文本块 → 1 个段落", stdout.getvalue())

        captured.clear()
        with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "--input",
                        str(input_dir),
                        "--config",
                        str(self.config_path),
                        "--merge-model",
                        "deepseek-v4-pro",
                    ]
                )
        self.assertEqual(code, 0)
        self.assertEqual(captured["config"].paragraph_merge.api_source, "secondary")
        self.assertEqual(captured["config"].paragraph_merge.model, "deepseek-v4-pro")
        self.assertFalse(captured["config"].paragraph_merge.enabled)
        # A model override alone must not silently select the lowest reasoning tier.
        self.assertEqual(captured["config"].paragraph_merge.reasoning_mode, "high")

        captured.clear()
        with mock.patch("novel_translator.cli.run_pipeline", side_effect=fake_run_pipeline):
            with redirect_stdout(io.StringIO()):
                code = main(
                    [
                        "--input",
                        str(input_dir),
                        "--config",
                        str(self.config_path),
                        "--merge-paragraphs",
                        "--merge-reasoning-mode",
                        "low",
                    ]
                )
        self.assertEqual(code, 0)
        merge = captured["config"].paragraph_merge
        self.assertEqual(merge.api_source, "translation")
        self.assertEqual(merge.reasoning_mode, "low")
        self.assertEqual(captured["config"].api.reasoning_mode, "max")

        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            main(["--config", str(self.config_path), "--import-review", "old.jsonl"])


if __name__ == "__main__":
    unittest.main()
