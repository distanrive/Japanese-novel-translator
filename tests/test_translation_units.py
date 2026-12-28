from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.api_providers import PROVIDERS
from novel_translator.document import Document, TextBlock
from novel_translator.errors import StageError
from novel_translator.pipeline import run_pipeline
from novel_translator.translation_units import (
    REQUIRED_UNIT_FIELDS,
    TRANSLATION_UNITS_SCHEMA_VERSION,
    TranslationUnitsError,
    build_translation_units,
    load_translation_units,
    validate_translation_units,
    write_translation_units,
)
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    page_lines_for_book,
)


def _sample_document() -> Document:
    return Document(
        items=[
            TextBlock(text=f"原文 {index}。", block_id=index, start_page=index + 1, end_page=index + 1)
            for index in range(4)
        ]
    )


class TranslationUnitsValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.document = _sample_document()
        self.units = build_translation_units(
            self.document,
            machine_translations={i: f"机器译文 {i}" for i in range(4)},
        )

    def test_roundtrip_is_machine_only_and_has_no_review_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "units.jsonl"
            write_translation_units(path, self.units)
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("NaN", raw)
            loaded = load_translation_units(path)
            self.assertEqual(loaded, self.units)
            self.assertEqual(
                [field for field in self.units[0] if field in REQUIRED_UNIT_FIELDS],
                list(REQUIRED_UNIT_FIELDS),
            )
            for unit in loaded:
                self.assertEqual(
                    unit["schema_version"], TRANSLATION_UNITS_SCHEMA_VERSION
                )
                self.assertNotIn("human_translation", unit)
                self.assertNotIn("status", unit)
                self.assertNotIn("translation", unit)

    def test_rejects_duplicate_missing_extra_order_and_bad_schema(self) -> None:
        cases: list[tuple[str, list[dict]]] = []
        duplicate = copy.deepcopy(self.units)
        duplicate[1]["block_id"] = 0
        duplicate[1]["unit_id"] = "block-0000"
        cases.append(("重复", duplicate))
        missing = copy.deepcopy(self.units)
        missing.pop(1)
        cases.append(("缺少", missing))
        extra = copy.deepcopy(self.units)
        extra.append({**copy.deepcopy(extra[-1]), "block_id": 5, "unit_id": "block-0005"})
        cases.append(("越界", extra))
        out_of_order = copy.deepcopy(self.units)
        out_of_order[0], out_of_order[1] = out_of_order[1], out_of_order[0]
        cases.append(("顺序", out_of_order))
        bad_version = copy.deepcopy(self.units)
        bad_version[0]["schema_version"] = 99
        cases.append(("schema_version", bad_version))
        bad_field = copy.deepcopy(self.units)
        bad_field[0]["unknown"] = "x"
        cases.append(("未知字段", bad_field))
        bad_type = copy.deepcopy(self.units)
        bad_type[0]["machine_translation"] = 123
        cases.append(("字符串", bad_type))
        for label, records in cases:
            with self.subTest(label=label):
                with self.assertRaises(TranslationUnitsError):
                    validate_translation_units(records)

    def test_legacy_review_payload_is_rejected(self) -> None:
        legacy = copy.deepcopy(self.units)
        legacy[0]["human_translation"] = "人工译文"
        legacy[0]["status"] = "human_edited"
        with self.assertRaises(TranslationUnitsError) as context:
            validate_translation_units(legacy)
        self.assertIn("human_translation", str(context.exception))
        legacy_v1 = copy.deepcopy(self.units)
        legacy_v1[0]["schema_version"] = 1
        with self.assertRaises(TranslationUnitsError):
            validate_translation_units(legacy_v1)

    def test_optional_reasoning_metadata_and_source_validation(self) -> None:
        without_reasoning = copy.deepcopy(self.units)
        for unit in without_reasoning:
            unit.pop("reasoning_mode", None)
            unit.pop("reasoning_budget_tokens", None)
        self.assertEqual(
            len(validate_translation_units(without_reasoning)), len(self.units)
        )
        malformed = copy.deepcopy(self.units)
        malformed[0]["reasoning_budget_tokens"] = -1
        with self.assertRaises(TranslationUnitsError):
            validate_translation_units(malformed)
        malformed = copy.deepcopy(self.units)
        malformed[0]["reasoning_mode"] = 3
        with self.assertRaises(TranslationUnitsError):
            validate_translation_units(malformed)

        changed = copy.deepcopy(self.units)
        changed[0]["source_text"] += " changed"
        with self.assertRaises(TranslationUnitsError) as context:
            validate_translation_units(
                changed, [unit["source_text"] for unit in self.units]
            )
        self.assertIn("source_text", str(context.exception))
        unreadable = copy.deepcopy(self.units)
        unreadable[0]["machine_translation"] = ""
        with self.assertRaises(TranslationUnitsError):
            validate_translation_units(unreadable, require_translated=True)


class TranslationUnitsPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)
        self.config = default_test_config()
        self.engine = FakeOcrEngine(page_lines_for_book())
        self.client = FakeTranslationClient()

    def _run(self, client, **kwargs):
        return run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=client,
            ocr_engine_factory=lambda _cfg: self.engine,
            **kwargs,
        )

    def _snapshot(self) -> Path:
        return self.output_dir / "work" / "translation_units.jsonl"

    def test_pipeline_writes_machine_snapshot_and_export_only_needs_no_key(self) -> None:
        first = self._run(self.client)
        self.assertTrue(first.zh_markdown and first.zh_markdown.exists())
        units = load_translation_units(self._snapshot())
        self.assertEqual(len(units), 4)
        self.assertTrue(all(unit["machine_translation"] for unit in units))
        self.assertNotIn("human_translation", units[0])
        saved_zh = first.zh_markdown.read_text(encoding="utf-8")
        summary = json.loads(
            (
                self.output_dir / "work" / "reports" / "run_summary.json"
            ).read_text(encoding="utf-8")
        )
        self.assertTrue(summary["translation_units"]["written"])
        self.assertEqual(summary["translation_units"]["path"], str(self._snapshot()))
        self.assertNotIn("review", summary)

        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("export-only must not OCR"))
        env = {name: "" for spec in PROVIDERS for name in spec.env_vars}
        env["NOVEL_TRANSLATOR_API_KEY"] = ""
        with mock.patch.dict(os.environ, env), mock.patch(
            "novel_translator.pipeline.ApiClient",
            side_effect=AssertionError("export-only must not construct API clients"),
        ):
            result = run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertEqual(result.api_calls, 0)
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        self.assertEqual(result.zh_markdown.read_text(encoding="utf-8"), saved_zh)

    def test_export_only_requires_machine_snapshot(self) -> None:
        # Build a reusable OCR cache first (parse-only never writes a snapshot).
        run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must not OCR"))
        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("translation_units.jsonl", str(context.exception))

    def test_tampered_review_field_breaks_export_without_writing(self) -> None:
        self._run(self.client)
        before_zh = (self.output_dir / "book_zh.md").read_text(encoding="utf-8")
        raw = self._snapshot().read_text(encoding="utf-8").splitlines()
        edited = json.loads(raw[0])
        edited["human_translation"] = "不应该被应用的人工译文。"
        raw[0] = json.dumps(edited, ensure_ascii=False)
        self._snapshot().write_text("\n".join(raw) + "\n", encoding="utf-8")
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must not OCR"))
        with self.assertRaises(TranslationUnitsError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("human_translation", str(context.exception))
        self.assertEqual(
            (self.output_dir / "book_zh.md").read_text(encoding="utf-8"), before_zh
        )
        self.assertNotIn("不应该被应用的人工译文。", before_zh)

    def test_reuse_ocr_fails_clearly_when_cache_is_missing(self) -> None:
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must not OCR"))
        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=FakeTranslationClient(),
                reuse_ocr=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("无法复用 OCR", str(context.exception))
        self.assertFalse((self.output_dir / "work" / "manifest.json").exists())
        self.assertFalse(
            (self.output_dir / "work" / "translation_cache.sqlite3").exists()
        )

    def test_reuse_does_not_mutate_cache_when_signatures_are_incompatible(self) -> None:
        self._run(self.client)
        manifest_path = self.output_dir / "work" / "manifest.json"
        before = manifest_path.read_text(encoding="utf-8")
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must not OCR"))

        self.config.ocr.confidence_threshold = 0.99
        self.config.ocr.strict_gate = True
        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=FakeTranslationClient(),
                translate_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("质量", str(context.exception))
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)

        self.config.ocr.confidence_threshold = 0.82
        self.config.ocr.strict_gate = False
        original = manifest_path.read_text(encoding="utf-8")
        incompatible = json.loads(original)
        incompatible["ocr_signature"]["algorithm"] = "legacy-unknown-backend"
        manifest_path.write_text(
            json.dumps(incompatible, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        altered = manifest_path.read_text(encoding="utf-8")
        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=FakeTranslationClient(),
                reuse_ocr=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("OCR 相关配置", str(context.exception))
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), altered)
        manifest_path.write_text(original, encoding="utf-8")

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            translate_only=True,
            ocr_engine_factory=no_engine,
        )
        self.assertEqual(result.failed_pages, [])
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())

    def test_reuse_rejects_interrupted_quality_pass_without_mutating_manifest(self) -> None:
        self._run(self.client)
        manifest_path = self.output_dir / "work" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["pages"][1]["ocr_retry_status"] = ""
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        before = manifest_path.read_text(encoding="utf-8")
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must not OCR"))
        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=FakeTranslationClient(),
                translate_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("质量复核流程尚未结束", str(context.exception))
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
