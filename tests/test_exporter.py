from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from novel_translator.document import Document, ImageBlock, TextBlock
from novel_translator.exporter import ExportError, export_book


class ExporterTests(unittest.TestCase):
    def test_exports_images_and_replaces_stale_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image_path = root / "cover.tif"
            Image.new("RGB", (80, 120), (80, 60, 140)).save(image_path)
            output = root / "out"
            stale = output / "book_assets"
            stale.mkdir(parents=True)
            (stale / "old.jpg").write_bytes(b"old")
            document = Document(
                items=[
                    ImageBlock(page_index=1, source_path=image_path, kind="cover", filename="cover.tif"),
                    TextBlock(text="本文。", start_page=1, end_page=1, block_id=0),
                ]
            )
            result = export_book(document, output, "book", include_translation=False)
            self.assertIsNone(result.zh_markdown)
            self.assertTrue(result.jp_markdown.exists())
            self.assertEqual(result.asset_count, 1)
            self.assertFalse((stale / "old.jpg").exists())
            asset = stale / "page_0001_cover.png"
            self.assertTrue(asset.exists())
            markdown = result.jp_markdown.read_text(encoding="utf-8")
            self.assertIn("![封面](book_assets/page_0001_cover.png)", markdown)
            self.assertIn("本文。", markdown)

    def test_translation_requires_translated_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            document = Document(
                items=[TextBlock(text="本文。", start_page=1, end_page=1, block_id=0)]
            )
            with self.assertRaises(ExportError):
                export_book(document, root / "out", "book", include_translation=True)

    def test_empty_document_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ExportError):
                export_book(Document(), Path(tmp) / "out", "book", include_translation=False)

    def test_non_translation_export_moves_previous_zh_to_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "out"
            output.mkdir()
            (output / "book_zh.md").write_text("旧中文稿", encoding="utf-8")
            document = Document(
                items=[TextBlock(text="本文。", start_page=1, end_page=1, block_id=0)]
            )
            result = export_book(document, output, "book", include_translation=False)
            self.assertIsNone(result.zh_markdown)
            self.assertEqual(result.stale_translation, output / "book_zh.stale.md")
            self.assertFalse((output / "book_zh.md").exists())
            self.assertEqual(
                (output / "book_zh.stale.md").read_text(encoding="utf-8"), "旧中文稿"
            )
            self.assertTrue(result.jp_markdown.exists())


if __name__ == "__main__":
    unittest.main()
