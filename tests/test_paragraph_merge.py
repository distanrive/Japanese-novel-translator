from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from novel_translator.api_client import ApiClient
from novel_translator.api_providers import PROVIDERS
from novel_translator.config import AppConfig
from novel_translator.document import Document, ImageBlock, TextBlock, render_markdown
from novel_translator.errors import ApiError, PipelineCancelled, ResponseTruncated
from novel_translator.paragraph_merge import (
    ParagraphMergeError,
    batches_for_runs,
    load_saved_layout,
    merge_api_settings,
    merge_paragraphs,
    parse_paragraph_groups,
    stitch_batch_groups,
    validate_paragraph_groups,
)
from novel_translator.pipeline import run_pipeline
from novel_translator.translation_units import load_translation_units
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    log_collector,
    make_book_images,
    page_lines_for_book,
)


class FakeMergeClient:
    model_name = "merge-fake"
    provider = "openai"
    protocol = "openai_chat"
    reasoning_mode = "high"
    reasoning_budget_tokens = 0

    def __init__(self, plan=None, *, error: Exception | None = None) -> None:
        self.plan = plan
        self.error = error
        self._lock = threading.Lock()
        self.calls = 0
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.requests: list[str] = []

    def complete(self, system_prompt, user_prompt, history=None):
        with self._lock:
            self.calls += 1
            call_number = self.calls
            self.requests.append(user_prompt)
            self.usage["prompt_tokens"] += 10
            self.usage["completion_tokens"] += 3
            self.usage["total_tokens"] += 13
        if self.error is not None:
            raise self.error
        ids = [int(value) for value in re.findall(r"\[BLK:(\d+)\]", user_prompt)]
        if self.plan is not None:
            groups = self.plan(ids, call_number)
        else:
            groups = [[value] for value in ids]
        return json.dumps({"groups": groups}, ensure_ascii=False)


def make_doc(translations: list[str], *, with_image: bool = False) -> Document:
    items: list = []
    for index, translated in enumerate(translations):
        items.append(
            TextBlock(
                text=f"原文{index}",
                translated=translated,
                block_id=index,
                start_page=index + 1,
                end_page=index + 1,
            )
        )
        if with_image and index == 0:
            items.append(
                ImageBlock(
                    page_index=99,
                    source_path=Path("unused.jpg"),
                    kind="illustration",
                )
            )
    return Document(items=items)


class ParagraphGroupParsingTests(unittest.TestCase):
    def test_parse_valid_json_and_code_fence(self) -> None:
        groups, errors = parse_paragraph_groups('{"groups":[[0,1],[2],[3,4]]}', [0, 1, 2, 3, 4])
        self.assertEqual(groups, [[0, 1], [2], [3, 4]])
        self.assertEqual(errors, [])
        wrapped = '```json\n{"groups": [[10, 11], [12]]}\n```'
        groups, errors = parse_paragraph_groups(wrapped, [10, 11, 12])
        self.assertEqual(groups, [[10, 11], [12]])
        self.assertEqual(errors, [])

    def test_rejects_incomplete_duplicate_extra_reordered_and_rewrites(self) -> None:
        cases = [
            '{"groups":[[0,1],[2]]}',
            '{"groups":[[0,1],[1,2]]}',
            '{"groups":[[0,1],[2,3],[1]]}',
            '{"groups":[[1,0],[2,3]]}',
            '{"groups":[[0,1],[2],[4]]}',
            '{"groups":[[0,1],[2,3]], "translation":"改写"}',
            '{"groups":[[0,1],[2,3,5]]}',
            "不是 JSON",
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                groups, errors = parse_paragraph_groups(raw, [0, 1, 2, 3])
                self.assertIsNone(groups)
                self.assertTrue(errors)
        groups, errors = parse_paragraph_groups('{"groups":[[true,1]]}', [0, 1])
        self.assertIsNone(groups)
        self.assertTrue(errors)

    def test_validate_rejects_crossing_images_headings_and_missing_ids(self) -> None:
        image_doc = make_doc(["甲。", "乙。"], with_image=True)
        with self.assertRaises(ParagraphMergeError):
            validate_paragraph_groups(image_doc, [[0, 1]])
        self.assertEqual(validate_paragraph_groups(image_doc, [[0], [1]]), [[0], [1]])

        heading_doc = Document(
            items=[
                TextBlock(text="标题", heading_level=2, block_id=0, translated="标题"),
                TextBlock(text="正文", block_id=1, translated="正文。"),
                TextBlock(text="正文二", block_id=2, translated="正文二。"),
            ]
        )
        with self.assertRaises(ParagraphMergeError):
            validate_paragraph_groups(heading_doc, [[0, 1], [2]])
        with self.assertRaises(ParagraphMergeError):
            validate_paragraph_groups(heading_doc, [[0], [1]])
        with self.assertRaises(ParagraphMergeError):
            validate_paragraph_groups(heading_doc, [[0], [1], [2], [2]])

    def test_render_merges_only_translated_groups_and_never_source(self) -> None:
        document = Document(
            items=[
                TextBlock(text="原文一。", translated="译文一。", block_id=0, paragraph_group=0),
                TextBlock(text="原文二。", translated="译文二。", block_id=1, paragraph_group=0),
                TextBlock(text="原文三。", translated="译文三。", block_id=2, paragraph_group=1),
            ]
        )
        self.assertEqual(
            render_markdown(document, translated=True),
            "译文一。译文二。\n\n译文三。\n",
        )
        self.assertEqual(
            render_markdown(document, translated=False),
            "原文一。\n\n原文二。\n\n原文三。\n",
        )

    def test_overlapping_batches_reuse_the_previous_last_block_as_anchor(self) -> None:
        self.assertEqual(
            batches_for_runs([[0, 1, 2, 3]], 2),
            [[0, 1], [1, 2], [2, 3]],
        )
        self.assertEqual(
            batches_for_runs([[0, 1, 2], [4, 5]], 2),
            [[0, 1], [1, 2], [4, 5]],
        )
        # batch_size=1 cannot add an anchor plus a new block.
        self.assertEqual(batches_for_runs([[0, 1]], 1), [[0], [1]])

    def test_anchor_join_and_anchor_split(self) -> None:
        joined: list[list[int]] = []
        self.assertFalse(
            stitch_batch_groups(joined, [0, 1, 2, 3], [[0, 1], [2, 3]])
        )
        self.assertTrue(
            stitch_batch_groups(joined, [3, 4, 5, 6], [[3, 4, 5], [6]])
        )
        self.assertEqual(joined, [[0, 1], [2, 3, 4, 5], [6]])

        split: list[list[int]] = []
        stitch_batch_groups(split, [0, 1, 2, 3], [[0, 1], [2, 3]])
        self.assertFalse(stitch_batch_groups(split, [3, 4, 5], [[3], [4, 5]]))
        self.assertEqual(split, [[0, 1], [2, 3], [4, 5]])


class ParagraphMergeSettingsTests(unittest.TestCase):
    def test_disabled_and_primary_uses_main_model_with_independent_reasoning(self) -> None:
        config = AppConfig().normalize()
        self.assertFalse(config.paragraph_merge.enabled)
        self.assertEqual(config.paragraph_merge.api_source, "translation")
        self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
        config.api.reasoning_mode = "high"
        config.api.reasoning_budget_tokens = 4096
        settings = merge_api_settings(config)
        self.assertEqual(settings.source, "translation")
        self.assertEqual(settings.model, config.api.model)
        self.assertEqual(settings.provider, config.api.provider)
        # The merge tier is explicit/default (high), not copied from the main.
        config.api.reasoning_mode = "low"
        self.assertEqual(merge_api_settings(config).reasoning_mode, "high")
        self.assertEqual(settings.reasoning_budget_tokens, 4096)
        self.assertEqual(settings.max_output_tokens, config.api.max_output_tokens)
        self.assertEqual(settings.max_output_tokens, 65536)
        config.paragraph_merge.reasoning_mode = "low"
        config.api.max_output_tokens = 2048
        settings = merge_api_settings(config)
        self.assertEqual(settings.reasoning_mode, "low")
        self.assertEqual(settings.max_output_tokens, 2048)

    def test_secondary_requires_explicit_model_and_uses_independent_reasoning(self) -> None:
        config = AppConfig().normalize()
        config.api.reasoning_mode = "high"
        config.paragraph_merge.enabled = True
        config.paragraph_merge.api_source = "secondary"
        with self.assertRaises(ParagraphMergeError) as context:
            merge_api_settings(config)
        self.assertIn("未填写第二模型", str(context.exception))
        config.paragraph_merge.model = "deepseek-v4-pro"
        config.normalize()
        self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
        settings = merge_api_settings(config)
        self.assertEqual(settings.source, "secondary")
        self.assertEqual(settings.provider, "deepseek")
        self.assertEqual(settings.model, "deepseek-v4-pro")
        # The explicit independent tier applies to the second model too.
        self.assertEqual(settings.reasoning_mode, "high")
        self.assertEqual(settings.max_output_tokens, 65536)
        config.paragraph_merge.reasoning_mode = "low"
        settings = merge_api_settings(config)
        self.assertEqual(settings.reasoning_mode, "low")
        self.assertEqual(settings.reasoning_budget_tokens, 0)
        config.paragraph_merge.reasoning_mode = "max"
        settings = merge_api_settings(config)
        self.assertEqual(settings.reasoning_mode, "max")

    def test_merge_request_shape_uses_main_output_allowance_and_high_thinking(self) -> None:
        config = AppConfig().normalize()
        config.api.reasoning_mode = "high"
        config.paragraph_merge.enabled = True
        settings = merge_api_settings(config)
        client = ApiClient(
            "sk-test-only",
            base_url=settings.base_url,
            model=settings.model,
            temperature=settings.temperature,
            max_output_tokens=settings.max_output_tokens,
            timeout_seconds=settings.timeout_seconds,
            retries=settings.retries,
            protocol=settings.protocol,
            provider=settings.provider,
            reasoning_mode=settings.reasoning_mode,
            reasoning_budget_tokens=settings.reasoning_budget_tokens,
            max_retry_wait_seconds=settings.max_retry_wait_seconds,
        )
        try:
            _url, body = client._request_spec("分组系统提示", "分组用户提示")
            # Thinking tokens count toward max_tokens, so the merge stage now
            # shares the main 65536-token allowance instead of a hard 8192.
            self.assertEqual(body["max_tokens"], 65536)
            self.assertEqual(body["thinking"], {"type": "enabled"})
            self.assertEqual(body["reasoning_effort"], "high")
            self.assertNotIn("temperature", body)
            # Explicitly choosing off still disables thinking; the output
            # allowance is unaffected.
            _url, off_body = client._request_spec(
                "分组系统提示", "分组用户提示", reasoning_mode="off"
            )
            self.assertEqual(off_body["max_tokens"], 65536)
            self.assertEqual(off_body["thinking"], {"type": "disabled"})
            self.assertNotIn("reasoning_effort", off_body)
            self.assertIn("temperature", off_body)
            # The main translation's own request still enables high thinking
            # with the full 65536-token allowance.
            _url, main_body = client._request_spec(
                "翻译系统提示",
                "翻译用户提示",
                max_output_tokens=config.api.max_output_tokens,
                reasoning_mode=config.api.reasoning_mode,
            )
            self.assertEqual(main_body["max_tokens"], 65536)
            self.assertEqual(main_body["thinking"], {"type": "enabled"})
            self.assertEqual(main_body["reasoning_effort"], "high")
        finally:
            client.close()

    def test_config_normalizes_merge_and_reasoning_values(self) -> None:
        config = AppConfig()
        config.api.reasoning_mode = "none"
        config.api.reasoning_budget_tokens = 999999
        config.paragraph_merge.provider = "unknown"
        config.paragraph_merge.model = "  deepseek-v4-pro  "
        config.paragraph_merge.reasoning_mode = "high"
        config.paragraph_merge.batch_blocks = 0
        config.normalize()
        self.assertEqual(config.api.reasoning_mode, "off")
        self.assertEqual(config.api.reasoning_budget_tokens, 0)
        self.assertEqual(config.paragraph_merge.provider, "deepseek")
        self.assertEqual(config.paragraph_merge.protocol, "openai_chat")
        self.assertEqual(config.paragraph_merge.model, "deepseek-v4-pro")
        self.assertEqual(config.paragraph_merge.base_url, "https://api.deepseek.com")
        self.assertEqual(config.paragraph_merge.reasoning_budget_tokens, 0)
        self.assertEqual(config.paragraph_merge.batch_blocks, 1)
        config.paragraph_merge.reasoning_mode = "not-a-mode"
        config.normalize()
        self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
        config.paragraph_merge.reasoning_mode = "inherit"
        config.normalize()
        self.assertEqual(config.paragraph_merge.reasoning_mode, "high")
        config.paragraph_merge.model = "not-a-deepseek-model"
        config.normalize()
        self.assertEqual(config.paragraph_merge.model, "")


class ParagraphMergeEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.layout = self.root / "paragraph_layout.json"
        self.cache = self.root / "paragraph_layout_cache.json"

    def _config(self) -> AppConfig:
        config = AppConfig()
        config.api.model = "deepseek-flash"
        config.paragraph_merge.enabled = True
        return config

    def test_groups_are_cached_by_content_model_prompt_and_reasoning(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。"])
        config = self._config()

        def plan(ids, call):
            return [[ids[0], ids[1]], [ids[2]]]

        client = FakeMergeClient(plan)
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(summary.paragraphs, 2)
        self.assertEqual(summary.merged_blocks, 1)
        self.assertEqual(summary.api_calls, 1)
        self.assertEqual(summary.cache_hits, 0)
        self.assertEqual(summary.failed_batches, 0)
        self.assertEqual(client.calls, 1)
        # The request contains only ids/translation text, never a replacement.
        self.assertIn("[BLK:0]", client.requests[0])
        self.assertTrue(self.layout.is_file())
        self.assertEqual([b.paragraph_group for b in document.text_blocks()], [0, 0, 1])

        second_doc = make_doc(["第一句。", "第二句。", "第三句。"])
        second_client = FakeMergeClient(plan)
        cached = merge_paragraphs(
            second_doc,
            config,
            second_client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(second_client.calls, 0)
        self.assertEqual(cached.api_calls, 0)
        self.assertEqual(cached.cache_hits, 1)
        self.assertEqual(cached.paragraphs, 2)

        changed = self._config()
        changed.paragraph_merge.reasoning_mode = "low"
        third_doc = make_doc(["第一句。", "第二句。", "第三句。"])
        third_client = FakeMergeClient(plan)
        refreshed = merge_paragraphs(
            third_doc,
            changed,
            third_client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(third_client.calls, 1)
        self.assertEqual(refreshed.cache_hits, 0)

    def test_batches_log_progress_and_persist_before_the_next_request(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 1
        cache_path = self.cache
        seen_before_second_call: list[int] = []

        class InspectingClient(FakeMergeClient):
            def complete(self, system_prompt, user_prompt, history=None):
                if self.calls == 1:
                    saved = json.loads(cache_path.read_text(encoding="utf-8"))
                    seen_before_second_call.append(len(saved["entries"]))
                return super().complete(system_prompt, user_prompt, history)

        client = InspectingClient(lambda ids, call: [[ids[0], ids[1]]])
        logs: list[str] = []
        progress: list[tuple[int, int, str]] = []
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        on_log=log_collector(logs),
            on_progress=lambda current, total, message: progress.append(
                (current, total, message)
            ),
        )
        # The first batch was already flushed to disk before batch two started,
        # so killing the worker during a later request cannot lose finished work.
        self.assertEqual(seen_before_second_call, [1])
        self.assertEqual(client.calls, 3)
        self.assertEqual(summary.failed_batches, 0)
        # Each batch groups its anchor with the next block, stitching all four
        # blocks into one paragraph across the two artificial boundaries.
        self.assertEqual(summary.paragraphs, 1)
        self.assertEqual(summary.overlap_joins, 2)
        self.assertTrue(any("1/3 批开始" in line for line in logs))
        self.assertTrue(any("1/3 批完成" in line and "用时" in line for line in logs))
        self.assertTrue(any("3/3 批完成" in line for line in logs))
        self.assertEqual([(cur, total) for cur, total, _ in progress], [(1, 3), (2, 3), (3, 3)])

    def test_anchor_agreement_joins_groups_across_batch_boundary(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 3
        config.paragraph_merge.concurrency = 1
        seen: list[list[int]] = []

        def plan(ids, call):
            seen.append(list(ids))
            if ids == [0, 1, 2]:
                return [[0], [1, 2]]
            self.assertEqual(ids, [2, 3])
            # The next batch sees anchor 2 together with new block 3; block 2
            # was already in group [1,2], so [1,2] and [2,3] become [1,2,3].
            return [[2, 3]]

        summary = merge_paragraphs(
            document,
            config,
            FakeMergeClient(plan),
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(seen, [[0, 1, 2], [2, 3]])
        self.assertEqual(summary.paragraphs, 2)
        self.assertEqual(summary.merged_blocks, 2)
        self.assertEqual(summary.overlap_joins, 1)
        self.assertEqual(
            [block.paragraph_group for block in document.text_blocks()],
            [0, 1, 1, 1],
        )
        layout = json.loads(self.layout.read_text(encoding="utf-8"))
        self.assertEqual(layout["groups"], [[0], [1, 2, 3]])

    def test_invalid_output_is_not_cached_and_falls_back_visibly(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        bad = FakeMergeClient(lambda ids, call: [[ids[0]]])
        summary = merge_paragraphs(
            document,
            config,
            bad,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        # Batches are [0,1] and [1,2]; both get one retry and both fall back.
        self.assertEqual(bad.calls, 4)
        self.assertEqual(summary.failed_batches, 2)
        self.assertEqual(summary.paragraphs, 3)
        self.assertEqual(summary.merged_blocks, 0)
        self.assertTrue(any("保留原段落" in warning for warning in summary.warnings))
        self.assertEqual([b.paragraph_group for b in document.text_blocks()], [0, 1, 2])
        # No rejected batch is cached.
        self.assertFalse(self.cache.exists())
        # A layout with fallback singletons is still export-replayable.
        loaded = load_saved_layout(make_doc(["第一句。", "第二句。", "第三句。"]), config, layout_path=self.layout)
        self.assertTrue(loaded.reused_layout)
        self.assertEqual(loaded.paragraphs, 3)

    def test_api_failure_falls_back_and_keeps_completed_batch_cache(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        client = FakeMergeClient(error=RuntimeError("temporary failure"))
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(summary.failed_batches, 2)
        self.assertEqual(summary.paragraphs, 3)
        self.assertTrue(all("temporary failure" in warning for warning in summary.warnings))

    def test_fatal_auth_error_stops_remaining_batches(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。", "第五句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 1
        client = FakeMergeClient(
            error=ApiError("invalid API key", kind="auth", retryable=False)
        )
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(client.calls, 1)
        self.assertEqual(summary.failed_batches, 4)
        self.assertEqual(summary.paragraphs, 5)
        self.assertTrue(any("提前停止" in warning for warning in summary.warnings))
        self.assertTrue(any("invalid API key" in warning for warning in summary.warnings))

    def test_consecutive_retryable_failures_stop_remaining_batches(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。", "第五句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 1
        client = FakeMergeClient(error=RuntimeError("gateway timeout"))
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(summary.failed_batches, 4)
        self.assertEqual(summary.paragraphs, 5)
        self.assertTrue(any("提前停止" in warning for warning in summary.warnings))

    def test_truncated_batches_fall_back_without_stopping_remaining_batches(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。", "第五句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        client = FakeMergeClient(error=ResponseTruncated("输出被截断"))
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        # Four batches, all truncated: each falls back to original paragraphs,
        # but a per-batch output-limit failure never aborts later requests.
        self.assertEqual(client.calls, 4)
        self.assertEqual(summary.failed_batches, 4)
        self.assertEqual(summary.paragraphs, 5)
        self.assertFalse(any("提前停止" in warning for warning in summary.warnings))
        self.assertTrue(all("输出被截断" in warning for warning in summary.warnings))
        self.assertFalse(self.cache.exists())

    def test_heading_and_image_are_hard_boundaries(self) -> None:
        document = Document(
            items=[
                TextBlock(text="标题", heading_level=2, block_id=0, translated="标题"),
                TextBlock(text="一", block_id=1, translated="第一句。"),
                TextBlock(text="二", block_id=2, translated="第二句。"),
                ImageBlock(page_index=3, source_path=Path("x.jpg"), kind="illustration"),
                TextBlock(text="三", block_id=3, translated="第三句。"),
                TextBlock(text="四", block_id=4, translated="第四句。"),
            ]
        )
        seen: list[list[int]] = []

        def plan(ids, call):
            seen.append(list(ids))
            return [ids]

        config = self._config()
        config.paragraph_merge.concurrency = 1
        merge_paragraphs(
            document,
            config,
            FakeMergeClient(plan),
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(seen, [[1, 2], [3, 4]])
        # Groups never include the heading or cross the image.
        groups = json.loads(self.layout.read_text(encoding="utf-8"))["groups"]
        self.assertEqual(groups, [[0], [1, 2], [3, 4]])

    def test_batches_overlap_and_stitch_in_original_order(self) -> None:
        document = make_doc(["第一句。", "第二句。", "第三句。", "第四句。"])
        config = self._config()
        config.paragraph_merge.batch_blocks = 3
        config.paragraph_merge.concurrency = 2

        class BarrierClient(FakeMergeClient):
            def __init__(self, plan) -> None:
                super().__init__(plan)
                self.barrier = threading.Barrier(2, timeout=5)
                self.second_done = threading.Event()
                self.active = 0
                self.max_active = 0
                self._active_lock = threading.Lock()

            def complete(self, system_prompt, user_prompt, history=None):
                with self._active_lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                try:
                    self.barrier.wait()
                    ids = [
                        int(value)
                        for value in re.findall(r"\[BLK:(\d+)\]", user_prompt)
                    ]
                    if ids == [0, 1, 2]:
                        # The later batch finishes first; stitching must still
                        # use original batch order.
                        if not self.second_done.wait(timeout=5):
                            raise AssertionError("second batch did not complete")
                    groups = super().complete(system_prompt, user_prompt, history)
                    if ids == [2, 3]:
                        self.second_done.set()
                    return groups
                finally:
                    with self._active_lock:
                        self.active -= 1

        def plan(ids, call):
            if ids == [0, 1, 2]:
                return [[0], [1, 2]]
            if ids == [2, 3]:
                return [[2, 3]]
            raise AssertionError(f"unexpected batch {ids}")

        client = BarrierClient(plan)
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(client.max_active, 2)
        self.assertEqual(client.calls, 2)
        self.assertEqual(summary.concurrency, 2)
        self.assertEqual(summary.paragraphs, 2)
        self.assertEqual(summary.merged_blocks, 2)
        self.assertEqual(summary.overlap_joins, 1)
        self.assertEqual(summary.failed_batches, 0)
        self.assertEqual(
            [block.paragraph_group for block in document.text_blocks()],
            [0, 1, 1, 1],
        )
        cache_payload = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(len(cache_payload["entries"]), 2)

    def test_concurrent_fatal_error_stops_new_batches(self) -> None:
        document = make_doc(
            ["第一句。", "第二句。", "第三句。", "第四句。", "第五句。"]
        )
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 2
        client = FakeMergeClient(
            error=ApiError("invalid API key", kind="auth", retryable=False)
        )
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(summary.failed_batches, 4)
        self.assertEqual(summary.paragraphs, 5)
        self.assertTrue(any("提前停止" in warning for warning in summary.warnings))
        self.assertTrue(any("其余 2 批" in warning for warning in summary.warnings))

    def test_failure_stop_uses_original_batch_order_under_concurrency(self) -> None:
        document = make_doc([f"第{i}句。" for i in range(8)])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 2

        class OrderedFailureClient(FakeMergeClient):
            def __init__(self) -> None:
                super().__init__()
                self.first_failed = threading.Event()
                self.seen_starts: list[int] = []

            def complete(self, system_prompt, user_prompt, history=None):
                ids = [
                    int(value)
                    for value in re.findall(r"\[BLK:(\d+)\]", user_prompt)
                ]
                with self._lock:
                    self.calls += 1
                    self.requests.append(user_prompt)
                    self.seen_starts.append(ids[0])
                if ids[0] == 0:
                    self.first_failed.set()
                    raise RuntimeError("batch 0 failed")
                if ids[0] == 1:
                    # The success in the middle must be observed before the
                    # ordered failure run can be decided.
                    if not self.first_failed.wait(timeout=5):
                        raise AssertionError("first batch did not fail")
                    return json.dumps({"groups": [[value] for value in ids]})
                if ids[0] in {2, 3}:
                    raise RuntimeError(f"batch {ids[0]} failed")
                raise AssertionError(f"unexpected over-dispatch of batch {ids[0]}")

        client = OrderedFailureClient()
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        # Serial order is fail, success, fail, fail -> stop after batch 4.
        # Completion order was fail, fail before the delayed success.
        self.assertEqual(sorted(client.seen_starts), [0, 1, 2, 3])
        self.assertEqual(len(client.seen_starts), 4)
        self.assertEqual(summary.failed_batches, 6)
        self.assertEqual(summary.paragraphs, 8)
        self.assertTrue(any("连续 2 批失败" in warning for warning in summary.warnings))

    def test_buffered_out_of_order_failures_wait_for_the_prefix(self) -> None:
        document = make_doc([f"第{i}句。" for i in range(8)])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 3

        class BufferedFailureClient(FakeMergeClient):
            def __init__(self) -> None:
                super().__init__()
                self.seen_starts: list[int] = []
                self.failures_seen = 0
                self.both_failed = threading.Event()

            def complete(self, system_prompt, user_prompt, history=None):
                ids = [
                    int(value)
                    for value in re.findall(r"\[BLK:(\d+)\]", user_prompt)
                ]
                with self._lock:
                    self.calls += 1
                    self.requests.append(user_prompt)
                    self.seen_starts.append(ids[0])
                    if ids[0] in {0, 2}:
                        self.failures_seen += 1
                        if self.failures_seen == 2:
                            self.both_failed.set()
                if ids[0] in {0, 2, 3}:
                    raise RuntimeError(f"batch {ids[0]} failed")
                if ids[0] == 1:
                    # Batches 1 and 3 fail before the middle success returns.
                    if not self.both_failed.wait(timeout=5):
                        raise AssertionError("out-of-order failures did not arrive")
                    return json.dumps({"groups": [[value] for value in ids]})
                raise AssertionError(f"unexpected batch {ids[0]}")

        client = BufferedFailureClient()
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        # Ordered results are F,S,F,F -> stop after the 4th requested batch.
        self.assertEqual(sorted(client.seen_starts), [0, 1, 2, 3])
        self.assertEqual(summary.failed_batches, 6)
        self.assertEqual(summary.paragraphs, 8)
        self.assertTrue(any("连续 2 批失败" in warning for warning in summary.warnings))

    def test_truncation_does_not_count_or_reset_a_failure_streak(self) -> None:
        document = make_doc([f"第{i}句。" for i in range(8)])
        config = self._config()
        config.paragraph_merge.batch_blocks = 2
        config.paragraph_merge.concurrency = 1

        class MixedFailureClient(FakeMergeClient):
            def __init__(self) -> None:
                super().__init__()
                self.seen_starts: list[int] = []

            def complete(self, system_prompt, user_prompt, history=None):
                ids = [
                    int(value)
                    for value in re.findall(r"\[BLK:(\d+)\]", user_prompt)
                ]
                with self._lock:
                    self.seen_starts.append(ids[0])
                if ids[0] == 1:
                    with self._lock:
                        self.calls += 1
                        self.requests.append(user_prompt)
                    raise ResponseTruncated("simulated truncation")
                if ids[0] in {0, 2}:
                    with self._lock:
                        self.calls += 1
                        self.requests.append(user_prompt)
                    raise RuntimeError(f"batch {ids[0]} failed")
                raise AssertionError(f"unexpected batch {ids[0]}")

        client = MixedFailureClient()
        summary = merge_paragraphs(
            document,
            config,
            client,
            layout_path=self.layout,
            cache_path=self.cache,
        )
        # Truncation neither increments nor resets the consecutive-failure
        # rule, so batch 3 is still tried and triggers the ordered stop.
        self.assertEqual(summary.failed_batches, 7)
        self.assertEqual(summary.paragraphs, 8)
        self.assertEqual(sorted(client.seen_starts), [0, 1, 2])
        self.assertTrue(any("连续 2 批失败" in warning for warning in summary.warnings))

    def test_saved_layout_rejects_changed_text_or_settings(self) -> None:
        original = make_doc(["第一句。", "第二句。"])
        config = self._config()
        merge_paragraphs(
            original,
            config,
            FakeMergeClient(lambda ids, call: [[ids[0], ids[1]]]),
            layout_path=self.layout,
            cache_path=self.cache,
        )
        changed = make_doc(["第一句。", "人工改过的第二句。"])
        with self.assertRaises(ParagraphMergeError) as context:
            load_saved_layout(changed, config, layout_path=self.layout)
        self.assertIn("不一致", str(context.exception))
        config.paragraph_merge.reasoning_mode = "low"
        with self.assertRaises(ParagraphMergeError):
            load_saved_layout(make_doc(["第一句。", "第二句。"]), config, layout_path=self.layout)


class ParagraphMergePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)
        self.config = default_test_config()
        self.engine = FakeOcrEngine(page_lines_for_book())

    def _plan(self, ids: list[int], call: int) -> list[list[int]]:
        if ids == [0, 1]:
            return [[0, 1]]
        return [[value] for value in ids]

    def _run(self, **kwargs):
        return run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            ocr_engine_factory=lambda _cfg: self.engine,
            **kwargs,
        )

    def _zh(self) -> str:
        return (self.output_dir / "book_zh.md").read_text(encoding="utf-8")

    def test_disabled_leaves_markdown_unchanged(self) -> None:
        client = FakeTranslationClient()
        result = self._run(client=client)
        self.assertEqual(result.paragraph_merge, {})
        self.assertFalse((self.output_dir / "work" / "paragraph_layout.json").exists())
        before = self._zh()
        merge = FakeMergeClient(self._plan)
        self.config.paragraph_merge.enabled = True
        merged = self._run(client=FakeTranslationClient(), paragraph_merge_client=merge)
        self.assertNotEqual(before, self._zh())
        self.assertIn("这是用于验证翻译流程的中文测试译文", before)
        self.assertEqual(merged.paragraph_merge["api_source"], "translation")

    def test_primary_merge_then_translate_only_cache_and_key_free_export_only(self) -> None:
        self.config.paragraph_merge.enabled = True
        primary = FakeTranslationClient()
        merge = FakeMergeClient(self._plan)
        result = self._run(client=primary, paragraph_merge_client=merge)
        self.assertEqual(merge.calls, 2)  # two runs separated by an illustration
        summary = result.paragraph_merge
        self.assertEqual(summary["source_blocks"], 4)
        self.assertEqual(summary["paragraphs"], 3)
        self.assertEqual(summary["merged_blocks"], 1)
        self.assertEqual(summary["failed_batches"], 0)
        self.assertEqual(summary["model"], self.config.api.model)
        self.assertEqual(summary["reasoning_mode"], "high")
        self.assertEqual(summary["max_output_tokens"], 65536)
        zh = self._zh()
        # First two blocks are adjacent and merged, so no blank line between them.
        self.assertNotIn("这是用于验证翻译流程的中文测试译文。\n\n这是用于验证翻译流程", zh)
        # cover, merged paragraph, illustration, paragraph, paragraph = 5 parts.
        self.assertEqual(zh.count("\n\n"), 4)
        self.assertEqual(
            json.loads((self.output_dir / "work" / "reports" / "paragraph_merge.json").read_text(encoding="utf-8"))["paragraphs"],
            3,
        )

        # translate-only reuses both the translation cache and grouping cache.
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must reuse OCR"))
        second_merge = FakeMergeClient(self._plan)
        cached = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            paragraph_merge_client=second_merge,
            translate_only=True,
            ocr_engine_factory=no_engine,
        )
        self.assertEqual(second_merge.calls, 0)
        self.assertEqual(cached.paragraph_merge["cache_hits"], 2)
        saved_zh = self._zh()

        # export-only never calls any API, requires no key, and reproduces groups.
        env = {name: "" for spec in PROVIDERS for name in spec.env_vars}
        env["NOVEL_TRANSLATOR_API_KEY"] = ""
        failing_client = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("export-only must not construct API clients"))
        with mock.patch.dict(os.environ, env), mock.patch(
            "novel_translator.pipeline.ApiClient", side_effect=failing_client
        ):
            exported = run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertEqual(exported.api_calls, 0)
        self.assertEqual(self._zh(), saved_zh)
        self.assertTrue(exported.paragraph_merge["reused_layout"])
        self.assertEqual(exported.paragraph_merge["api_calls"], 0)

    def test_secondary_model_is_used_with_independent_reasoning(self) -> None:
        self.config.paragraph_merge.enabled = True
        self.config.paragraph_merge.api_source = "secondary"
        self.config.paragraph_merge.provider = "openai"
        self.config.paragraph_merge.model = "deepseek-v4-pro"
        self.config.api.reasoning_mode = "high"
        self.config.api.reasoning_budget_tokens = 2048
        primary = FakeTranslationClient()
        merge = FakeMergeClient(self._plan)
        result = self._run(client=primary, paragraph_merge_client=merge)
        summary = result.paragraph_merge
        self.assertEqual(summary["api_source"], "secondary")
        self.assertEqual(summary["provider"], "deepseek")
        self.assertEqual(summary["model"], "deepseek-v4-pro")
        self.assertEqual(summary["reasoning_mode"], "high")
        self.assertEqual(summary["reasoning_budget_tokens"], 0)
        self.assertEqual(summary["max_output_tokens"], 65536)
        self.assertGreater(primary.calls, 0)
        self.assertEqual(merge.calls, 2)
        # A second model with explicit independent reasoning is kept too.
        self.config.paragraph_merge.reasoning_mode = "low"
        self.config.paragraph_merge.reasoning_budget_tokens = 1024
        result_two = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=FakeTranslationClient(),
            paragraph_merge_client=FakeMergeClient(self._plan),
            translate_only=True,
            ocr_engine_factory=lambda _cfg: self.engine,
        )
        self.assertEqual(result_two.paragraph_merge["reasoning_mode"], "low")
        self.assertEqual(result_two.paragraph_merge["reasoning_budget_tokens"], 0)
        self.assertGreater(result_two.paragraph_merge["api_calls"], 0)

    def test_failed_merge_output_falls_back_and_surfaces_warning(self) -> None:
        self.config.paragraph_merge.enabled = True
        bad = FakeMergeClient(lambda ids, call: [[ids[0]]])
        result = self._run(client=FakeTranslationClient(), paragraph_merge_client=bad)
        self.assertEqual(result.paragraph_merge["failed_batches"], 2)
        self.assertEqual(result.paragraph_merge["merged_blocks"], 0)
        self.assertTrue(any("段落合并" in warning for warning in result.warnings))
        self.assertTrue(result.zh_markdown and result.zh_markdown.exists())
        self.assertEqual(
            bad.calls, 4
        )  # invalid shape retried once per each of the two image-separated runs

    def test_snapshot_is_written_before_a_later_merge_cancellation(self) -> None:
        self.config.paragraph_merge.enabled = True
        with self.assertRaises(PipelineCancelled):
            self._run(
                client=FakeTranslationClient(),
                paragraph_merge_client=FakeMergeClient(
                    error=PipelineCancelled("任务已停止")
                ),
            )
        snapshot = load_translation_units(
            self.output_dir / "work" / "translation_units.jsonl"
        )
        self.assertEqual(len(snapshot), 4)
        self.assertTrue(all(unit["machine_translation"] for unit in snapshot))

    def test_export_only_without_layout_fails_clearly_and_does_not_call_api(self) -> None:
        self._run(client=FakeTranslationClient())
        self.config.paragraph_merge.enabled = True
        no_engine = lambda _cfg: (_ for _ in ()).throw(AssertionError("must reuse OCR"))
        with self.assertRaises(ParagraphMergeError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                export_only=True,
                ocr_engine_factory=no_engine,
            )
        self.assertIn("paragraph_layout.json", str(context.exception))

    def test_secondary_missing_model_fails_before_ocr(self) -> None:
        self.config.paragraph_merge.enabled = True
        self.config.paragraph_merge.api_source = "secondary"
        no_ocr = lambda _cfg: (_ for _ in ()).throw(AssertionError("must validate config before OCR"))
        with self.assertRaises(ParagraphMergeError) as context:
            run_pipeline(
                self.input_dir,
                self.output_dir,
                self.config,
                client=FakeTranslationClient(),
                ocr_engine_factory=no_ocr,
            )
        self.assertIn("第二模型", str(context.exception))


if __name__ == "__main__":
    unittest.main()
