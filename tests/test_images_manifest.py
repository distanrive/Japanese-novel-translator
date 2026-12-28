from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from novel_translator.config import AppConfig, FilenameHintsConfig
from novel_translator.images import (
    ImageFolderError,
    inspect_images,
    scan_image_paths,
)
from novel_translator.manifest import (
    create_manifest,
    hint_page_kind,
    prepare_manifest,
    quality_signature,
    reuse_compatibility_error,
    save_manifest,
    validate_cached_ocr,
)
from novel_translator.utils import natural_key
from tests.support import make_book_images


class ImageAndManifestTests(unittest.TestCase):
    def test_natural_sorting(self) -> None:
        names = ["10.jpg", "2.jpg", "1.jpg", "page_2.png", "page_10.png", "page_1.png"]
        ordered = sorted(names, key=lambda value: (natural_key(value), value))
        self.assertEqual(
            ordered,
            ["1.jpg", "2.jpg", "10.jpg", "page_1.png", "page_2.png", "page_10.png"],
        )

    def test_scan_only_top_level_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_book_images(root)
            (root / "readme.txt").write_text("x", encoding="utf-8")
            (root / "._001.jpg").write_text("hidden", encoding="utf-8")
            nested = root / "sub"
            nested.mkdir()
            (nested / "009.jpg").write_text("nested", encoding="utf-8")
            paths = scan_image_paths(root)
            self.assertEqual([path.name for path in paths], ["001.jpg", "002.jpg", "003.jpg", "004.jpg"])

    def test_empty_folder_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ImageFolderError):
                scan_image_paths(Path(tmp))
            with self.assertRaises(ImageFolderError):
                scan_image_paths(Path(tmp) / "missing")

    def test_inspect_images_reports_visual_features(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            make_book_images(Path(tmp))
            images = inspect_images(Path(tmp))
            self.assertEqual([image.filename for image in images], ["001.jpg", "002.jpg", "003.jpg", "004.jpg"])
            cover, body, illustration, _ = images
            self.assertEqual((cover.width, cover.height), (1200, 1700))
            self.assertGreater(cover.color_ratio, 0.3)
            self.assertLess(body.ink_ratio, 0.05)
            self.assertLess(body.color_ratio, 0.02)
            self.assertGreater(illustration.ink_ratio, 0.18)
            self.assertTrue(all(len(image.sha256) == 64 for image in images))

    def test_filename_hints(self) -> None:
        self.assertEqual(hint_page_kind("cover_001.jpg", 1)[0], "cover")
        self.assertEqual(hint_page_kind("my_illust_02.png", 2)[0], "illustration")
        self.assertEqual(hint_page_kind("colour_page.jpg", 3)[0], "illustration")
        self.assertEqual(hint_page_kind("fmatter_001.jpg", 2)[0], "illustration")
        self.assertEqual(hint_page_kind("fmatter2.png", 3)[0], "illustration")
        self.assertEqual(hint_page_kind("p-FMATTER-extra.jpg", 3)[0], "illustration")
        self.assertEqual(hint_page_kind("0256 p-allcover-001.png", 256)[0], "cover")
        self.assertEqual(hint_page_kind("CoVeR-spread.png", 10)[0], "cover")
        # bookwalker is no longer a default keyword; it can be added in config.
        self.assertEqual(hint_page_kind("0259 p-bookwalker.png", 259)[0], "unknown")
        self.assertEqual(hint_page_kind("P-BookWalker-copy.png", 260)[0], "unknown")
        self.assertEqual(hint_page_kind("toc.jpg", 4)[0], "toc")
        self.assertEqual(hint_page_kind("colophon.png", 5)[0], "copyright")
        # Per user decision, "cover" anywhere (case-insensitive) is an image page.
        self.assertEqual(hint_page_kind("discover.jpg", 6)[0], "cover")
        self.assertEqual(hint_page_kind("001.jpg", 1)[0], "cover")
        self.assertEqual(hint_page_kind("002.jpg", 2)[0], "unknown")

    def test_filename_hint_library_is_configurable(self) -> None:
        hints = FilenameHintsConfig()
        hints.blank = ["*scan-gap*", "余白"]
        hints.illustration = ["*art*", "挿絵"]
        self.assertEqual(hint_page_kind("p-SCAN-GAP-001.jpg", 2, hints)[0], "blank")
        self.assertEqual(hint_page_kind("余白ページ.png", 3, hints)[0], "blank")
        self.assertEqual(hint_page_kind("p-art-02.jpg", 4, hints)[0], "illustration")
        self.assertEqual(hint_page_kind("挿絵2.png", 5, hints)[0], "illustration")
        # Plain ASCII keywords keep whole-word matching; wildcards opt into
        # substring matching without code changes.
        hints.cover = ["cover"]
        self.assertEqual(hint_page_kind("0256 p-allcover-001.png", 2, hints)[0], "unknown")
        hints.cover = ["*cover*"]
        self.assertEqual(hint_page_kind("0256 p-allcover-001.png", 2, hints)[0], "cover")
        hints.cover = ["c?ver*"]
        self.assertEqual(hint_page_kind("c0ver_01.jpg", 2, hints)[0], "cover")
        self.assertEqual(hint_page_kind("c00ver_01.jpg", 2, hints)[0], "unknown")
        # Clearing a kind works; the first-page cover fallback is not a keyword.
        hints.blank = []
        self.assertEqual(hint_page_kind("bookwalker.png", 5, hints)[0], "unknown")
        empty = FilenameHintsConfig(cover=[], illustration=[], toc=[], copyright=[], blank=[])
        self.assertEqual(hint_page_kind("toc.jpg", 4, empty)[0], "unknown")
        self.assertEqual(hint_page_kind("toc.jpg", 1, empty)[0], "cover")
        # Earlier kinds win over later ones, just like before.
        priority = FilenameHintsConfig()
        priority.cover = ["*book*"]
        self.assertEqual(hint_page_kind("p-bookwalker.png", 3, priority)[0], "cover")

    def test_manifest_skips_cover_ocr_and_resumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_book_images(root)
            images = inspect_images(root)
            config = AppConfig()
            manifest = create_manifest(root, images, config)
            pages = manifest["pages"]
            self.assertEqual(pages[0]["kind"], "cover")
            self.assertEqual(pages[0]["ocr_status"], "skipped")
            self.assertEqual(pages[1]["ocr_status"], "pending")
            self.assertEqual(pages[2]["kind"], "unknown")
            self.assertEqual(pages[2]["ocr_status"], "pending")

            path = Path(tmp) / "work" / "manifest.json"
            save_manifest(path, manifest)
            # Simulate one completed OCR page with cached metrics.
            pages[1].update(
                {
                    "ocr_status": "done",
                    "kind": "body",
                    "writing_mode": "vertical-rl",
                    "ocr_retry_status": "not_needed",
                }
            )
            save_manifest(path, manifest)
            again = prepare_manifest(path, root, images, config)
            self.assertEqual(again["pages"][1]["ocr_status"], "done")
            self.assertEqual(again["pages"][1]["ocr_retry_status"], "not_needed")

            # Quality-only changes clear review state but keep OCR output.
            changed = AppConfig()
            changed.ocr.confidence_threshold = 0.91
            self.assertNotEqual(quality_signature(changed), quality_signature(config))
            ratio = AppConfig()
            ratio.ocr.text_ratio_threshold = 0.7
            self.assertNotEqual(quality_signature(ratio), quality_signature(config))
            self.assertFalse(hasattr(config.ocr, "auto_retry"))
            self.assertFalse(hasattr(config.ocr, "retry_timeout_seconds"))
            prepared = prepare_manifest(path, root, images, changed)
            self.assertEqual(prepared["pages"][1]["ocr_status"], "done")
            self.assertEqual(prepared["pages"][1]["ocr_retry_status"], "")
            self.assertEqual(prepared["pages"][0]["ocr_status"], "skipped")

    def test_validate_cached_ocr_invalidates_missing_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_book_images(root)
            images = inspect_images(root)
            config = AppConfig()
            manifest = create_manifest(root, images, config)
            raw_dir = Path(tmp) / "raw"
            raw_dir.mkdir()
            manifest["pages"][1].update({"ocr_status": "done", "kind": "body"})
            manifest["pages"][2].update({"ocr_status": "error", "kind": "body", "ocr_error": "boom"})
            invalidated = validate_cached_ocr(manifest, raw_dir)
            self.assertEqual(invalidated, 2)
            self.assertEqual(manifest["pages"][1]["ocr_status"], "pending")
            self.assertEqual(manifest["pages"][2]["ocr_status"], "pending")
            self.assertEqual(manifest["pages"][2]["ocr_error"], "")

    def test_prepare_manifest_reclassifies_new_fmatter_image_without_resetting_others(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_book_images(root)
            (root / "fmatter_002.jpg").write_bytes((root / "004.jpg").read_bytes())
            images = inspect_images(root)
            config = AppConfig()
            path = root / "work" / "manifest.json"
            manifest = create_manifest(root, images, config)
            manifest["pages"][1]["ocr_status"] = "done"
            manifest["pages"][1]["kind"] = "body"
            last = manifest["pages"][-1]
            # Simulate an old manifest where fmatter was not recognized yet.
            last.update(
                {
                    "hint_kind": "unknown",
                    "kind": "body",
                    "ocr_status": "done",
                    "export_status": "pending",
                }
            )
            save_manifest(path, manifest)
            prepared = prepare_manifest(path, root, images, config)
            self.assertEqual(prepared["pages"][1]["ocr_status"], "done")
            self.assertEqual(prepared["pages"][-1]["hint_kind"], "illustration")
            self.assertEqual(prepared["pages"][-1]["ocr_status"], "skipped")
            self.assertEqual(prepared["pages"][-1]["export_status"], "included")

    def test_prepare_manifest_applies_filter_word_changes_and_preserves_other_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_book_images(root)
            (root / "005_custom.jpg").write_bytes((root / "004.jpg").read_bytes())
            (root / "006_bookwalker.jpg").write_bytes((root / "004.jpg").read_bytes())
            images = inspect_images(root)
            config = AppConfig().normalize()
            config.filename_hints.blank.append("*bookwalker*")
            path = root / "work" / "manifest.json"
            manifest = create_manifest(root, images, config)
            manifest["pages"][1].update(
                {
                    "ocr_status": "done",
                    "kind": "body",
                    "ocr_retry_status": "not_needed",
                }
            )
            save_manifest(path, manifest)
            self.assertEqual(manifest["pages"][4]["hint_kind"], "unknown")
            self.assertEqual(manifest["pages"][5]["hint_kind"], "blank")

            changed = AppConfig().normalize()
            changed.filename_hints.illustration.append("*custom*")
            reuse_error = reuse_compatibility_error(manifest, images, changed)
            self.assertIn("文件名过滤词库", reuse_error)

            prepared = prepare_manifest(path, root, images, changed)
            self.assertEqual(prepared["pages"][1]["ocr_status"], "done")
            self.assertEqual(prepared["pages"][1]["ocr_retry_status"], "not_needed")
            custom = prepared["pages"][4]
            self.assertEqual(custom["hint_kind"], "illustration")
            self.assertEqual(custom["kind"], "illustration")
            self.assertEqual(custom["ocr_status"], "skipped")
            self.assertEqual(custom["export_status"], "included")
            bookwalker = prepared["pages"][5]
            self.assertEqual(bookwalker["hint_kind"], "unknown")
            self.assertEqual(bookwalker["ocr_status"], "pending")
            self.assertEqual(bookwalker["export_status"], "pending")

            restored = prepare_manifest(path, root, images, AppConfig().normalize())
            self.assertEqual(restored["pages"][1]["ocr_status"], "done")
            self.assertEqual(restored["pages"][4]["hint_kind"], "unknown")
            self.assertEqual(restored["pages"][4]["ocr_status"], "pending")
            self.assertEqual(restored["pages"][5]["hint_kind"], "unknown")
            self.assertEqual(restored["pages"][5]["ocr_status"], "pending")


if __name__ == "__main__":
    unittest.main()
