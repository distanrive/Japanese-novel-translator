from __future__ import annotations

import unittest
from pathlib import Path

from novel_translator.config import AppConfig
from novel_translator.document import (
    Document,
    ImageBlock,
    TextBlock,
    build_document,
    render_markdown,
)
from novel_translator.ocr_engine import VERTICAL
from novel_translator.text_processing import (
    PageLines,
    apply_corrections,
    build_local_blocks,
    clean_page_lines,
    collect_repeated_margin_texts,
    is_terminated_text,
    normalize_section_marker,
    remove_margin_lines,
)
from tests.support import make_line, make_vertical_lines


class TextProcessingTests(unittest.TestCase):
    def test_terminated_text(self) -> None:
        self.assertTrue(is_terminated_text("彼女は窓の外を見つめていた。"))
        self.assertTrue(is_terminated_text("「今日はどこにも行けないね」"))
        self.assertTrue(is_terminated_text("……"))
        self.assertFalse(is_terminated_text("「今日はどこにも行けないね」と"))
        self.assertFalse(is_terminated_text("彼はまだ話し"))
        self.assertFalse(is_terminated_text("「まだ終わっていない"))
        self.assertTrue(is_terminated_text(""))

    def test_section_markers(self) -> None:
        self.assertEqual(normalize_section_marker("1"), "1")
        self.assertEqual(normalize_section_marker("０２"), "2")
        self.assertIsNone(normalize_section_marker("100"))
        self.assertIsNone(normalize_section_marker("0"))
        self.assertIsNone(normalize_section_marker("一"))
        self.assertIsNone(normalize_section_marker("1章"))

    def test_conservative_corrections_do_not_touch_names(self) -> None:
        self.assertEqual(apply_corrections("出られなかた")[0], "出られなかった")
        self.assertEqual(apply_corrections("アレイスター")[0], "アレイスター")
        corrected, changes = apply_corrections("だた")
        self.assertEqual(corrected, "だった")
        self.assertEqual(changes[0][0].label, "missing_small_tsu")

    def test_contextual_corrections_require_their_neighbouring_text(self) -> None:
        self.assertEqual(apply_corrections("じと外界を見る")[0], "じっと外界を見る")
        self.assertEqual(apply_corrections("じとり")[0], "じとり")
        self.assertEqual(apply_corrections("財産を乗取った")[0], "財産を乗っ取った")
        self.assertEqual(apply_corrections("覆そう")[0], "覆そう")
        self.assertEqual(apply_corrections("罪を覆そう")[0], "罪を覆っそう")
        self.assertEqual(apply_corrections("覆った")[0], "覆った")

    def test_clean_page_lines_keeps_legitimate_kana(self) -> None:
        lines = [
            make_line("受話器の向こうから知らない声がした。", x=1000, y=200),
            make_line("小さく笑った。", x=900, y=200),
            make_line("出られなかた", x=800, y=200),
        ]
        page = PageLines(index=1, filename="002.jpg", lines=lines, mode=VERTICAL, width=1200, height=1700)
        cleaned, corrections = clean_page_lines(page)
        self.assertEqual(cleaned.lines[0].text, "受話器の向こうから知らない声がした。")
        self.assertEqual(cleaned.lines[1].text, "小さく笑った。")
        self.assertEqual(cleaned.lines[2].text, "出られなかった")
        self.assertEqual(len(corrections), 1)

    def test_margin_lines_are_removed(self) -> None:
        page = PageLines(
            index=1,
            filename="002.jpg",
            lines=[
                make_line("第一章", x=100, y=20, width=80, height=30),
                make_line("本文です。", x=1000, y=300, width=44, height=300),
                make_line("23", x=560, y=1640, width=32, height=25),
                make_line("作品名 13", x=500, y=1640, width=200, height=25),
            ],
            mode=VERTICAL,
            width=1200,
            height=1700,
        )
        manifest_page = {"width": 1200, "height": 1700}
        kept, records = remove_margin_lines(
            page,
            manifest_page,
            {("第一章", "top"), ("作品名 13", "bottom")},
        )
        self.assertEqual([line.text for line in kept.lines], ["本文です。"])
        self.assertEqual(len(records), 3)
        self.assertTrue(any(record["reason"] == "page number" for record in records))
        self.assertTrue(
            any(record["reason"] == "repeated header/footer" for record in records)
        )

    def test_title_only_page_is_preserved(self) -> None:
        page = PageLines(
            index=1,
            filename="002.jpg",
            lines=[
                make_line("第一章", x=100, y=20, width=80, height=30),
                make_line("23", x=560, y=1640, width=32, height=25),
            ],
            mode=VERTICAL,
            width=1200,
            height=1700,
        )
        kept, records = remove_margin_lines(page, {"width": 1200, "height": 1700})
        self.assertEqual([line.text for line in kept.lines], ["第一章"])
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["reason"], "page number")

    def test_margin_rule_keeps_edge_sentences_without_repeated_evidence(self) -> None:
        page = PageLines(
            index=1,
            filename="002.jpg",
            lines=[
                make_line("る。", x=143, y=46, width=36, height=50),
                make_line("本文です。", x=1000, y=300, width=44, height=700),
                make_line("編集者は満足そうに頷いた。", x=800, y=1580, width=44, height=100),
            ],
            mode=VERTICAL,
            width=1200,
            height=1700,
        )
        kept, records = remove_margin_lines(page, {"width": 1200, "height": 1700})
        self.assertEqual(
            [line.text for line in kept.lines],
            ["る。", "本文です。", "編集者は満足そうに頷いた。"],
        )
        self.assertEqual(records, [])

    def test_repeated_margin_label_is_removed_only_when_seen_on_two_pages(self) -> None:
        lines_page_one = [
            make_line("作品名", x=500, y=20, width=200, height=20),
            make_line("本文一。", x=1000, y=300, width=44, height=700),
        ]
        lines_page_two = [
            make_line("作品名", x=500, y=20, width=200, height=20),
            make_line("本文二。", x=1000, y=300, width=44, height=700),
        ]
        pages = [
            {"index": 1, "kind": "body", "height": 1700, "export_status": "pending"},
            {"index": 2, "kind": "body", "height": 1700, "export_status": "pending"},
        ]
        repeated = collect_repeated_margin_texts(
            {1: lines_page_one, 2: lines_page_two}, pages
        )
        self.assertEqual(repeated, {("作品名", "top")})
        kept, records = remove_margin_lines(
            PageLines(1, "001.jpg", lines_page_one, VERTICAL, 1200, 1700),
            {"width": 1200, "height": 1700},
            repeated,
        )
        self.assertEqual([line.text for line in kept.lines], ["本文一。"])
        self.assertEqual(records[0]["reason"], "repeated header/footer")

    def test_local_blocks_from_indented_columns(self) -> None:
        lines = make_vertical_lines(
            [
                ["彼女は窓の外を見つめていた。", "雨はまだ降り続いている。"],
                ["「今日はどこにも行けないね」と", "彼は静かに言った。"],
            ]
        )
        page = PageLines(index=1, filename="002.jpg", lines=lines, mode=VERTICAL, width=1200, height=1700)
        blocks = build_local_blocks(page)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(
            blocks[0].text, "彼女は窓の外を見つめていた。雨はまだ降り続いている。"
        )
        self.assertEqual(blocks[1].text, "「今日はどこにも行けないね」と彼は静かに言った。")
        self.assertTrue(blocks[0].explicit_start)
        self.assertTrue(blocks[1].explicit_start)

    def test_section_marker_becomes_heading_block(self) -> None:
        page = PageLines(
            index=1,
            filename="002.jpg",
            lines=[
                make_line("第一段落。", x=1000, y=200, width=40, height=200),
                make_line("1", x=950, y=100, width=40, height=40),
                make_line("第二段落。", x=900, y=200, width=40, height=200),
            ],
            mode=VERTICAL,
            width=1200,
            height=1700,
        )
        blocks = build_local_blocks(page)
        self.assertEqual([block.text for block in blocks], ["第一段落。", "1", "第二段落。"])
        self.assertEqual(blocks[1].heading_level, 2)

    def test_build_document_orders_images_and_text(self) -> None:
        manifest = {
            "input_dir": "C:/book",
            "pages": [
                {"index": 1, "filename": "001.jpg", "kind": "body", "width": 1200, "height": 1700},
                {"index": 2, "filename": "002.jpg", "kind": "illustration", "width": 1200, "height": 1700},
                {"index": 3, "filename": "003.jpg", "kind": "body", "width": 1200, "height": 1700},
            ],
        }
        raw = {
            1: make_vertical_lines([["最初の段落。"]]),
            3: make_vertical_lines([["次の段落。"]]),
        }
        result = build_document(manifest, raw, AppConfig())
        self.assertEqual(len(result.document.items), 3)
        self.assertIsInstance(result.document.items[0], TextBlock)
        self.assertIsInstance(result.document.items[1], ImageBlock)
        self.assertIsInstance(result.document.items[2], TextBlock)
        self.assertEqual(result.document.items[1].page_index, 2)
        self.assertEqual(result.document.items[1].filename, "002.jpg")
        self.assertEqual(result.document.items[0].text, "最初の段落。")
        self.assertEqual(result.document.items[2].text, "次の段落。")
        self.assertEqual(set(result.page_texts), {1, 3})

    def test_sentence_continues_across_pages(self) -> None:
        manifest = {
            "input_dir": "C:/book",
            "pages": [
                {"index": 1, "filename": "001.jpg", "kind": "body", "width": 1200, "height": 1700},
                {"index": 2, "filename": "002.jpg", "kind": "body", "width": 1200, "height": 1700},
            ],
        }
        page_one = make_vertical_lines([["彼はゆっくりと"]])
        page_two = make_vertical_lines([["立ち上がった。"]], indent=0)
        result = build_document(manifest, {1: page_one, 2: page_two}, AppConfig())
        blocks = result.document.text_blocks()
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].text, "彼はゆっくりと立ち上がった。")
        self.assertEqual((blocks[0].start_page, blocks[0].end_page), (1, 2))

    def test_page_break_with_terminated_text_does_not_merge(self) -> None:
        manifest = {
            "input_dir": "C:/book",
            "pages": [
                {"index": 1, "filename": "001.jpg", "kind": "body", "width": 1200, "height": 1700},
                {"index": 2, "filename": "002.jpg", "kind": "body", "width": 1200, "height": 1700},
            ],
        }
        page_one = make_vertical_lines([["彼は言った。"]])
        page_two = make_vertical_lines([["新しい段落。"]], indent=0)
        result = build_document(manifest, {1: page_one, 2: page_two}, AppConfig())
        self.assertEqual([block.text for block in result.document.text_blocks()], ["彼は言った。", "新しい段落。"])

    def test_render_markdown_inserts_images(self) -> None:
        document = Document(
            items=[
                ImageBlock(page_index=1, source_path=Path("001.jpg"), kind="cover", filename="001.jpg"),
                TextBlock(text="2", heading_level=2, start_page=2, end_page=2, block_id=0, translated="2"),
                TextBlock(text="本文。", start_page=2, end_page=2, block_id=1, translated="正文。"),
                ImageBlock(page_index=3, source_path=Path("003.jpg"), kind="illustration", filename="003.jpg"),
            ]
        )
        links = {1: "book_assets/page_0001_cover.jpg", 3: "book_assets/page_0003_illustration.jpg"}
        source_md = render_markdown(document, translated=False, image_links=links)
        self.assertIn("![封面](book_assets/page_0001_cover.jpg)", source_md)
        self.assertIn("## 2\n\n本文。", source_md)
        self.assertLess(source_md.index("本文。"), source_md.index("插图（第 3 页）"))
        translated_md = render_markdown(document, translated=True, image_links=links)
        self.assertIn("正文。", translated_md)
        self.assertNotIn("本文。", translated_md)
        with self.assertRaises(ValueError):
            render_markdown(document, translated=True, image_links={1: links[1]})
        document.items[1].translated = None
        with self.assertRaises(ValueError):
            render_markdown(document, translated=True, image_links=links)


if __name__ == "__main__":
    unittest.main()
