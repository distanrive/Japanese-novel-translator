from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.config import (
    CONFIG_SCHEMA_VERSION,
    MAX_FILENAME_HINT_LENGTH,
    RETIRED_OCR_FIELDS,
    AppConfig,
    ConfigError,
    api_key_source,
    default_filename_hints,
    has_stored_api_key,
    load_config,
    resolve_paragraph_merge_api_key,
    resolve_api_key,
    resolve_config_path,
    save_config,
    set_stored_api_key,
    stored_api_key,
)

ROOT = Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_defaults_are_sane(self) -> None:
        config = AppConfig().normalize()
        self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
        self.assertEqual(config.api.model, "deepseek-flash")
        self.assertEqual(config.ocr.backend, "ndlocr48")
        self.assertEqual(config.ocr.ndlocr48_device, "auto")
        self.assertEqual(config.ocr.lanes, 1)
        self.assertEqual(config.api.reasoning_mode, "max")
        self.assertEqual(config.api.max_output_tokens, 65536)
        self.assertEqual(config.api.max_concurrency, 256)
        self.assertEqual(config.translation.max_source_chars, 9000)
        self.assertEqual(config.translation.max_blocks, 200)
        self.assertEqual(config.translation.context_paragraphs, 100)
        self.assertEqual(config.translation.concurrency, 64)
        self.assertEqual(config.paragraph_merge.concurrency, 64)
        self.assertFalse(config.ocr.strict_gate)
        for retired in RETIRED_OCR_FIELDS:
            self.assertNotIn(retired, config.to_dict()["ocr"])

    def test_save_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            config = AppConfig()
            config.api.model = "deepseek-v4-pro"
            config.ocr.ndlocr48_python = "C:/venv/ocr48.exe"
            config.ocr.ndlocr48_device = "cuda"
            config.ocr.strict_gate = True
            config.translation.glossary_path = "terms.txt"
            config.runtime.last_input_dir = "C:/books/a"
            save_config(config, path)
            loaded = load_config(path)
            self.assertEqual(loaded.api.model, "deepseek-v4-pro")
            self.assertEqual(loaded.ocr.ndlocr48_python, "C:/venv/ocr48.exe")
            self.assertEqual(loaded.ocr.ndlocr48_device, "cuda")
            self.assertTrue(loaded.ocr.strict_gate)
            self.assertEqual(loaded.translation.glossary_path, "terms.txt")
            self.assertEqual(loaded.runtime.last_input_dir, "C:/books/a")
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["ocr"]["ndlocr48_device"], "cuda")
            self.assertEqual(payload["schema_version"], CONFIG_SCHEMA_VERSION)

    def test_invalid_json_is_backed_up_and_raised(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertEqual(Path(context.exception.path), path)
            backup = Path(context.exception.backup_path)
            self.assertTrue(backup.is_file())
            self.assertTrue(backup.name.startswith("config.json.bak."))
            self.assertEqual(backup.read_text(encoding="utf-8"), "{not json")
            self.assertIn("配置文件", str(context.exception))

    def test_values_are_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": CONFIG_SCHEMA_VERSION,
                        "api": {
                            "temperature": 9,
                            "max_output_tokens": 10,
                            "max_concurrency": 400,
                            "retries": -5,
                        },
                        "ocr": {
                            "backend": "not-a-backend",
                            "ndlocr48_device": "USB",
                            "lanes": 99,
                            "confidence_threshold": 4,
                            "text_ratio_threshold": 0,
                            "min_reference_chars": 1,
                        },
                        "translation": {
                            "max_source_chars": 10,
                            "max_blocks": 0,
                            "concurrency": 0,
                        },
                        "paragraph_merge": {
                            "batch_blocks": 0,
                            "concurrency": 999,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.api.temperature, 2.0)
            self.assertEqual(config.api.max_output_tokens, 256)
            self.assertEqual(config.api.max_concurrency, 400)
            self.assertEqual(config.api.retries, 0)
            self.assertEqual(config.ocr.backend, "ndlocr48")
            self.assertEqual(config.ocr.ndlocr48_device, "auto")
            self.assertEqual(config.ocr.lanes, 2)
            self.assertEqual(config.ocr.text_ratio_threshold, 0.05)
            self.assertEqual(config.ocr.confidence_threshold, 1.0)
            self.assertEqual(config.ocr.min_reference_chars, 20)
            self.assertEqual(config.translation.max_source_chars, 300)
            self.assertEqual(config.translation.max_blocks, 1)
            self.assertEqual(config.translation.concurrency, 1)
            self.assertEqual(config.paragraph_merge.batch_blocks, 1)
            self.assertEqual(config.paragraph_merge.concurrency, 256)

    def test_total_concurrency_respects_model_limit_and_single_book_floor(self) -> None:
        config = AppConfig()
        config.api.model = "deepseek-flash"
        config.api.max_concurrency = 2000
        config.normalize()

        config.api.max_concurrency = 2001
        with self.assertRaises(ConfigError) as context:
            config.normalize()
        self.assertIn("2000", str(context.exception))

        config = AppConfig()
        config.api.model = "deepseek-v4-pro"
        config.api.max_concurrency = 400
        config.normalize()
        config.api.max_concurrency = 401
        with self.assertRaises(ConfigError) as context:
            config.normalize()
        self.assertIn("400", str(context.exception))

        config = AppConfig()
        config.api.model = "deepseek-v4-pro"
        config.api.max_concurrency = 64
        with self.assertRaises(ConfigError):
            config.normalize()

        config = AppConfig()
        config.api.model = "deepseek-v4-pro"
        config.api.max_concurrency = 65
        config.normalize()
        config.translation.concurrency = 65
        with self.assertRaises(ConfigError):
            config.normalize()
        config.translation.concurrency = 64
        config.paragraph_merge.concurrency = 65
        with self.assertRaises(ConfigError):
            config.normalize()
        config.paragraph_merge.concurrency = 64
        config.normalize()

    def test_invalid_total_concurrency_has_backup_on_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": CONFIG_SCHEMA_VERSION,
                        "api": {"max_concurrency": 64},
                        "translation": {"concurrency": 64},
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("api.max_concurrency", str(context.exception))
            backup = Path(context.exception.backup_path)
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), path.read_text(encoding="utf-8"))

    def test_type_error_has_field_reason_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"api": {"temperature": "9"}}), encoding="utf-8"
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("api.temperature", str(context.exception))
            self.assertTrue(Path(context.exception.backup_path).is_file())

    def test_extreme_numbers_are_backed_up_config_errors_not_crashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for value in ("9" * 400, "9" * 5000):
                raw = (
                    '{"schema_version": 1, "api": {"temperature": '
                    + value
                    + "}}"
                )
                path.write_text(raw, encoding="utf-8")
                before = set(Path(tmp).glob("config.json.bak.*"))
                with self.subTest(digits=len(value)):
                    with self.assertRaises(ConfigError) as context:
                        load_config(path)
                    self.assertTrue(Path(context.exception.backup_path).is_file())
                    self.assertGreater(
                        len(set(Path(tmp).glob("config.json.bak.*"))), len(before)
                    )
                    self.assertEqual(path.read_text(encoding="utf-8"), raw)

    def test_unknown_field_and_future_schema_are_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"schema_version": 1, "api": {"tmeperature": 0.4}}),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("tmeperature", str(context.exception))
            self.assertTrue(Path(context.exception.backup_path).is_file())

            path.write_text(
                json.dumps({"schema_version": 99, "api": {}}), encoding="utf-8"
            )
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("99", str(context.exception))
            self.assertIn("最高支持", str(context.exception))
            self.assertTrue(Path(context.exception.backup_path).is_file())

    def test_unversioned_config_migrates_with_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "api": {"model": "deepseek-v4-pro", "temperature": 0.4},
                        "ocr": {
                            "backend": "paddle",
                            "device": "cpu",
                            "auto_retry": False,
                            "confidence_threshold": 0.9,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
            self.assertEqual(config.api.model, "deepseek-v4-pro")
            self.assertEqual(config.ocr.backend, "ndlocr48")
            self.assertEqual(config.ocr.confidence_threshold, 0.9)
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
            self.assertEqual(on_disk["api"]["model"], "deepseek-v4-pro")
            self.assertEqual(on_disk["ocr"]["backend"], "ndlocr48")
            for retired in RETIRED_OCR_FIELDS:
                self.assertNotIn(retired, on_disk["ocr"])
            backups = list(path.parent.glob("config.json.bak.*"))
            self.assertEqual(len(backups), 1)
            backup_data = json.loads(backups[0].read_text(encoding="utf-8"))
            self.assertNotIn("schema_version", backup_data)
            self.assertEqual(backup_data["ocr"]["backend"], "paddle")
            self.assertEqual(backup_data["ocr"]["device"], "cpu")

    def test_config_path_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"NOVEL_TRANSLATOR_CONFIG": "C:/tmp/custom.json"}):
            self.assertEqual(resolve_config_path(), Path("C:/tmp/custom.json"))
        self.assertEqual(resolve_config_path("x.json"), Path("x.json"))

    def test_reasoning_and_paragraph_merge_defaults_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            old = {
                "schema_version": CONFIG_SCHEMA_VERSION,
                "api": {"model": "deepseek-flash"},
            }
            path.write_text(json.dumps(old), encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.api.reasoning_mode, "max")
            self.assertEqual(config.api.reasoning_budget_tokens, 0)
            self.assertFalse(config.paragraph_merge.enabled)
            self.assertEqual(config.paragraph_merge.api_source, "translation")
            self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
            self.assertEqual(config.paragraph_merge.model, "")
            # 1.6.0's retired default is reset to the new default; there is no
            # compatibility migration for this optional config value.
            config.paragraph_merge.reasoning_mode = "inherit"
            config.normalize()
            self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
            # An explicitly saved off is a real choice and is preserved.
            config.paragraph_merge.reasoning_mode = "off"
            config.normalize()
            self.assertEqual(config.paragraph_merge.reasoning_mode, "off")
            config.paragraph_merge.reasoning_mode = "high"
            config.api.reasoning_mode = "high"
            config.api.reasoning_budget_tokens = 4096
            config.paragraph_merge.enabled = True
            config.paragraph_merge.api_source = "secondary"
            config.paragraph_merge.provider = "openai"
            config.paragraph_merge.model = "deepseek-v4-pro"
            config.paragraph_merge.reasoning_mode = "low"
            config.paragraph_merge.reasoning_budget_tokens = 1024
            config.paragraph_merge.batch_blocks = 30
            save_config(config, path)
            loaded = load_config(path)
            self.assertEqual(loaded.api.reasoning_mode, "high")
            self.assertEqual(loaded.api.reasoning_budget_tokens, 0)
            self.assertEqual(loaded.api.provider, "deepseek")
            self.assertEqual(loaded.api.protocol, "openai_chat")
            self.assertEqual(loaded.api.base_url, "https://api.deepseek.com")
            self.assertTrue(loaded.paragraph_merge.enabled)
            self.assertEqual(loaded.paragraph_merge.api_source, "secondary")
            self.assertEqual(loaded.paragraph_merge.provider, "deepseek")
            self.assertEqual(loaded.paragraph_merge.protocol, "openai_chat")
            self.assertEqual(loaded.paragraph_merge.base_url, "https://api.deepseek.com")
            self.assertEqual(loaded.paragraph_merge.model, "deepseek-v4-pro")
            self.assertEqual(loaded.paragraph_merge.reasoning_mode, "low")
            self.assertEqual(loaded.paragraph_merge.reasoning_budget_tokens, 0)
            self.assertEqual(loaded.paragraph_merge.batch_blocks, 30)
            self.assertTrue(loaded.glossary_generation.enabled)

    def test_schema1_migration_retires_context_keys_and_moves_old_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api": {
                            "model": "deepseek-flash",
                            "reasoning_mode": "auto",
                            "max_output_tokens": 8192,
                            "temperature": 0.5,
                        },
                        "translation": {
                            "max_source_chars": 3000,
                            "max_blocks": 40,
                            "context_chars": 1200,
                            "history_turns": 3,
                            "glossary_path": "terms.json",
                            "extract_glossary": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
            self.assertEqual(config.api.reasoning_mode, "max")
            self.assertEqual(config.api.max_output_tokens, 65536)
            self.assertAlmostEqual(config.api.temperature, 0.5)
            self.assertEqual(config.translation.max_source_chars, 9000)
            self.assertEqual(config.translation.max_blocks, 200)
            self.assertEqual(config.translation.context_paragraphs, 100)
            self.assertEqual(config.translation.glossary_path, "terms.json")
            self.assertTrue(config.translation.extract_glossary)
            self.assertNotIn("context_chars", config.to_dict()["translation"])
            self.assertNotIn("history_turns", config.to_dict()["translation"])
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
            self.assertEqual(on_disk["api"]["reasoning_mode"], "max")
            self.assertNotIn("context_chars", on_disk["translation"])
            self.assertNotIn("history_turns", on_disk["translation"])
            self.assertEqual(len(list(Path(tmp).glob("config.json.bak.*"))), 1)
            self.assertTrue(config.glossary_generation.enabled)

    def test_schema2_migration_pauses_non_deepseek_and_adds_glossary_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 2,
                        "api": {
                            "provider": "openai",
                            "protocol": "openai_responses",
                            "base_url": "https://api.openai.com/v1",
                            "model": "gpt-4o-mini",
                            "reasoning_mode": "auto",
                            "reasoning_budget_tokens": 4096,
                        },
                        "paragraph_merge": {
                            "enabled": True,
                            "api_source": "secondary",
                            "provider": "openai",
                            "protocol": "openai_chat",
                            "base_url": "https://api.openai.com/v1",
                            "model": "gpt-4o-mini",
                            "reasoning_mode": "medium",
                            "reasoning_budget_tokens": 1024,
                            "batch_blocks": 30,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
            self.assertEqual(config.api.provider, "deepseek")
            self.assertEqual(config.api.protocol, "openai_chat")
            self.assertEqual(config.api.base_url, "https://api.deepseek.com")
            self.assertEqual(config.api.model, "deepseek-flash")
            self.assertEqual(config.api.reasoning_mode, "off")
            self.assertEqual(config.api.reasoning_budget_tokens, 0)
            self.assertEqual(config.paragraph_merge.provider, "deepseek")
            self.assertEqual(config.paragraph_merge.protocol, "openai_chat")
            self.assertEqual(config.paragraph_merge.base_url, "https://api.deepseek.com")
            self.assertEqual(config.paragraph_merge.model, "")
            self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
            self.assertEqual(config.paragraph_merge.reasoning_budget_tokens, 0)
            self.assertTrue(config.paragraph_merge.enabled)
            self.assertEqual(config.paragraph_merge.batch_blocks, 30)
            self.assertTrue(config.glossary_generation.enabled)
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
            self.assertEqual(on_disk["api"]["base_url"], "https://api.deepseek.com")
            self.assertTrue(on_disk["glossary_generation"]["enabled"])
            self.assertEqual(len(list(Path(tmp).glob("config.json.bak.*"))), 1)

    def test_schema3_migration_upgrades_only_old_context_default(self) -> None:
        cases = [
            ({"context_paragraphs": 50}, 100),
            ({"context_paragraphs": 30}, 30),
            ({"context_paragraphs": 0}, 0),
            ({}, 100),
        ]
        for translation, expected in cases:
            with self.subTest(
                translation=translation
            ), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                path.write_text(
                    json.dumps(
                        {
                            "schema_version": 3,
                            "translation": translation,
                        }
                    ),
                    encoding="utf-8",
                )
                config = load_config(path)
                self.assertEqual(config.translation.context_paragraphs, expected)
                self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
                on_disk = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
                self.assertEqual(
                    on_disk["translation"]["context_paragraphs"], expected
                )
                self.assertEqual(
                    len(list(Path(tmp).glob("config.json.bak.*"))), 1
                )

    def test_schema4_to_5_migration_removes_legacy_ocr_keys_and_keeps_secrets(self) -> None:
        for legacy_backend in ("ndlocr", "paddle", None):
            with self.subTest(legacy_backend=legacy_backend), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                ocr_payload = {
                    "ndlocr_python": "C:/old/ndlocr.exe",
                    "ndlocr48_python": "C:/venv/ocr48.exe",
                    "ndlocr48_device": "cuda",
                    "device": "cpu",
                    "lang": "japan",
                    "use_orientation": False,
                    "auto_retry": True,
                    "retry_timeout_seconds": 45,
                    "confidence_threshold": 0.88,
                    "text_ratio_threshold": 0.7,
                    "min_reference_chars": 300,
                    "strip_ruby": False,
                    "ruby_width_ratio": 0.6,
                    "strict_gate": True,
                    "model_cache_dir": "C:/old/cache",
                }
                if legacy_backend is not None:
                    ocr_payload["backend"] = legacy_backend
                original = {
                    "schema_version": 4,
                    "api": {
                        "model": "deepseek-v4-pro",
                        "temperature": 0.42,
                        "api_key_encrypted": "dpapi-map-ciphertext",
                        "api_keys_encrypted": {"deepseek": "dpapi-map-ciphertext"},
                    },
                    "ocr": ocr_payload,
                    "translation": {
                        "glossary_path": "terms.json",
                        "context_paragraphs": 25,
                    },
                    "runtime": {"last_input_dir": "C:/books/a", "log_keep": 7},
                }
                raw = json.dumps(original, ensure_ascii=False, indent=2)
                path.write_text(raw, encoding="utf-8")

                config = load_config(path)

                self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
                self.assertEqual(config.ocr.lanes, 1)
                self.assertEqual(config.ocr.backend, "ndlocr48")
                self.assertEqual(config.ocr.ndlocr48_python, "C:/venv/ocr48.exe")
                self.assertEqual(config.ocr.ndlocr48_device, "cuda")
                self.assertEqual(config.ocr.confidence_threshold, 0.88)
                self.assertEqual(config.ocr.text_ratio_threshold, 0.7)
                self.assertEqual(config.ocr.min_reference_chars, 300)
                self.assertFalse(config.ocr.strip_ruby)
                self.assertEqual(config.ocr.ruby_width_ratio, 0.6)
                self.assertTrue(config.ocr.strict_gate)
                # API key ciphertexts and unrelated settings are preserved.
                self.assertEqual(
                    config.api.api_key_encrypted, "dpapi-map-ciphertext"
                )
                self.assertEqual(
                    config.api.api_keys_encrypted,
                    {"deepseek": "dpapi-map-ciphertext"},
                )
                self.assertEqual(config.api.model, "deepseek-v4-pro")
                self.assertAlmostEqual(config.api.temperature, 0.42)
                self.assertEqual(config.translation.glossary_path, "terms.json")
                self.assertEqual(config.translation.context_paragraphs, 25)
                self.assertEqual(config.runtime.log_keep, 7)

                on_disk = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
                self.assertEqual(on_disk["ocr"]["lanes"], 1)
                self.assertEqual(on_disk["ocr"]["backend"], "ndlocr48")
                for retired in RETIRED_OCR_FIELDS:
                    self.assertNotIn(retired, on_disk["ocr"])
                self.assertEqual(
                    on_disk["api"]["api_keys_encrypted"],
                    {"deepseek": "dpapi-map-ciphertext"},
                )
                backups = list(Path(tmp).glob("config.json.bak.*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_text(encoding="utf-8"), raw)
                self.assertEqual(json.loads(raw)["schema_version"], 4)

    def test_schema5_to_6_migrates_ocr_worker_count_to_lanes(self) -> None:
        cases = ((1, 1), (2, 2), (3, 2), (4, 2), ("2", 2))
        for legacy_value, expected_lanes in cases:
            with self.subTest(legacy_value=legacy_value), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.json"
                original = {
                    "schema_version": 5,
                    "ocr": {
                        "backend": "ndlocr48",
                        "ndlocr48_device": "cuda",
                        "concurrency": legacy_value,
                        "confidence_threshold": 0.88,
                    },
                    "runtime": {"log_keep": 7},
                }
                raw = json.dumps(original, ensure_ascii=False, indent=2)
                path.write_text(raw, encoding="utf-8")

                config = load_config(path)

                self.assertEqual(config.schema_version, CONFIG_SCHEMA_VERSION)
                self.assertEqual(config.ocr.lanes, expected_lanes)
                self.assertEqual(config.ocr.confidence_threshold, 0.88)
                on_disk = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(on_disk["schema_version"], CONFIG_SCHEMA_VERSION)
                self.assertEqual(on_disk["ocr"]["lanes"], expected_lanes)
                self.assertNotIn("concurrency", on_disk["ocr"])
                self.assertEqual(on_disk["runtime"]["log_keep"], 7)
                backups = list(Path(tmp).glob("config.json.bak.*"))
                self.assertEqual(len(backups), 1)
                self.assertEqual(backups[0].read_text(encoding="utf-8"), raw)

    def test_deepseek_standard_settings_and_glossary_toggle_roundtrip(self) -> None:
        config = AppConfig().normalize()
        self.assertEqual(config.api.provider, "deepseek")
        self.assertEqual(config.api.protocol, "openai_chat")
        self.assertEqual(config.api.base_url, "https://api.deepseek.com")
        self.assertIn(config.api.model, ("deepseek-flash", "deepseek-v4-pro"))
        self.assertEqual(config.api.reasoning_mode, "max")
        self.assertTrue(config.glossary_generation.enabled)
        config.glossary_generation.enabled = False
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(config, path)
            self.assertFalse(load_config(path).glossary_generation.enabled)

    def test_schema1_migration_keeps_custom_values_and_explicit_auto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "api": {
                            "reasoning_mode": "low",
                            "max_output_tokens": 16384,
                        },
                        "translation": {
                            "max_source_chars": 5000,
                            "max_blocks": 60,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertEqual(config.api.reasoning_mode, "low")
            self.assertEqual(config.api.max_output_tokens, 16384)
            self.assertEqual(config.translation.max_source_chars, 5000)
            self.assertEqual(config.translation.max_blocks, 60)

    def test_filename_hint_library_defaults_and_legacy_config_fill(self) -> None:
        config = AppConfig().normalize()
        self.assertEqual(
            config.filename_hints.as_dict(),
            {
                "cover": ["*cover*", "hyoushi", "front", "表紙", "表纸"],
                "illustration": [
                    "illust",
                    "illustration",
                    "insert",
                    "color",
                    "colour",
                    "kuchie",
                    "*fmatter*",
                    "口絵",
                    "挿絵",
                    "插画",
                    "插图",
                ],
                "toc": ["toc", "contents", "mokuji", "目次"],
                "copyright": ["copyright", "colophon", "okuduke", "奥付"],
                "blank": ["blank", "白紙", "白纸"],
            },
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps(
                    {"schema_version": CONFIG_SCHEMA_VERSION, "api": {"model": "deepseek-flash"}}
                ),
                encoding="utf-8",
            )
            loaded = load_config(path)
            self.assertEqual(loaded.filename_hints.as_dict(), default_filename_hints())

    def test_filename_hint_library_roundtrip_dedupe_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            config = AppConfig()
            config.filename_hints.illustration = [
                "  *カスタム* ",
                "",
                "Custom",
                "custom",
                "*custom*",
            ]
            config.filename_hints.blank = []
            save_config(config, path)
            loaded = load_config(path)
            self.assertEqual(
                loaded.filename_hints.illustration,
                ["*カスタム*", "Custom", "*custom*"],
            )
            self.assertEqual(loaded.filename_hints.blank, [])
            self.assertIn("*cover*", loaded.filename_hints.cover)

            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["filename_hints"]["cover"] = "cover,front"
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("filename_hints.cover", str(context.exception))
            self.assertTrue(Path(context.exception.backup_path).is_file())

            raw["filename_hints"]["cover"] = ["ok", 7]
            path.write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ConfigError) as context:
                load_config(path)
            self.assertIn("filename_hints.cover", str(context.exception))

        too_long = AppConfig()
        too_long.filename_hints.toc = ["x" * (MAX_FILENAME_HINT_LENGTH + 1)]
        with self.assertRaises(ValueError):
            too_long.normalize()

    def test_config_example_includes_filename_hint_library(self) -> None:
        example = ROOT / "assets" / "config.example.json"
        raw = json.loads(example.read_text(encoding="utf-8"))
        self.assertEqual(raw["filename_hints"], AppConfig().filename_hints.as_dict())
        loaded = load_config(example)
        self.assertEqual(loaded.filename_hints.as_dict(), raw["filename_hints"])

    def test_secondary_model_key_never_reuses_main_worker_override(self) -> None:
        config = AppConfig().normalize()
        config.api.provider = "deepseek"
        config.paragraph_merge.enabled = True
        config.paragraph_merge.api_source = "secondary"
        config.paragraph_merge.provider = "openai"
        config.paragraph_merge.model = "second-model"
        with mock.patch.dict(
            os.environ,
            {
                "NOVEL_TRANSLATOR_API_KEY": "sk-main-only",
                "DEEPSEEK_API_KEY": "",
                "OPENAI_API_KEY": "",
            },
        ):
            self.assertEqual(resolve_paragraph_merge_api_key(config), "")
            self.assertEqual(
                resolve_paragraph_merge_api_key(config, main_explicit_key="sk-main-only"),
                "",
            )
            config.paragraph_merge.provider = "deepseek"
            self.assertEqual(
                resolve_paragraph_merge_api_key(config, main_explicit_key="sk-main-only"),
                "sk-main-only",
            )
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-openai-only"}):
                config.paragraph_merge.provider = "openai"
                self.assertEqual(
                    resolve_paragraph_merge_api_key(config, main_explicit_key="sk-main-only"),
                    "sk-openai-only",
                )
            # Custom's provider catalog env var is NOVEL_TRANSLATOR_API_KEY,
            # which in a worker belongs to the main provider: must not leak.
            config.paragraph_merge.provider = "custom"
            self.assertEqual(
                resolve_paragraph_merge_api_key(config, main_explicit_key="sk-main-only"),
                "",
            )
            with mock.patch.dict(
                os.environ,
                {"NOVEL_TRANSLATOR_MERGE_API_KEY": "sk-merge-only"},
            ):
                self.assertEqual(
                    resolve_paragraph_merge_api_key(config, main_explicit_key="sk-main-only"),
                    "sk-merge-only",
                )

    @unittest.skipUnless(sys.platform == "win32", "DPAPI is Windows-only")
    def test_dpapi_roundtrip_and_api_key_resolution(self) -> None:
        config = AppConfig()
        set_stored_api_key(config, "sk-secret-value")
        self.assertTrue(has_stored_api_key(config))
        self.assertEqual(stored_api_key(config), "sk-secret-value")
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            self.assertEqual(resolve_api_key(config), "sk-secret-value")
            self.assertEqual(api_key_source(config), "stored")
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-env"}):
            self.assertEqual(resolve_api_key(config), "sk-env")
            self.assertEqual(resolve_api_key(config, explicit="sk-explicit"), "sk-explicit")
            self.assertEqual(api_key_source(config), "env")
        set_stored_api_key(config, "")
        self.assertFalse(has_stored_api_key(config))


if __name__ == "__main__":
    unittest.main()
