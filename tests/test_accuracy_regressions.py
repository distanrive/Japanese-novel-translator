from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.audit import audit_translation_consistency
from novel_translator.cache import TranslationCache
from novel_translator.config import AppConfig
from novel_translator.document import Document, ImageBlock, TextBlock
from novel_translator.glossary import GlossaryEntry, select_glossary
from novel_translator.images import inspect_images
from novel_translator.manifest import (
    create_manifest,
    reuse_compatibility_error,
    validate_cached_ocr,
)
from novel_translator.ocr_engine import OcrLine, compact_lines
from novel_translator.pipeline import run_pipeline
from novel_translator.translator import TranslationService
from novel_translator.reports import read_csv_rows
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    make_vertical_lines,
    page_lines_for_book,
    source_blocks_from_prompt,
)


class CachedCoordinateRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)

    def test_out_of_bounds_cached_coordinates_are_invalidated_and_not_reused(self) -> None:
        images = inspect_images(self.input_dir)
        config = AppConfig().normalize()
        raw_dir = self.root / "raw"
        raw_dir.mkdir()
        raw_path = raw_dir / "page_0002.json"
        bad_line = OcrLine(
            "倍率の残った本文。",
            0.95,
            [(200.0, 2400.0), (244.0, 2400.0), (244.0, 3000.0), (200.0, 3000.0)],
        )
        raw_path.write_text(
            json.dumps(compact_lines([bad_line]), ensure_ascii=False),
            encoding="utf-8",
        )
        manifest = create_manifest(self.input_dir, images, config)
        page = manifest["pages"][1]
        page.update(
            {
                "kind": "body",
                "ocr_status": "done",
                "ocr_retry_status": "not_needed",
            }
        )
        error = reuse_compatibility_error(
            manifest, images, config, raw_dir=raw_dir
        )
        self.assertIn("坐标", error)
        invalidated = validate_cached_ocr(manifest, raw_dir)
        self.assertEqual(invalidated, 1)
        self.assertEqual(page["ocr_status"], "pending")

        good_manifest = create_manifest(self.input_dir, images, config)
        good_manifest["pages"][1].update(
            {
                "kind": "body",
                "ocr_status": "done",
                "ocr_retry_status": "not_needed",
            }
        )
        raw_path.write_text(
            json.dumps(
                compact_lines(
                    [
                        OcrLine(
                            "通常の本文。",
                            0.95,
                            [(100.0, 200.0), (144.0, 200.0), (144.0, 800.0), (100.0, 800.0)],
                        )
                    ]
                ),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.assertEqual(validate_cached_ocr(good_manifest, raw_dir), 0)


class ConsistencyAuditTests(unittest.TestCase):
    def test_flags_residue_but_respects_natural_short_names(self) -> None:
        glossary = [
            GlossaryEntry("例語", "示例词", category="Person"),
            GlossaryEntry("例花", "示例例花", category="Person"),
        ]
        issues = audit_translation_consistency(
            [
                "例語が来た。",
                "例名？ぬのひって珍しい名字ね。",
                "テストだよ。",
                "例花は笑った。",
            ],
            [
                "例語来了。",
                "例名？ぬのひ，这姓真少见。",
                "这是service哦。",
                "例花笑了。",
            ],
            glossary,
            block_ids=[10, 11, 12, 13],
        )
        self.assertEqual(sorted(issues), [10, 11, 12])
        codes = {
            block_id: {issue.code for issue in items}
            for block_id, items in issues.items()
        }
        self.assertEqual(codes[10], {"glossary_source_residue"})
        self.assertEqual(codes[11], {"kana_residue"})
        self.assertEqual(codes[12], {"english_residue"})

    def test_flags_missing_other_alias_target_but_protects_names_and_titles(self) -> None:
        glossary = [
            GlossaryEntry(
                "サンプルイベント",
                "示例赛事",
                aliases=("サンプル",),
                category="Other",
                notes="示例活动说明",
                confidence="medium",
            ),
            GlossaryEntry(
                "サブキャラ",
                "配角",
                category="Person",
            ),
            GlossaryEntry(
                "サンプル団体",
                "示例团体",
                aliases=("団体名",),
                category="Organization",
                confidence="medium",
            ),
            GlossaryEntry(
                "作品名",
                "作品名",
                aliases=("作名",),
                category="Other",
                notes="作品主标题",
                confidence="medium",
            ),
        ]
        issues = audit_translation_consistency(
            ["通称サンプル", "サブキャラと団体名と作名", "サンプル協会"],
            ["通称“示例”", "配角和向日葵与书名", "示例赛事协会"],
            glossary,
            block_ids=[20, 21, 22],
        )
        self.assertEqual(sorted(issues), [20])
        self.assertEqual(
            {issue.code for issue in issues[20]},
            {"glossary_alias_target_missing"},
        )

    def test_short_alias_inside_longer_glossary_name_is_not_flagged(self) -> None:
        glossary = [
            GlossaryEntry(
                "サンプルイベント",
                "示例赛事",
                aliases=("サンプル",),
                category="Other",
                notes="示例活动说明",
                confidence="high",
            ),
            GlossaryEntry(
                "サンプルイベント協会",
                "示例协会",
                aliases=("サンプル協会",),
                category="Organization",
                notes="主办协会",
                confidence="high",
            ),
        ]
        covered = audit_translation_consistency(
            ["サンプル協会が発表した。"],
            ["示例协会发布了消息。"],
            glossary,
            block_ids=[30],
        )
        self.assertEqual(covered, {})
        standalone = audit_translation_consistency(
            ["サンプルとサンプル協会。"],
            ["示例协会宣布了消息。"],
            glossary,
            block_ids=[31],
        )
        self.assertIn(31, standalone)
        self.assertEqual(
            {issue.code for issue in standalone[31]},
            {"glossary_alias_target_missing"},
        )

    def test_glossary_provenance_is_visible_to_translation_prompt(self) -> None:
        text = select_glossary(
            [
                GlossaryEntry(
                    "例語",
                    "示例词",
                    category="Person",
                    confidence="high",
                    basis="search_snippet",
                )
            ],
            "例語が来た。",
        )
        self.assertIn("例語 → 示例词", text)
        self.assertIn("置信度：高", text)
        self.assertIn("依据：仅维基搜索摘要", text)


class ContextMarkerTests(unittest.TestCase):
    def test_context_exposes_heading_and_illustration_breaks(self) -> None:
        class RecordingClient(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.user_prompts: list[str] = []

            def complete(self, system_prompt, user_prompt, history=None):
                self.user_prompts.append(user_prompt)
                return super().complete(system_prompt, user_prompt, history)

        document = Document(
            items=[
                TextBlock(text="前の場面。", block_id=0),
                TextBlock(text="一章", heading_level=2, block_id=1),
                TextBlock(text="次の場面。", block_id=2),
                ImageBlock(
                    page_index=3,
                    source_path=Path("003.jpg"),
                    kind="illustration",
                    filename="003.jpg",
                ),
                TextBlock(text="挿絵の後。", block_id=3),
            ]
        )
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 3
        # This test checks markers on the first request; a serial pool makes
        # which chunk is first deterministic.
        config.translation.concurrency = 1
        client = RecordingClient()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                TranslationService(client, config, cache).translate(document)
        prompt = client.user_prompts[0]
        self.assertIn("【上下文标题】\n一章", prompt)
        self.assertIn("【上下文场景分隔：上一块是章节标题】\n次の場面。", prompt)
        self.assertIn("【上下文场景分隔：插图】\n挿絵の後。", prompt)


class TargetedRepairClient(FakeTranslationClient):
    def __init__(self, *, fix: bool = True) -> None:
        super().__init__()
        self.fix = fix
        self.initial_sources: list[list[str]] = []
        self.repair_sources: list[list[str]] = []
        self.repair_prompts: list[str] = []

    def complete(self, system_prompt, user_prompt, history=None):
        self.calls += 1
        self.history_calls.append(list(history or []))
        blocks = source_blocks_from_prompt(user_prompt)
        if "【程序一致性修正】" in user_prompt:
            self.repair_sources.append(blocks)
            self.repair_prompts.append(user_prompt)
            values = []
            for block in blocks:
                if self.fix:
                    values.append(
                        "示例词来了。" if "例語" in block else "修正后的译文。"
                    )
                else:
                    values.append("例語来了。")
        else:
            self.initial_sources.append(blocks)
            values = []
            for block in blocks:
                if "例語" in block:
                    values.append("例語来了。")
                elif "勇者" in block:
                    values.append("勇者笑了。")
                else:
                    values.append("少女离开了。")
        self.usage["prompt_tokens"] += 50
        self.usage["completion_tokens"] += 50
        self.usage["total_tokens"] += 100
        return "\n".join(
            f"[BLK:{index}]\n{text}" for index, text in enumerate(values)
        )


class TargetedRepairTests(unittest.TestCase):
    SOURCES = ["例語が来た。", "勇者は笑った。", "少女は去った。"]

    def _document(self) -> Document:
        return Document(
            items=[
                TextBlock(text=text, block_id=index)
                for index, text in enumerate(self.SOURCES)
            ]
        )

    def _config(self) -> AppConfig:
        config = AppConfig()
        config.translation.max_blocks = 10
        config.translation.context_paragraphs = 0
        return config

    def test_only_flagged_block_is_resent_then_repaired_cache_is_reused(self) -> None:
        glossary = [GlossaryEntry("例語", "示例词")]
        client = TargetedRepairClient(fix=True)
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(cache_path) as cache:
                document = self._document()
                summary = TranslationService(
                    client, self._config(), cache, glossary
                ).translate(document)
                self.assertEqual(client.calls, 2)
                self.assertEqual(client.initial_sources, [self.SOURCES])
                self.assertEqual(client.repair_sources, [["例語が来た。"]])
                self.assertEqual(len(client.repair_prompts), 1)
                self.assertIn("【程序一致性修正】", client.repair_prompts[0])
                self.assertIn("示例词", client.repair_prompts[0])
                self.assertEqual(
                    [block.translated for block in document.text_blocks()],
                    ["示例词来了。", "勇者笑了。", "少女离开了。"],
                )
                self.assertEqual(summary.consistency_repaired, 1)
                self.assertEqual(summary.consistency_unresolved, [])
                self.assertEqual(summary.rows[0].consistency_repaired, 1)
            second = FakeTranslationClient()
            with TranslationCache(cache_path) as cache:
                document_two = self._document()
                summary_two = TranslationService(
                    second, self._config(), cache, glossary
                ).translate(document_two)
            self.assertEqual(second.calls, 0)
            self.assertEqual(summary_two.cache_hits, 1)
            self.assertEqual(document_two.text_blocks()[0].translated, "示例词来了。")

    def test_unresolved_repair_is_reported_and_not_retried_from_reviewed_cache(self) -> None:
        glossary = [GlossaryEntry("例語", "示例词")]
        client = TargetedRepairClient(fix=False)
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(cache_path) as cache:
                summary = TranslationService(
                    client, self._config(), cache, glossary
                ).translate(self._document())
                self.assertEqual(client.calls, 2)
                self.assertEqual(summary.consistency_repaired, 0)
                self.assertEqual(len(summary.consistency_unresolved), 1)
                self.assertIn("例語", summary.consistency_unresolved[0])
            second = FakeTranslationClient()
            with TranslationCache(cache_path) as cache:
                summary_two = TranslationService(
                    second, self._config(), cache, glossary
                ).translate(self._document())
            self.assertEqual(second.calls, 0)
            self.assertEqual(summary_two.cache_hits, 1)
            self.assertEqual(len(summary_two.consistency_unresolved), 1)

    def test_repair_accepts_only_blocks_that_improve_without_new_issue_codes(self) -> None:
        class MixedRepairClient(FakeTranslationClient):
            def complete(self, system_prompt, user_prompt, history=None):
                self.calls += 1
                self.history_calls.append(list(history or []))
                source_blocks_from_prompt(user_prompt)
                if "【程序一致性修正】" in user_prompt:
                    values = ["示例词だよ。", "鲍勃来了。"]
                else:
                    values = ["例語是service来了", "ボブ来了。"]
                self.usage["prompt_tokens"] += 50
                self.usage["completion_tokens"] += 50
                self.usage["total_tokens"] += 100
                return "\n".join(
                    f"[BLK:{index}]\n{text}" for index, text in enumerate(values)
                )

        client = MixedRepairClient()
        document = Document(
            items=[
                TextBlock(text="例語が来た。サービスだ。", block_id=0),
                TextBlock(text="ボブが来た。", block_id=1),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                summary = TranslationService(
                    client,
                    self._config(),
                    cache,
                    [GlossaryEntry("例語", "示例词"), GlossaryEntry("ボブ", "鲍勃")],
                ).translate(document)
        self.assertEqual(client.calls, 2)
        self.assertEqual(
            [block.translated for block in document.text_blocks()],
            ["例語是service来了", "鲍勃来了。"],
        )
        self.assertEqual(summary.consistency_repaired, 1)
        self.assertEqual(len(summary.consistency_unresolved), 2)
        self.assertTrue(any("例語" in item for item in summary.consistency_unresolved))
        self.assertTrue(any("service" in item for item in summary.consistency_unresolved))

    def test_pipeline_reports_unresolved_consistency_without_reprinting_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_dir = root / "book"
            output_dir = root / "out"
            make_book_images(input_dir)
            glossary_path = root / "manual.json"
            glossary_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "entries": [
                            {
                                "source": "例語",
                                "target": "示例词",
                                "aliases": [],
                                "category": "Person",
                                "notes": "",
                                "locked": False,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            config = default_test_config()
            config.translation.glossary_path = str(glossary_path)
            pages = page_lines_for_book()
            pages["002.jpg"] = make_vertical_lines([["例語が来た。"]])
            client = TargetedRepairClient(fix=False)
            result = run_pipeline(
                input_dir,
                output_dir,
                config,
                client=client,
                ocr_engine_factory=lambda _cfg: FakeOcrEngine(pages),
            )
            self.assertEqual(client.calls, 2)
            self.assertTrue(
                any(
                    warning.startswith("译文一致性待复核：")
                    for warning in result.warnings
                )
            )
            summary = json.loads(
                (output_dir / "work" / "reports" / "run_summary.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(summary["translation"]["consistency_repaired"], 0)
            self.assertEqual(summary["translation"]["consistency_unresolved"], 1)
            report = (
                output_dir / "work" / "reports" / "translation_audit.md"
            ).read_text(encoding="utf-8")
            self.assertIn("一致性待复核项", report)
            rows = read_csv_rows(
                output_dir / "work" / "reports" / "translation_audit.csv"
            )
            self.assertTrue(any(row["consistency_unresolved"] for row in rows))
            log = (output_dir / "work" / "logs" / "run.log").read_text(
                encoding="utf-8"
            )
            detail = (output_dir / "work" / "logs" / "run_detail.log").read_text(
                encoding="utf-8"
            )
            # Term-bearing per-item details stay off the default/GUI log; it
            # receives one aggregate warning per affected chunk instead.
            self.assertEqual(log.count("译文一致性待复核："), 1)
            self.assertIn("剩余 1 项", log)
            self.assertNotIn("例語", log)
            self.assertNotIn("示例词", log)
            self.assertEqual(
                detail.count("译文一致性待复核：段落 1："), 1
            )


if __name__ == "__main__":
    unittest.main()
