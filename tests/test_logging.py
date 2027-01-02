from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.config import AppConfig
from novel_translator.glossary_generation import generate_glossary
from novel_translator.pipeline import (
    Reporter,
    append_fatal_error_log,
    run_pipeline,
)
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    page_lines_for_book,
)
from tests.test_glossary_generation import (
    FakeGlossaryClient,
    _entry,
    _glossary_response,
)
from tests.test_paragraph_merge import FakeMergeClient


class ReporterLevelTests(unittest.TestCase):
    def test_detail_debug_and_levels_are_routed_separately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            events: list[tuple[str, str]] = []
            reporter = Reporter(
                logs_dir / "run.log",
                lambda message, level: events.append((message, level)),
                None,
                keep=0,
            )
            reporter.log("普通信息")
            reporter.detail("逐页明细")
            reporter.warn("需要注意")
            reporter.log("内部调试", "DEBUG")
            reporter.log("显式明细", detail=True)
            normal = (logs_dir / "run.log").read_text(encoding="utf-8")
            detail = (logs_dir / "run_detail.log").read_text(encoding="utf-8")
            self.assertRegex(
                normal, r"(?m)^\[\d{2}:\d{2}:\d{2}\] INFO 普通信息$"
            )
            self.assertRegex(
                normal, r"(?m)^\[\d{2}:\d{2}:\d{2}\] WARN 需要注意$"
            )
            self.assertNotIn("逐页明细", normal)
            self.assertNotIn("内部调试", normal)
            self.assertNotIn("显式明细", normal)
            for expected in ("普通信息", "逐页明细", "需要注意", "内部调试", "显式明细"):
                self.assertIn(expected, detail)
            self.assertIn("] DEBUG 内部调试", detail)
            self.assertEqual(
                events,
                [("普通信息", "INFO"), ("需要注意", "WARN")],
            )

    def test_fatal_error_is_appended_with_full_detail_and_sanitized_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "out"
            input_dir = Path(tmp) / "book"
            input_dir.mkdir()
            logs_dir = output_dir / "work" / "logs"
            Reporter(logs_dir / "run.log", None, None, keep=0)
            append_fatal_error_log(
                output_dir,
                RuntimeError(f"cannot open {input_dir / '002.jpg'}"),
                input_dir=input_dir,
            )
            normal = (logs_dir / "run.log").read_text(encoding="utf-8")
            detail = (logs_dir / "run_detail.log").read_text(encoding="utf-8")
            self.assertIn("ERROR 运行失败", normal)
            self.assertIn("<本地路径>", normal)
            self.assertNotIn(str(input_dir), normal)
            self.assertTrue(
                any(
                    "ERROR 运行失败" in line and str(input_dir) in line
                    for line in detail.splitlines()
                )
            )


class PipelineLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.input_dir = root / "book"
        self.output_dir = root / "out"
        make_book_images(self.input_dir)

    def test_default_log_is_concise_and_detail_log_keeps_routine_lines(self) -> None:
        config = default_test_config()
        config.glossary_generation.enabled = True
        config.paragraph_merge.enabled = True
        events: list[tuple[str, str]] = []
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            config,
            client=FakeTranslationClient(),
            glossary_client=FakeGlossaryClient(
                [json.dumps({"work_hint": "", "candidates": []}, ensure_ascii=False)]
            ),
            paragraph_merge_client=FakeMergeClient(),
            log_callback=lambda message, level: events.append((message, level)),
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        logs_dir = self.output_dir / "work" / "logs"
        normal = (logs_dir / "run.log").read_text(encoding="utf-8")
        detail = (logs_dir / "run_detail.log").read_text(encoding="utf-8")
        self.assertIn("运行开始：", normal)
        self.assertIn("版本 ", normal)
        self.assertIn("阶段开始：OCR 与质量检查", normal)
        self.assertIn("自动术语表已写入 work/generated_glossary.json", normal)
        self.assertIn("报告：work/reports/run_summary.json", normal)
        self.assertIn("详细日志：work/logs/run_detail.log", normal)
        # Routine per-page and per-batch lines stay out of the default/GUI log.
        self.assertNotIn("OCR 第 0002 页", normal)
        self.assertNotIn("批开始：", normal)
        self.assertNotIn("批完成：", normal)
        self.assertNotIn("翻译完成 1/1", normal)
        self.assertIn("OCR 第 0002 页", detail)
        self.assertIn("批开始：", detail)
        self.assertIn("批完成：", detail)
        self.assertIn("第 1 个分块完成（累计 1/1）", detail)
        # No full user paths in the concise log.
        self.assertNotIn(str(self.input_dir), normal)
        self.assertNotIn(str(self.output_dir), normal)
        # GUI callbacks never receive routine detail or DEBUG lines.
        gui_messages = [message for message, _level in events]
        self.assertFalse(any("OCR 第 0002 页" in message for message in gui_messages))
        self.assertFalse(any("批开始：" in message for message in gui_messages))
        self.assertTrue(
            all(level in {"INFO", "WARN", "ERROR"} for _message, level in events)
        )
        summary = json.loads(
            (
                self.output_dir / "work" / "reports" / "run_summary.json"
            ).read_text(encoding="utf-8")
        )
        self.assertTrue(summary["logs"]["run_detail_log"].endswith("run_detail.log"))


class GlossaryLoggingTests(unittest.TestCase):
    def test_revision_names_only_appear_in_detail_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            reporter = Reporter(logs_dir / "run.log", None, None, keep=0)
            candidate = json.dumps(
                {
                    "work_hint": "",
                    "candidates": [
                        {
                            "source": "サンプルイベント",
                            "aliases": ["サンプル"],
                            "category": "Other",
                            "notes": "示例活动说明",
                            "search_query": "サンプルイベント",
                        }
                    ],
                },
                ensure_ascii=False,
            )
            client = FakeGlossaryClient(
                [
                    candidate,
                    _glossary_response(
                        [
                            _entry(
                                source="サンプルイベント",
                                target="示例旧译",
                                category="Other",
                                notes="示例活动说明",
                                confidence="medium",
                            )
                        ]
                    ),
                    json.dumps(
                        {
                            "revisions": [
                                {
                                    "source": "サンプルイベント",
                                    "target": "示例赛事",
                                    "notes": "通称沿用此译名",
                                    "reason": "语境是示例活动，不是旧译",
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            blocks = [
                type("B", (), {"text": "サンプルイベントは世界最高峰のお祭りだ。", "block_id": 0})()
            ]
            progress_messages: list[str] = []
            generate_glossary(
                blocks,
                book_hint="book",
                client=client,
                config=AppConfig().normalize(),
                on_log=reporter.log,
                on_progress=lambda _current, _total, message: progress_messages.append(
                    message
                ),
            )
            normal = (logs_dir / "run.log").read_text(encoding="utf-8")
            detail = (logs_dir / "run_detail.log").read_text(encoding="utf-8")
            self.assertIn("术语表终审：修改 1 条", normal)
            for stage_line in (
                "术语表阶段 1/4：开始提取候选",
                "术语表阶段 2/4：开始维基百科检索",
                "术语表阶段 3/4：开始生成终稿",
                "术语表阶段 4/4：开始终审（复核 1 个高风险条目）",
            ):
                self.assertIn(stage_line, normal)
            self.assertNotIn("示例旧译 → 示例赛事", normal)
            self.assertNotIn("サンプルイベント", normal)
            self.assertIn(
                "术语表终审修改明细：サンプルイベント：示例旧译 → 示例赛事",
                detail,
            )
            self.assertTrue(progress_messages)
            self.assertFalse(
                any("サンプルイベント" in message for message in progress_messages)
            )


if __name__ == "__main__":
    unittest.main()
