from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.errors import MissingApiKeyError
from novel_translator.pipeline import run_pipeline
from novel_translator.quality import QualityGateError
from novel_translator.reports import RETRY_FIELDS, read_csv_rows, write_csv
from novel_translator.errors import StageError
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    make_vertical_lines,
    page_lines_for_book,
)


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)

    def test_parse_only_exports_japanese_markdown_and_images(self) -> None:
        engine = FakeOcrEngine(page_lines_for_book())
        config = default_test_config()
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertIsNone(result.zh_markdown)
        self.assertTrue(result.jp_markdown.exists())
        self.assertFalse((self.output_dir / "book_zh.md").exists())
        markdown = result.jp_markdown.read_text(encoding="utf-8")
        self.assertIn("![封面](book_assets/page_0001_cover.jpg)", markdown)
        self.assertIn("![插图（第 3 页）](book_assets/page_0003_illustration.jpg)", markdown)
        self.assertIn("彼女は窓の外を見つめていた。", markdown)
        self.assertIn("二人は傘を手に取って扉を開けた。", markdown)
        self.assertLess(markdown.index("彼女は窓の外"), markdown.index("page_0003_illustration"))
        self.assertEqual(result.image_count, 2)
        self.assertTrue((self.output_dir / "book_assets" / "page_0001_cover.jpg").exists())
        self.assertTrue(
            (self.output_dir / "book_assets" / "page_0003_illustration.jpg").exists()
        )
        self.assertEqual(engine.calls, ["002.jpg", "003.jpg", "004.jpg"])
        self.assertTrue(engine.closed)

        manifest = json.loads(
            (self.output_dir / "work" / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual([page["kind"] for page in manifest["pages"]], ["cover", "body", "illustration", "body"])
        self.assertTrue((self.output_dir / "work" / "reports" / "ocr_quality.md").exists())
        body_page = manifest["pages"][1]
        self.assertIn("text_plausibility", body_page)
        self.assertIn("line_min_confidence", body_page)
        self.assertIn("suspicious_lines", body_page)
        quality_report = (
            self.output_dir / "work" / "reports" / "ocr_quality.md"
        ).read_text(encoding="utf-8")
        self.assertIn("行级提示（仅报告）", quality_report)
        self.assertIn("高置信度短页提示", quality_report)
        self.assertFalse((self.output_dir / "work" / "reports" / "translation_audit.csv").exists())

    def test_full_pipeline_and_second_run_uses_cache(self) -> None:
        config = default_test_config()
        engine = FakeOcrEngine(page_lines_for_book())
        client = FakeTranslationClient()
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertIsNotNone(result.zh_markdown)
        self.assertTrue(result.zh_markdown.exists())
        markdown = result.zh_markdown.read_text(encoding="utf-8")
        self.assertIn("这是用于验证翻译流程的中文测试译文", markdown)
        self.assertIn("![封面](book_assets/page_0001_cover.jpg)", markdown)
        self.assertIn("![插图（第 3 页）](book_assets/page_0003_illustration.jpg)", markdown)
        self.assertLess(markdown.index("这是用于验证"), markdown.index("插图（第 3 页）"))
        self.assertEqual(client.calls, 1)
        self.assertEqual(result.api_calls, 1)
        self.assertEqual(result.text_blocks, 4)
        self.assertEqual(result.translated_blocks, 4)
        self.assertTrue((self.output_dir / "work" / "translation_cache.sqlite3").exists())
        audit_rows = read_csv_rows(
            self.output_dir / "work" / "reports" / "translation_audit.csv"
        )
        self.assertEqual(len(audit_rows), 1)
        self.assertEqual(audit_rows[0]["status"], "pass")
        self.assertEqual(audit_rows[0]["provider"], "deepseek")
        self.assertEqual(audit_rows[0]["protocol"], "openai_chat")
        self.assertEqual(
            audit_rows[0]["context_paragraphs"],
            str(config.translation.context_paragraphs),
        )
        self.assertEqual(len(audit_rows[0]["prompt_hash"]), 64)
        self.assertEqual(len(audit_rows[0]["style_notes_hash"]), 64)
        summary_payload = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary_payload["translation"]["provider"], "deepseek")
        self.assertEqual(summary_payload["translation"]["protocol"], "openai_chat")
        self.assertEqual(
            summary_payload["translation"]["context_paragraphs"],
            config.translation.context_paragraphs,
        )
        self.assertEqual(len(summary_payload["translation"]["prompt_hash"]), 64)
        self.assertIn("ja_zh.json", summary_payload["translation"]["prompt_source"])
        self.assertEqual(result.provider, "deepseek")
        self.assertEqual(result.protocol, "openai_chat")
        self.assertTrue(engine.closed)

        client_two = FakeTranslationClient()

        def no_engine(_cfg):
            raise AssertionError("cached OCR should not load the OCR engine")

        result_two = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client_two,
            ocr_engine_factory=no_engine,
        )
        self.assertEqual(client_two.calls, 0)
        self.assertEqual(result_two.api_calls, 0)
        self.assertEqual(result_two.zh_markdown, result.zh_markdown)
        self.assertEqual(
            result_two.zh_markdown.read_text(encoding="utf-8"),
            markdown,
        )

    def test_strict_gate_then_accept_from_retry_csv(self) -> None:
        config = default_test_config()
        config.ocr.strict_gate = True
        config.ocr.confidence_threshold = 0.90
        pages = page_lines_for_book()
        pages["002.jpg"] = make_vertical_lines(
            [
                ["彼女は窓の外を見つめていた。", "雨はまだ降り続いている。"],
                ["「今日はどこにも行けないね」と", "彼は静かに言った。"],
            ],
            score=0.50,
        )
        engine = FakeOcrEngine(pages)
        client = FakeTranslationClient()
        handoffs: list[bool] = []
        with self.assertRaises(QualityGateError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                config,
                client=client,
                ocr_engine_factory=lambda _cfg: engine,
                ocr_organized_callback=lambda: handoffs.append(True),
            )
        self.assertEqual(context.exception.pages, [2])
        self.assertEqual(client.calls, 0)
        self.assertEqual(handoffs, [])
        report_path = self.output_dir / "work" / "reports" / "ocr_retry.csv"
        rows = read_csv_rows(report_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "blocking_review")
        rows[0]["decision"] = "accept"
        write_csv(report_path, RETRY_FIELDS, rows)

        def no_engine(_cfg):
            raise AssertionError("accepted OCR pages should not reload the engine")

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            ocr_engine_factory=no_engine,
        )
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        manifest = json.loads(
            (self.output_dir / "work" / "manifest.json").read_text(encoding="utf-8")
        )
        page_two = manifest["pages"][1]
        self.assertEqual(page_two["ocr_retry_status"], "accepted")
        self.assertTrue(page_two["review_accepted"])
        accepted_rows = read_csv_rows(report_path)
        self.assertEqual(accepted_rows[0]["status"], "accepted")

    def test_ocr_organized_callback_fires_after_cleanup_before_translation(self) -> None:
        config = default_test_config()
        engine = FakeOcrEngine(page_lines_for_book())
        client = FakeTranslationClient()
        events: list[tuple] = []
        document_path = self.output_dir / "work" / "document.json"

        def on_progress(phase: str, current: int, total: int, _message: str) -> None:
            events.append(("progress", phase, current, total))

        def on_ocr_organized() -> None:
            events.append(("handoff", document_path.exists()))

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            ocr_engine_factory=lambda _cfg: engine,
            progress_callback=on_progress,
            ocr_organized_callback=on_ocr_organized,
        )
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        self.assertEqual(client.calls, 1)
        handoff_indexes = [
            index for index, event in enumerate(events) if event[0] == "handoff"
        ]
        self.assertEqual(len(handoff_indexes), 1)
        handoff_index = handoff_indexes[0]
        self.assertEqual(events[handoff_index], ("handoff", True))
        clean_done = max(
            index
            for index, event in enumerate(events)
            if event[:4] == ("progress", "clean", 1, 1)
        )
        translate_started = min(
            index
            for index, event in enumerate(events)
            if event[0] == "progress" and event[1] == "translate"
        )
        self.assertLess(clean_done, handoff_index)
        self.assertLess(handoff_index, translate_started)

    def test_missing_api_key_is_rejected_before_ocr(self) -> None:
        config = default_test_config()
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}):
            with self.assertRaises(MissingApiKeyError):
                run_pipeline(self.input_dir, self.output_dir, config)
        self.assertFalse(self.output_dir.exists())

    def test_fmatter_page_is_exported_as_image_without_ocr_or_translation(self) -> None:
        (self.input_dir / "fmatter_002.jpg").write_bytes(
            (self.input_dir / "004.jpg").read_bytes()
        )
        config = default_test_config()
        engine = FakeOcrEngine(page_lines_for_book())
        client = FakeTranslationClient()
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertNotIn("fmatter_002.jpg", engine.calls)
        self.assertEqual(result.image_count, 3)
        self.assertEqual(result.text_blocks, 4)
        self.assertEqual(client.calls, 1)
        markdown = result.zh_markdown.read_text(encoding="utf-8")
        self.assertIn("page_0005_illustration.jpg", markdown)
        manifest = json.loads(
            (self.output_dir / "work" / "manifest.json").read_text(encoding="utf-8")
        )
        last = manifest["pages"][-1]
        self.assertEqual(last["filename"], "fmatter_002.jpg")
        self.assertEqual(last["kind"], "illustration")
        self.assertEqual(last["ocr_status"], "skipped")

    def test_configured_illustration_word_skips_ocr_and_exports_image(self) -> None:
        (self.input_dir / "005_custom.jpg").write_bytes(
            (self.input_dir / "004.jpg").read_bytes()
        )
        config = default_test_config()
        config.filename_hints.illustration.append("*custom*")
        engine = FakeOcrEngine(page_lines_for_book())
        client = FakeTranslationClient()
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertNotIn("005_custom.jpg", engine.calls)
        self.assertEqual(result.image_count, 3)
        self.assertEqual(result.text_blocks, 4)
        self.assertEqual(client.calls, 1)
        markdown = result.zh_markdown.read_text(encoding="utf-8")
        self.assertIn("page_0005_illustration.jpg", markdown)
        manifest = json.loads(
            (self.output_dir / "work" / "manifest.json").read_text(encoding="utf-8")
        )
        last = manifest["pages"][-1]
        self.assertEqual(last["filename"], "005_custom.jpg")
        self.assertEqual(last["kind"], "illustration")
        self.assertEqual(last["ocr_status"], "skipped")

    def test_filter_word_change_blocks_reuse_until_normal_run(self) -> None:
        config = default_test_config()
        engine = FakeOcrEngine(page_lines_for_book())
        run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: engine,
        )
        manifest_path = self.output_dir / "work" / "manifest.json"
        before = manifest_path.read_text(encoding="utf-8")

        changed = default_test_config()
        changed.filename_hints.illustration.append("*002*")

        def no_engine(_cfg):
            raise AssertionError("a changed filter library must not silently reuse old OCR classification")

        with self.assertRaises(StageError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                changed,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("文件名过滤词库", str(context.exception))
        self.assertEqual(manifest_path.read_text(encoding="utf-8"), before)

        engine_two = FakeOcrEngine(page_lines_for_book())
        run_pipeline(
            self.input_dir,
            self.output_dir,
            changed,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: engine_two,
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["pages"][1]["hint_kind"], "illustration")
        self.assertEqual(manifest["pages"][1]["kind"], "illustration")
        self.assertEqual(manifest["pages"][1]["ocr_status"], "skipped")
        self.assertNotIn("002.jpg", engine_two.calls)

    def test_parse_only_ignores_broken_snapshot_and_moves_old_zh_to_stale(self) -> None:
        config = default_test_config()
        first = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=FakeTranslationClient(),
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertTrue(first.zh_markdown and first.zh_markdown.exists())
        old_zh = first.zh_markdown.read_text(encoding="utf-8")
        units_path = self.output_dir / "work" / "translation_units.jsonl"
        units_path.write_text("{broken json", encoding="utf-8")

        def no_engine(_cfg):
            raise AssertionError("cached parse-only run must not load the OCR engine")

        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            parse_only=True,
            ocr_engine_factory=no_engine,
        )
        self.assertIsNone(result.zh_markdown)
        stale = self.output_dir / "book_zh.stale.md"
        self.assertEqual(stale.read_text(encoding="utf-8"), old_zh)
        self.assertFalse((self.output_dir / "book_zh.md").exists())
        self.assertEqual(units_path.read_text(encoding="utf-8"), "{broken json")
        summary = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary["outputs"]["stale_zh_markdown"], str(stale))
        self.assertTrue(any("旧中文稿" in warning for warning in summary["warnings"]))

    def test_quality_only_upgrade_reevaluates_cached_lines_without_ocr_engine(self) -> None:
        config = default_test_config()
        run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            parse_only=True,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        manifest_path = self.output_dir / "work" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        body_page = manifest["pages"][1]
        for key in (
            "text_plausibility",
            "line_min_confidence",
            "low_confidence_line_count",
            "decoration_line_count",
            "suspicious_lines",
        ):
            body_page.pop(key, None)
        manifest["quality_signature"] = {
            **manifest["quality_signature"],
            "algorithm": "quality-v2",
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        def no_engine(_cfg):
            raise AssertionError("quality-only upgrade must reuse cached OCR lines")

        run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            parse_only=True,
            ocr_engine_factory=no_engine,
        )
        upgraded = json.loads(manifest_path.read_text(encoding="utf-8"))
        upgraded_page = upgraded["pages"][1]
        self.assertIn("text_plausibility", upgraded_page)
        self.assertIn("line_min_confidence", upgraded_page)
        self.assertIn("suspicious_lines", upgraded_page)
        self.assertEqual(upgraded_page["ocr_status"], "done")
        self.assertEqual(upgraded["quality_signature"]["algorithm"], "quality-v3")


if __name__ == "__main__":
    unittest.main()
