from __future__ import annotations

import unittest

from novel_translator.config import AppConfig
from novel_translator.ocr_engine import VERTICAL, OcrLine
from novel_translator.quality import (
    classify_after_ocr,
    evaluate_lines,
    mean_confidence,
    page_retry_reasons,
    status_for_retry,
    text_plausibility,
)
from tests.support import make_vertical_lines


def vertical_line(text: str, score: float, x: float) -> OcrLine:
    return OcrLine(
        text,
        score,
        [(x, 100), (x + 42, 100), (x + 42, 300), (x, 300)],
    )


class QualityTests(unittest.TestCase):
    def test_classification_uses_visual_evidence_for_art_pages(self) -> None:
        art_page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.46, "color_ratio": 0.98}
        line = OcrLine("x", 0.03, [])
        self.assertEqual(classify_after_ocr(art_page, [], 0.0)[0], "illustration")
        self.assertEqual(classify_after_ocr(art_page, [line], 0.4)[0], "illustration")
        text_page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.06, "color_ratio": 0.0}
        body_lines = [OcrLine("あ" * 40, 0.9, []) for _ in range(3)]
        self.assertEqual(classify_after_ocr(text_page, body_lines, 0.12)[0], "body")
        blank_page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.0, "color_ratio": 0.0}
        self.assertEqual(classify_after_ocr(blank_page, [], 0.0)[0], "blank")

    def test_short_title_page_is_body_text(self) -> None:
        page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.02, "color_ratio": 0.0}
        lines = [OcrLine("第一章", 0.95, [])]
        self.assertEqual(classify_after_ocr(page, lines, 0.001)[0], "body")

    def test_evaluate_lines_report_metrics(self) -> None:
        config = AppConfig()
        page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.06, "color_ratio": 0.0}
        lines = make_vertical_lines([["彼女は窓の外を見つめていた。", "雨はまだ降り続いている。"]])
        result = evaluate_lines(lines, page, config.ocr)
        self.assertEqual(result.writing_mode, VERTICAL)
        self.assertEqual(result.kind, "body")
        self.assertEqual(result.char_count, 26)
        self.assertEqual(result.box_count, 2)
        self.assertAlmostEqual(result.mean_confidence, 0.95)
        self.assertGreater(result.text_density or 0, 0)
        self.assertGreater(result.text_plausibility, 0.5)

        locked = evaluate_lines(
            lines,
            {**page, "kind": "illustration", "kind_reason": "filename"},
            config.ocr,
            lock_kind=True,
        )
        self.assertEqual(locked.kind, "illustration")
        self.assertEqual(locked.reason, "filename")

    def test_retry_reasons_confidence_and_short_page(self) -> None:
        config = AppConfig()
        config.ocr.min_reference_chars = 260
        pages = [
            {"kind": "body", "ocr_status": "done", "mean_confidence": 0.95, "char_count": 300},
            {"kind": "body", "ocr_status": "done", "mean_confidence": 0.70, "char_count": 100},
            {"kind": "body", "ocr_status": "done", "mean_confidence": 0.95, "char_count": 300},
            {"kind": "illustration", "ocr_status": "done", "mean_confidence": 0.10, "char_count": 1},
            {"kind": "body", "ocr_status": "pending", "mean_confidence": 0.10, "char_count": 1},
        ]
        reasons, reference = page_retry_reasons(pages, 1, config.ocr)
        self.assertEqual(reference, 300)
        self.assertTrue(any(reason.startswith("confidence<") for reason in reasons))
        self.assertTrue(any(reason.startswith("char_count<") for reason in reasons))
        self.assertEqual(page_retry_reasons(pages, 0, config.ocr), ([], 200))
        self.assertEqual(page_retry_reasons(pages, 3, config.ocr)[0], [])
        self.assertEqual(page_retry_reasons(pages, 4, config.ocr)[0], [])

    def test_status_policy(self) -> None:
        self.assertEqual(
            status_for_retry(had_low_confidence=True, remaining_reasons=[], accepted=False),
            "blocking_review",
        )
        self.assertEqual(
            status_for_retry(had_low_confidence=True, remaining_reasons=["confidence<0.82"], accepted=True),
            "accepted",
        )
        self.assertEqual(
            status_for_retry(
                had_low_confidence=False,
                remaining_reasons=["char_count<0.65*nearby_median(300)"],
                accepted=False,
            ),
            "length_review",
        )
        self.assertEqual(
            status_for_retry(had_low_confidence=False, remaining_reasons=[], accepted=False),
            "recovered",
        )

    def test_evaluate_lines_reports_line_level_hints_without_dropping_text(self) -> None:
        config = AppConfig()
        page = {"kind": "unknown", "width": 1200, "height": 1700, "ink_ratio": 0.06, "color_ratio": 0.0}
        lines = [
            vertical_line("拍手が起こった。", 0.95, 1000),
            vertical_line("＊ ＊", 0.0, 950),
            vertical_line("「……」", 0.94, 900),
            vertical_line("……", 0.93, 850),
        ]
        result = evaluate_lines(lines, page, config.ocr)
        self.assertAlmostEqual(result.mean_confidence or 0.0, 0.705)
        self.assertEqual(result.line_min_confidence, 0.0)
        self.assertEqual(result.low_confidence_line_count, 1)
        self.assertEqual(result.decoration_line_count, 2)
        flagged = {item["text"]: set(item["flags"]) for item in result.suspicious_lines}
        self.assertEqual(flagged["＊ ＊"], {"low_confidence", "decoration"})
        self.assertEqual(flagged["……"], {"decoration"})
        self.assertNotIn("「……」", flagged)
        self.assertIn("＊ ＊", result.text)
        self.assertIn("「……」", result.text)

    def test_short_page_policy_separates_normal_from_suspicious(self) -> None:
        config = AppConfig()
        config.ocr.min_reference_chars = 260
        normal_short = {
            "kind": "body",
            "ocr_status": "done",
            "mean_confidence": 0.94,
            "char_count": 100,
            "text_plausibility": 0.96,
            "low_confidence_line_count": 0,
        }
        suspicious_short = {**normal_short, "text_plausibility": 0.5}
        pages = [
            {"kind": "body", "ocr_status": "done", "mean_confidence": 0.95, "char_count": 300},
            normal_short,
            suspicious_short,
            {"kind": "body", "ocr_status": "done", "mean_confidence": 0.95, "char_count": 300},
        ]
        normal_reasons, reference = page_retry_reasons(pages, 1, config.ocr)
        self.assertEqual(reference, 300)
        self.assertEqual(len(normal_reasons), 1)
        self.assertTrue(normal_reasons[0].startswith("short_page"))
        self.assertEqual(
            status_for_retry(
                had_low_confidence=False,
                remaining_reasons=normal_reasons,
                accepted=False,
            ),
            "short_page",
        )

        suspicious_reasons, _ = page_retry_reasons(pages, 2, config.ocr)
        self.assertTrue(
            any(reason.startswith("char_count<") for reason in suspicious_reasons)
        )
        self.assertEqual(
            status_for_retry(
                had_low_confidence=False,
                remaining_reasons=suspicious_reasons,
                accepted=False,
            ),
            "length_review",
        )

    def test_line_level_hint_is_not_an_automatic_blocker(self) -> None:
        config = AppConfig()
        pages = [
            {
                "kind": "body",
                "ocr_status": "done",
                "mean_confidence": 0.92,
                "char_count": 300,
                "text_plausibility": 0.95,
                "low_confidence_line_count": 1,
            }
        ]
        self.assertEqual(page_retry_reasons(pages, 0, config.ocr), ([], None))

    def test_mean_confidence_and_plausibility(self) -> None:
        lines = [
            OcrLine("あ", 0.9, []),
            OcrLine("い", 0.7, []),
            OcrLine("う", None, []),
        ]
        self.assertEqual(mean_confidence(lines), 0.8)
        self.assertEqual(text_plausibility("彼女は窓の外を見つめていた。"), 1.0)
        broken = text_plausibility("�" * 40 + "??")
        self.assertLess(broken, 0.7)

if __name__ == "__main__":
    unittest.main()
