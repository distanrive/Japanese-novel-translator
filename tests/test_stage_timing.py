from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from novel_translator.pipeline import format_elapsed_duration, run_pipeline
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    log_collector,
    make_book_images,
    page_lines_for_book,
)
from tests.test_glossary_generation import FakeGlossaryClient
from tests.test_paragraph_merge import FakeMergeClient


class ElapsedDurationTests(unittest.TestCase):
    def test_formats_seconds_minutes_and_hours(self) -> None:
        self.assertEqual(format_elapsed_duration(0.4), "0.4 秒")
        self.assertEqual(format_elapsed_duration(59.9), "59.9 秒")
        self.assertEqual(format_elapsed_duration(60), "1 分 0 秒")
        self.assertEqual(format_elapsed_duration(61.2), "1 分 1 秒")
        self.assertEqual(format_elapsed_duration(3661), "1 小时 1 分 1 秒")


class StageTimingLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.input_dir = root / "book"
        self.output_dir = root / "out"
        make_book_images(self.input_dir)
        self.config = default_test_config()
        self.config.glossary_generation.enabled = True
        self.config.paragraph_merge.enabled = True
        self.engine = FakeOcrEngine(page_lines_for_book())

    def test_major_stages_emit_start_end_clock_time_and_duration_to_log_stream(self) -> None:
        logs: list[str] = []
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            glossary_client=FakeGlossaryClient(
                [json.dumps({"work_hint": "", "candidates": []}, ensure_ascii=False)]
            ),
            paragraph_merge_client=FakeMergeClient(),
            log_callback=log_collector(logs),
            ocr_engine_factory=lambda _cfg: self.engine,
        )
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        stages = [
            "OCR 与质量检查",
            "文本清理与段落重建",
            "自动术语表生成",
            "翻译",
            "段落合并",
            "导出 Markdown 与插图",
        ]
        start_re = re.compile(r"^阶段开始：.+$")
        end_re = re.compile(r"^阶段结束：.+，用时 .+$")
        positions: list[int] = []
        for stage in stages:
            start_line = next(
                line for line in logs if line == f"阶段开始：{stage}"
            )
            end_line = next(
                line for line in logs if line.startswith(f"阶段结束：{stage}，")
            )
            self.assertRegex(start_line, start_re)
            self.assertRegex(end_line, end_re)
            start_index = logs.index(start_line)
            end_index = logs.index(end_line)
            self.assertLess(start_index, end_index)
            positions.extend([start_index, end_index])
        # Stage pairs are chronological and never interleaved.
        self.assertEqual(positions, sorted(positions))
        total_lines = [line for line in logs if line.startswith("全流程结束：")]
        self.assertEqual(len(total_lines), 1)
        self.assertRegex(
            total_lines[0],
            r"^全流程结束：开始 \d{2}:\d{2}:\d{2}，结束 \d{2}:\d{2}:\d{2}，用时 .+（\d+\.\d 秒）$",
        )
        self.assertGreater(logs.index(total_lines[0]), max(positions))
        # The GUI/CLI callback gets the same stage lines that are written to
        # run.log; only the file adds its leading [HH:MM:SS] LEVEL stamp.
        log_text = (self.output_dir / "work" / "logs" / "run.log").read_text(
            encoding="utf-8"
        )
        detail_text = (
            self.output_dir / "work" / "logs" / "run_detail.log"
        ).read_text(encoding="utf-8")
        for line in logs:
            if line.startswith("阶段开始：") or line.startswith("阶段结束："):
                self.assertIn(line, log_text)
                self.assertIn(line, detail_text)


if __name__ == "__main__":
    unittest.main()
