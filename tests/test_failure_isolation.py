from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.config import AppConfig
from novel_translator.images import ImageFolderError, inspect_images
from novel_translator.manifest import (
    MANIFEST_VERSION,
    create_manifest,
    mark_page_failed,
    prepare_manifest,
    save_manifest,
    validate_cached_ocr,
)
from novel_translator.pipeline import Reporter, run_pipeline
from novel_translator.reports import read_csv_rows
from novel_translator.ocr_engine import OcrEngineError
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    page_lines_for_book,
)


class FailingOcrEngine(FakeOcrEngine):
    def recognize(self, image_path: Path):
        if Path(image_path).name == "002.jpg":
            self.calls.append("002.jpg")
            raise RuntimeError("simulated OCR failure")
        return super().recognize(image_path)


class FailureIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)

    def test_preflight_aggregates_bad_files_and_can_keep_placeholders(self) -> None:
        (self.input_dir / "002.jpg").write_bytes(b"not an image")
        (self.input_dir / "005.jpg").write_bytes(b"")
        with self.assertRaises(ImageFolderError) as context:
            inspect_images(self.input_dir)
        message = str(context.exception)
        self.assertIn("002.jpg", message)
        self.assertIn("005.jpg", message)
        self.assertIn("未开始 OCR", message)

        images = inspect_images(self.input_dir, allow_invalid=True)
        self.assertEqual(len(images), 5)
        self.assertTrue(images[1].error)
        self.assertTrue(images[4].error)
        self.assertIn("0 字节", images[4].error)
        self.assertFalse(images[0].error)
        self.assertFalse(images[2].error)

    def test_v2_manifest_migrates_and_one_changed_image_keeps_other_ocr(self) -> None:
        images = inspect_images(self.input_dir)
        config = AppConfig()
        manifest = create_manifest(self.input_dir, images, config)
        manifest["version"] = 2
        for page in manifest["pages"]:
            page.pop("export_status", None)
            page.pop("failure_stage", None)
            page.pop("failure_reason", None)
        manifest["pages"][1].update(
            {"kind": "body", "ocr_status": "done", "ocr_retry_status": "not_needed"}
        )
        path = self.root / "work" / "manifest.json"
        save_manifest(path, manifest)
        raw_dir = self.root / "work" / "ocr_raw"
        raw_dir.mkdir(parents=True)
        (raw_dir / "page_0002.json").write_text("{}", encoding="utf-8")

        # Corrupt one later image, then rescan in continue mode.
        (self.input_dir / "004.jpg").write_bytes(b"broken later page")
        images_two = inspect_images(self.input_dir, allow_invalid=True)
        prepared = prepare_manifest(path, self.input_dir, images_two, config)
        self.assertEqual(prepared["version"], MANIFEST_VERSION)
        self.assertIn("export_status", prepared["pages"][1])
        self.assertEqual(prepared["pages"][1]["ocr_status"], "done")
        self.assertEqual(validate_cached_ocr(prepared, raw_dir), 0)
        self.assertEqual(prepared["pages"][3]["export_status"], "failed")
        self.assertEqual(prepared["pages"][3]["failure_stage"], "preflight")

    def test_preflight_failure_is_not_retried_as_transient_ocr_error(self) -> None:
        images = inspect_images(self.input_dir, allow_invalid=True)
        manifest = create_manifest(self.input_dir, images, AppConfig())
        mark_page_failed(
            manifest["pages"][1], "preflight", "图片文件为空（0 字节）：002.jpg"
        )
        self.assertEqual(validate_cached_ocr(manifest, self.root), 0)
        self.assertEqual(manifest["pages"][1]["ocr_status"], "error")
        self.assertEqual(manifest["pages"][1]["failure_stage"], "preflight")

        mark_page_failed(manifest["pages"][3], "ocr", "transient")
        self.assertEqual(validate_cached_ocr(manifest, self.root), 1)
        self.assertEqual(manifest["pages"][3]["ocr_status"], "pending")
        self.assertEqual(manifest["pages"][3]["failure_stage"], "")

    def test_default_failure_still_raises_then_continue_exports_other_pages(self) -> None:
        config = default_test_config()
        client = FakeTranslationClient()
        with self.assertRaises(OcrEngineError):
            run_pipeline(
                self.input_dir,
                self.output_dir,
                config,
                client=client,
                ocr_engine_factory=lambda _cfg: FailingOcrEngine(page_lines_for_book()),
            )
        self.assertEqual(client.calls, 0)
        manifest_path = self.output_dir / "work" / "manifest.json"
        failed_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(failed_manifest["pages"][1]["ocr_status"], "error")
        self.assertEqual(failed_manifest["pages"][3]["ocr_status"], "pending")

        engine = FailingOcrEngine(page_lines_for_book())
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=client,
            continue_on_page_error=True,
            ocr_engine_factory=lambda _cfg: engine,
        )
        self.assertEqual(result.failed_pages, [2])
        self.assertEqual(client.calls, 1)
        self.assertIn("002.jpg", engine.calls)
        self.assertIn("004.jpg", engine.calls)
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        zh = result.zh_markdown.read_text(encoding="utf-8")
        self.assertIn("这是用于验证翻译流程的中文测试译文", zh)
        self.assertNotIn("雨はまだ降り続いている", result.jp_markdown.read_text(encoding="utf-8"))
        self.assertTrue(any("未包含在导出中" in warning for warning in result.warnings))

        rows = read_csv_rows(self.output_dir / "work" / "reports" / "failed_pages.csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["page"], "0002")
        self.assertEqual(rows[0]["stage"], "ocr")
        self.assertIn("simulated OCR failure", rows[0]["reason"])
        summary = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary["pages"]["failed"], 1)
        self.assertEqual(summary["ocr"]["failed_pages"], [2])
        self.assertTrue(summary["ocr"]["continue_on_page_error"])
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["pages"][1]["export_status"], "failed")
        self.assertEqual(manifest["pages"][1]["failure_stage"], "ocr")
        self.assertEqual(manifest["pages"][3]["ocr_status"], "done")

    def test_corrupt_image_continue_exports_only_valid_pages(self) -> None:
        config = default_test_config()
        (self.input_dir / "002.jpg").write_bytes(b"broken body page")
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=FakeTranslationClient(),
            continue_on_page_error=True,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertEqual(result.failed_pages, [2])
        rows = read_csv_rows(self.output_dir / "work" / "reports" / "failed_pages.csv")
        self.assertEqual(rows[0]["stage"], "preflight")
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        self.assertNotIn("雨はまだ降り続いている", result.jp_markdown.read_text(encoding="utf-8"))

    def test_run_log_is_archived_and_retention_is_bounded(self) -> None:
        logs = self.root / "logs"
        first = Reporter(logs / "run.log", None, None, keep=2)
        first.log("first run failed")
        first.log("per-page detail", detail=True)
        second = Reporter(logs / "run.log", None, None, keep=2)
        second.log("second run")
        archives = sorted(logs.glob("run_[0-9]*.log"))
        self.assertEqual(len(archives), 1)
        self.assertIn("first run failed", archives[0].read_text(encoding="utf-8"))
        self.assertNotIn("first run failed", (logs / "run.log").read_text(encoding="utf-8"))
        detail_archives = sorted(logs.glob("run_detail_[0-9]*.log"))
        self.assertEqual(len(detail_archives), 1)
        self.assertIn("per-page detail", detail_archives[0].read_text(encoding="utf-8"))
        self.assertNotIn("per-page detail", (logs / "run.log").read_text(encoding="utf-8"))
        self.assertNotIn("per-page detail", (logs / "run_detail.log").read_text(encoding="utf-8"))

        third = Reporter(logs / "run.log", None, None, keep=2)
        third.log("third run")
        archives = sorted(logs.glob("run_[0-9]*.log"))
        self.assertEqual(len(archives), 1)
        self.assertIn("second run", archives[0].read_text(encoding="utf-8"))
        self.assertNotIn("first run failed", archives[0].read_text(encoding="utf-8"))
        detail_archives = sorted(logs.glob("run_detail_[0-9]*.log"))
        self.assertEqual(len(detail_archives), 1)
        self.assertIn("second run", detail_archives[0].read_text(encoding="utf-8"))

        no_history = Reporter(logs / "run.log", None, None, keep=0)
        no_history.log("current only")
        self.assertEqual(list(logs.glob("run_[0-9]*.log")), [])
        self.assertEqual(list(logs.glob("run_detail_[0-9]*.log")), [])
        self.assertIn("current only", (logs / "run.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
