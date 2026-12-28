from __future__ import annotations

import unittest

from novel_translator.ocr_engine import (
    HORIZONTAL,
    VERTICAL,
    OcrLine,
    compact_lines,
    detect_writing_mode,
    extract_lines,
    lines_to_text,
    order_lines,
    split_ruby_candidates,
)
from novel_translator.text_processing import (
    filter_obvious_noise,
    merge_punctuation_fragments,
)


def box(text: str, x: float, y: float, width: float = 44.0, height: float = 200.0, score: float = 0.95) -> OcrLine:
    return OcrLine(
        text=text,
        score=score,
        points=[(x, y), (x + width, y), (x + width, y + height), (x, y + height)],
    )


class OcrGeometryTests(unittest.TestCase):
    def test_vertical_order_keeps_adjacent_columns_separate(self) -> None:
        right = box("右", 1000, 100)
        middle = box("中", 950, 100)
        left = box("左", 900, 100)
        ordered = order_lines([left, right, middle], VERTICAL)
        self.assertEqual([line.text for line in ordered], ["右", "中", "左"])

    def test_vertical_order_groups_boxes_in_same_column(self) -> None:
        top = box("上", 1000, 100, height=150)
        bottom = box("下", 1003, 300, height=150)
        other = box("別", 940, 100)
        ordered = order_lines([other, bottom, top], VERTICAL)
        self.assertEqual([line.text for line in ordered], ["上", "下", "別"])

    def test_horizontal_order(self) -> None:
        first = box("第一行", 100, 100, width=300, height=40)
        second = box("第二行", 100, 160, width=300, height=40)
        right = box("右", 500, 100, width=200, height=40)
        ordered = order_lines([second, right, first], HORIZONTAL)
        self.assertEqual([line.text for line in ordered], ["第一行", "右", "第二行"])

    def test_source_index_is_trusted_over_geometric_order(self) -> None:
        right = box("右", 1000, 100)
        right.source_index = 2
        middle = box("中", 950, 100)
        middle.source_index = 1
        left = box("左", 900, 100)
        left.source_index = 0
        ordered = order_lines([left, right, middle], VERTICAL)
        self.assertEqual([line.text for line in ordered], ["左", "中", "右"])

    def test_geometric_fallback_separates_overlapping_columns(self) -> None:
        top = box("あ", 100, 100, width=40, height=100)
        bottom = box("い", 100, 220, width=40, height=100)
        right_column = box("う", 135, 100, width=40, height=220)
        ordered = order_lines([top, bottom, right_column], VERTICAL)
        self.assertEqual([line.text for line in ordered], ["う", "あ", "い"])

    def test_region_direction_is_detected_from_local_boxes(self) -> None:
        first = box("第一行", 100, 100, width=300, height=40)
        second = box("第二行", 100, 160, width=300, height=40)
        # The page hint says vertical, but these boxes are clearly horizontal
        # and must be read top-to-bottom as their own region.
        ordered = order_lines([second, first], VERTICAL)
        self.assertEqual([line.text for line in ordered], ["第一行", "第二行"])

    def test_writing_mode_detection(self) -> None:
        self.assertEqual(detect_writing_mode([box("縦", 100, 100, width=44, height=300)]), VERTICAL)
        self.assertEqual(
            detect_writing_mode([box("横", 100, 100, width=300, height=40)]), HORIZONTAL
        )
        self.assertEqual(detect_writing_mode([]), VERTICAL)

    def test_ruby_candidates_are_split_out(self) -> None:
        main_one = box("サンプル太郎", 1000, 100, width=44, height=260, score=0.99)
        main_two = box("彼は言った。", 930, 100, width=44, height=260, score=0.99)
        ruby = box("かみじょう", 1050, 100, width=20, height=220, score=0.78)
        wide_kana = box("これは本文", 860, 100, width=44, height=260, score=0.99)
        narrow_words = box("吾輩", 790, 100, width=18, height=220, score=0.9)
        body_lines, ruby_rows = split_ruby_candidates([main_one, main_two, ruby, wide_kana, narrow_words])
        body_ids = {id(line) for line in body_lines}
        self.assertNotIn(id(ruby), body_ids)
        self.assertIn(id(wide_kana), body_ids)
        self.assertIn(id(narrow_words), body_ids)
        self.assertEqual(len(ruby_rows), 1)
        self.assertEqual(ruby_rows[0]["text"], "かみじょう")
        self.assertEqual(ruby_rows[0]["near_text"], "サンプル太郎")

    def test_ruby_requires_local_smaller_box_on_annotation_side(self) -> None:
        base = box("サンプル太郎", 1000, 100, width=44, height=260)
        same_size_dialogue = box("そうだね", 1050, 100, width=44, height=220)
        left_side = box("かみじょう", 950, 100, width=20, height=220)
        quoted = box("「そうか」", 1050, 100, width=20, height=220)
        isolated = box("るび", 600, 100, width=20, height=220)
        body_lines, ruby_rows = split_ruby_candidates(
            [base, same_size_dialogue, left_side, quoted, isolated]
        )
        self.assertEqual(len(body_lines), 5)
        self.assertEqual(ruby_rows, [])

    def test_horizontal_ruby_above_base_is_split_out(self) -> None:
        base = box("太郎", 100, 200, width=300, height=40)
        ruby = box("かみじょう", 150, 165, width=120, height=20)
        body_lines, ruby_rows = split_ruby_candidates(
            [base, ruby], mode=HORIZONTAL
        )
        self.assertEqual([line.text for line in body_lines], ["太郎"])
        self.assertEqual(len(ruby_rows), 1)
        self.assertEqual(ruby_rows[0]["near_text"], "太郎")

    def test_compact_roundtrip_keeps_source_index(self) -> None:
        original = [box("一行目", 100, 200, width=50, height=180, score=0.91)]
        original[0].source_index = 7
        restored = extract_lines(compact_lines(original))
        self.assertEqual(restored[0].text, "一行目")
        self.assertAlmostEqual(restored[0].score, 0.91)
        self.assertEqual(restored[0].points, original[0].points)
        self.assertEqual(restored[0].source_index, 7)

    def test_extract_lines_rejects_legacy_paddle_payload(self) -> None:
        rec_like = {
            "res": {
                "rec_texts": ["あ", "い"],
                "rec_scores": [0.9, 0.8],
                "rec_polys": [
                    [[0, 0], [10, 0], [10, 30], [0, 30]],
                    [[20, 0], [30, 0], [30, 30], [20, 30]],
                ],
            }
        }
        self.assertEqual(extract_lines([rec_like]), [])
        self.assertEqual(extract_lines(rec_like), [])
        parsed = extract_lines(
            {
                "lines": [
                    {"text": "あ", "score": "nan", "points": [[0, 0], [10, 0], [10, 30]]},
                    {"text": "い", "score": 0.8, "points": [[20, 0], [30, 0], [30, 30], [20, 30]]},
                ]
            }
        )
        self.assertEqual([line.text for line in parsed], ["あ", "い"])
        self.assertIsNone(parsed[0].score)
        self.assertEqual(parsed[1].points, [(20.0, 0.0), (30.0, 0.0), (30.0, 30.0), (20.0, 30.0)])

    def test_lines_to_text(self) -> None:
        lines = [box("一", 0, 0), box("二", 10, 0), OcrLine("  ", None, [])]
        self.assertEqual(lines_to_text(lines), "一\n二\n")

    def test_noise_filter_keeps_japanese(self) -> None:
        lines = [
            box("O", 100, 100, width=11, height=11, score=0.27),
            box("え", 100, 100, width=11, height=11, score=0.27),
            box("ok", 100, 100, width=20, height=10, score=0.9),
        ]
        kept, dropped = filter_obvious_noise(lines)
        self.assertEqual([line.text for line in kept], ["え", "ok"])
        self.assertEqual(dropped[0]["text"], "O")

    def test_punctuation_fragments_are_merged(self) -> None:
        lines = [box("こんにちは", 100, 100), box("。", 100, 300, width=20, height=20)]
        merged = merge_punctuation_fragments(lines)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].text, "こんにちは。")

        lines = [box("。", 100, 100, width=20, height=20), box("こんにちは", 100, 300)]
        merged = merge_punctuation_fragments(lines)
        self.assertEqual(merged[0].text, "。こんにちは")


if __name__ == "__main__":
    unittest.main()
