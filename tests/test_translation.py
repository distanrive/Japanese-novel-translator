from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from novel_translator.audit import audit_blocks
from novel_translator.cache import TranslationCache
from novel_translator.config import AppConfig
from novel_translator.document import Document, TextBlock
from novel_translator.errors import ResponseTruncated, TranslationError
from novel_translator.translator import (
    TranslationService,
    build_chunks,
    chunks_fingerprint,
)
from tests.support import (
    FakeTranslationClient,
    fake_translation_for_blocks,
    log_collector,
    source_blocks_from_prompt,
)

BLOCKS = [
    "彼女は窓の外を見つめていた。雨はまだ降り続いている。",
    "「今日はどこにも行けないね」と彼は静かに言った。",
    "少女は振り返らずに小さくうなずいた。",
]


def make_document(texts: list[str]) -> Document:
    document = Document(
        items=[TextBlock(text=text, block_id=index) for index, text in enumerate(texts)]
    )
    return document


class ChunkingAndFingerprintTests(unittest.TestCase):
    def test_build_chunks_by_blocks_and_chars(self) -> None:
        blocks = make_document(["aaaa", "bb", "cccccc", "dd"]).text_blocks()
        chunks = build_chunks(blocks, max_source_chars=100, max_blocks=2)
        self.assertEqual([[block.text for block in chunk] for chunk in chunks], [["aaaa", "bb"], ["cccccc", "dd"]])
        chunks = build_chunks(blocks, max_source_chars=5, max_blocks=10)
        self.assertEqual(
            [[block.text for block in chunk] for chunk in chunks],
            [["aaaa"], ["bb"], ["cccccc"], ["dd"]],
        )

    def test_fingerprint_changes_with_prompt_inputs(self) -> None:
        base = chunks_fingerprint(
            ["日本語"],
            "",
            model="deepseek-flash",
            base_url="https://api.deepseek.com",
            temperature=0.35,
            max_output_tokens=8192,
        )
        self.assertNotEqual(
            base,
            chunks_fingerprint(
                ["別の日本語"],
                "",
                model="deepseek-flash",
                base_url="https://api.deepseek.com",
                temperature=0.35,
                max_output_tokens=8192,
            ),
        )
        self.assertNotEqual(
            base,
            chunks_fingerprint(
                ["日本語"],
                "",
                model="deepseek-flash",
                base_url="https://api.deepseek.com",
                temperature=0.35,
                max_output_tokens=8192,
                protocol="openai_responses",
            ),
        )
        self.assertNotEqual(
            base,
            chunks_fingerprint(
                ["日本語"],
                "",
                model="deepseek-flash",
                base_url="https://api.deepseek.com",
                temperature=0.35,
                max_output_tokens=8192,
                provider="openai",
            ),
        )
        self.assertNotEqual(
            base,
            chunks_fingerprint(
                ["日本語"],
                "用語 → 术语",
                model="deepseek-flash",
                base_url="https://api.deepseek.com",
                temperature=0.35,
                max_output_tokens=8192,
            ),
        )
        self.assertNotEqual(
            base,
            chunks_fingerprint(
                ["日本語"],
                "",
                model="deepseek-v4-pro",
                base_url="https://api.deepseek.com",
                temperature=0.35,
                max_output_tokens=8192,
            ),
        )


class CacheTests(unittest.TestCase):
    def test_cache_roundtrip_and_invalid_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(path) as cache:
                self.assertIsNone(cache.get("missing"))
                cache.put("fp", ["第一段", "第二段"], model="m", prompt_version="v")
                self.assertEqual(cache.get("fp"), ["第一段", "第二段"])
                # Invalid JSON should be treated as a cache miss.
                cache._connection.execute(
                    "UPDATE chunks SET blocks_json = ? WHERE fingerprint = ?", ("{bad", "fp")
                )
                cache._connection.commit()
                self.assertIsNone(cache.get("fp"))


class ServiceTests(unittest.TestCase):
    def test_translate_and_reuse_cache(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 2
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            client = FakeTranslationClient()
            with TranslationCache(cache_path) as cache:
                document = make_document(BLOCKS)
                summary = TranslationService(client, config, cache, []).translate(document)
            self.assertEqual(summary.chunks, 2)
            self.assertEqual(summary.translated_blocks, 3)
            self.assertEqual(summary.api_calls, 2)
            self.assertEqual(summary.cache_hits, 0)
            self.assertTrue(all(block.translated for block in document.text_blocks()))
            self.assertTrue(all(row.status == "pass" for row in summary.rows))
            self.assertEqual(client.usage["total_tokens"], 400)

            client_two = FakeTranslationClient()
            with TranslationCache(cache_path) as cache:
                document_two = make_document(BLOCKS)
                summary_two = TranslationService(client_two, config, cache, []).translate(document_two)
            self.assertEqual(summary_two.chunks, 2)
            self.assertEqual(summary_two.cache_hits, 2)
            self.assertEqual(summary_two.api_calls, 0)
            self.assertEqual(client_two.calls, 0)
            self.assertEqual(
                [block.translated for block in document.text_blocks()],
                [block.translated for block in document_two.text_blocks()],
            )

    def test_changed_source_retranslates(self) -> None:
        config = AppConfig()
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(cache_path) as cache:
                TranslationService(FakeTranslationClient(), config, cache, []).translate(make_document(BLOCKS))
            client = FakeTranslationClient()
            changed = list(BLOCKS)
            changed[1] = "「今日は家にいよう」と彼は言った。"
            with TranslationCache(cache_path) as cache:
                summary = TranslationService(client, config, cache, []).translate(make_document(changed))
            self.assertEqual(client.calls, 1)
            self.assertEqual(summary.cache_hits, 0)

    def test_cache_hit_and_missing_marker_retry(self) -> None:
        class BadOnce(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0
                self.prompts: list[str] = []

            def complete(self, system_prompt: str, user_prompt: str) -> str:
                self.attempts += 1
                self.prompts.append(user_prompt)
                if self.attempts == 1:
                    return "这是一段没有块标记的回复。"
                return super().complete(system_prompt, user_prompt)

        config = AppConfig()
        client = BadOnce()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                document = make_document([BLOCKS[0]])
                summary = TranslationService(client, config, cache, []).translate(document)
        self.assertEqual(client.attempts, 2)
        self.assertEqual(client.calls, 1)
        self.assertEqual(summary.chunks, 1)
        self.assertTrue(document.text_blocks()[0].translated)
        self.assertIn("本批共 1 块", client.prompts[1])
        self.assertIn("[BLK:0]", client.prompts[1])

    def test_harmless_trailing_empty_extra_marker_needs_no_retry(self) -> None:
        class ExtraEmpty(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0

            def complete(self, system_prompt: str, user_prompt: str) -> str:
                self.attempts += 1
                return super().complete(system_prompt, user_prompt) + "\n[BLK:1]\n"

        config = AppConfig()
        client = ExtraEmpty()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                document = make_document([BLOCKS[0]])
                summary = TranslationService(client, config, cache, []).translate(document)
        self.assertEqual(client.attempts, 1)
        self.assertEqual(client.calls, 1)
        self.assertEqual(summary.cache_hits, 0)
        self.assertTrue(document.text_blocks()[0].translated)

    def test_truncated_chunk_splits_and_succeeds(self) -> None:
        class TruncatingClient(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0
                self.truncated = 0

            def complete(self, system_prompt: str, user_prompt: str) -> str:
                self.attempts += 1
                blocks = source_blocks_from_prompt(user_prompt)
                if len(blocks) > 1:
                    self.truncated += 1
                    raise ResponseTruncated("simulated truncation")
                return super().complete(system_prompt, user_prompt)

        config = AppConfig()
        client = TruncatingClient()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                document = make_document(BLOCKS[:2])
                summary = TranslationService(client, config, cache, []).translate(document)
        self.assertEqual(client.truncated, 1)
        self.assertEqual(client.attempts, 3)
        self.assertEqual(client.calls, 2)
        self.assertEqual(summary.chunks, 1)
        self.assertTrue(all(block.translated for block in document.text_blocks()))

    def test_split_failure_does_not_cache_children(self) -> None:
        sources = [
            "彼女は窓の外を見つめていた。",
            "雨はまだ降り続いている。",
            "「今日はどこにも行けないね」と彼は言った。",
            "少年は一度だけ深呼吸をしてから答えた。",
        ]
        left_first = "这是左侧第一段的正常译文。"
        duplicate = "这是用于触发相邻重复校验的相同译文。"
        right_last = "这是右侧另一段完全不同的译文。"
        good_left_second = "这是左侧第二段的独立译文。"
        good_right_first = "这是右侧第一段的独立译文。"

        class SplitAuditClient(FakeTranslationClient):
            def __init__(self, *, allow_combined: bool) -> None:
                super().__init__()
                self.allow_combined = allow_combined
                self.attempts = 0

            def complete(self, system_prompt, user_prompt, history=None):
                blocks = source_blocks_from_prompt(user_prompt)
                self.attempts += 1
                self.calls += 1
                self.history_calls.append(list(history or []))
                self.usage["total_tokens"] += 10
                if len(blocks) == 4:
                    values = [left_first, duplicate, duplicate, right_last]
                elif len(blocks) == 2:
                    if blocks[0].startswith("彼女"):
                        values = [
                            left_first,
                            good_left_second if self.allow_combined else duplicate,
                        ]
                    else:
                        values = [
                            good_right_first if self.allow_combined else duplicate,
                            right_last,
                        ]
                else:
                    values = [left_first]
                return "\n".join(
                    f"[BLK:{index}]\n{text}"
                    for index, text in enumerate(values)
                )

        config = AppConfig()
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(cache_path) as cache:
                bad = SplitAuditClient(allow_combined=False)
                with self.assertRaises(TranslationError):
                    TranslationService(bad, config, cache, []).translate(
                        make_document(sources)
                    )
                rows = cache._connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                self.assertEqual(rows, 0)

            good = SplitAuditClient(allow_combined=True)
            with TranslationCache(cache_path) as cache:
                document = make_document(sources)
                summary = TranslationService(good, config, cache, []).translate(document)
                self.assertEqual(good.attempts, 4)
                self.assertEqual(summary.api_calls, good.calls)
                self.assertTrue(all(block.translated for block in document.text_blocks()))

            again = SplitAuditClient(allow_combined=True)
            with TranslationCache(cache_path) as cache:
                summary_two = TranslationService(again, config, cache, []).translate(
                    make_document(sources)
                )
            self.assertEqual(again.attempts, 0)
            self.assertEqual(summary_two.cache_hits, 1)

    def test_persistent_bad_output_raises(self) -> None:
        class AlwaysBad(FakeTranslationClient):
            def complete(self, system_prompt: str, user_prompt: str) -> str:
                self.calls += 1
                return "没有块标记"

        config = AppConfig()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                with self.assertRaises(TranslationError):
                    TranslationService(AlwaysBad(), config, cache, []).translate(
                        make_document([BLOCKS[0]])
                    )

    def test_audit_failure_retry(self) -> None:
        class MetaOnce(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0

            def complete(self, system_prompt: str, user_prompt: str) -> str:
                self.attempts += 1
                if self.attempts == 1:
                    blocks = source_blocks_from_prompt(user_prompt)
                    return "以下是翻译：\n" + fake_translation_for_blocks(blocks)
                return super().complete(system_prompt, user_prompt)

        config = AppConfig()
        client = MetaOnce()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                document = make_document([BLOCKS[0]])
                TranslationService(client, config, cache, []).translate(document)
        self.assertEqual(client.attempts, 2)
        self.assertEqual(client.calls, 1)
        audit = audit_blocks([BLOCKS[0]], [document.text_blocks()[0].translated or ""])
        self.assertTrue(audit.passed)

    def test_provider_and_protocol_are_reported_and_invalidate_cache(self) -> None:
        config = AppConfig()
        config.api.model = "same-model"
        client_one = FakeTranslationClient()
        client_one.model_name = "same-model"
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(cache_path) as cache:
                summary_one = TranslationService(
                    client_one, config, cache, []
                ).translate(make_document([BLOCKS[0]]))
            self.assertEqual(summary_one.provider, "deepseek")
            self.assertEqual(summary_one.protocol, "openai_chat")
            self.assertEqual(summary_one.rows[0].provider, "deepseek")
            self.assertEqual(summary_one.rows[0].protocol, "openai_chat")
            self.assertEqual(client_one.calls, 1)

            client_two = FakeTranslationClient()
            client_two.model_name = "same-model"
            client_two.provider = "openai"
            client_two.protocol = "openai_responses"
            with TranslationCache(cache_path) as cache:
                summary_two = TranslationService(
                    client_two, config, cache, []
                ).translate(make_document([BLOCKS[0]]))
            self.assertEqual(client_two.calls, 1, "protocol/provider change must miss cache")
            self.assertEqual(summary_two.provider, "openai")
            self.assertEqual(summary_two.protocol, "openai_responses")
            self.assertEqual(summary_two.rows[0].protocol, "openai_responses")

            client_three = FakeTranslationClient()
            client_three.model_name = "same-model"
            client_three.provider = "openai"
            client_three.protocol = "openai_responses"
            with TranslationCache(cache_path) as cache:
                summary_three = TranslationService(
                    client_three, config, cache, []
                ).translate(make_document([BLOCKS[0]]))
            self.assertEqual(client_three.calls, 0)
            self.assertEqual(summary_three.cache_hits, 1)


class TranslationConcurrencyTests(unittest.TestCase):
    def test_chunks_overlap_and_are_committed_in_original_order(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 0
        config.translation.concurrency = 2

        class BarrierClient(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.barrier = threading.Barrier(2, timeout=5)
                self.active = 0
                self.max_active = 0
                self._active_lock = threading.Lock()

            def complete(self, system_prompt, user_prompt, history=None):
                with self._active_lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                try:
                    self.barrier.wait()
                    return super().complete(system_prompt, user_prompt, history)
                finally:
                    with self._active_lock:
                        self.active -= 1

        client = BarrierClient()
        document = make_document(BLOCKS[:2])
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                summary = TranslationService(client, config, cache).translate(
                    document
                )
                rows = cache._connection.execute(
                    "SELECT COUNT(*) FROM chunks"
                ).fetchone()[0]
        self.assertEqual(client.max_active, 2)
        self.assertEqual(client.calls, 2)
        self.assertEqual(summary.concurrency, 2)
        self.assertEqual([row.index for row in summary.rows], [1, 2])
        self.assertEqual(summary.rows[0].block_start, 1)
        self.assertEqual(summary.rows[1].block_start, 2)
        self.assertEqual(rows, 2)
        self.assertTrue(
            all(block.translated for block in document.text_blocks())
        )

    def test_report_order_is_independent_of_completion_order(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 0
        config.translation.concurrency = 2

        class ReorderingClient(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.second_done = threading.Event()

            def complete(self, system_prompt, user_prompt, history=None):
                blocks = source_blocks_from_prompt(user_prompt)
                if blocks[0] == BLOCKS[0]:
                    if not self.second_done.wait(timeout=5):
                        raise AssertionError("second chunk did not complete")
                    return super().complete(system_prompt, user_prompt, history)
                result = super().complete(system_prompt, user_prompt, history)
                if blocks[0] == BLOCKS[1]:
                    self.second_done.set()
                return result

        client = ReorderingClient()
        document = make_document(BLOCKS[:2])
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                summary = TranslationService(client, config, cache).translate(
                    document
                )
        self.assertEqual([row.index for row in summary.rows], [1, 2])
        self.assertEqual([row.block_start for row in summary.rows], [1, 2])
        self.assertTrue(
            all(block.translated for block in document.text_blocks())
        )

    def test_identical_chunks_share_one_fingerprint_request(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 0
        config.translation.concurrency = 2

        class SlowClient(FakeTranslationClient):
            def complete(self, system_prompt, user_prompt, history=None):
                # Without the per-fingerprint lock both workers would enter
                # this call and pay for the same cache-miss request twice.
                time.sleep(0.1)
                return super().complete(system_prompt, user_prompt, history)

        client = SlowClient()
        document = make_document(["同じ文。", "同じ文。"])
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                summary = TranslationService(client, config, cache).translate(
                    document
                )
        self.assertEqual(client.calls, 1)
        self.assertEqual(summary.cache_hits, 1)
        self.assertTrue(
            all(block.translated for block in document.text_blocks())
        )

    def test_identical_chunks_share_the_first_failure_without_retrying(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 0
        config.translation.concurrency = 2

        class FailingDuplicateClient(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0
                self._attempt_lock = threading.Lock()

            def complete(self, system_prompt, user_prompt, history=None):
                with self._attempt_lock:
                    self.attempts += 1
                time.sleep(0.1)
                raise TranslationError("same fingerprint failure")

        client = FailingDuplicateClient()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                with self.assertRaises(TranslationError) as context:
                    TranslationService(client, config, cache).translate(
                        make_document(["同じ文。", "同じ文。"])
                    )
        self.assertEqual(client.attempts, 1)
        self.assertIn("same fingerprint failure", str(context.exception))

    def test_multiple_failures_raise_lowest_chunk_index_deterministically(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 0
        config.translation.concurrency = 2

        class TwoFailures(FakeTranslationClient):
            def __init__(self) -> None:
                super().__init__()
                self.second_failed = threading.Event()

            def complete(self, system_prompt, user_prompt, history=None):
                blocks = source_blocks_from_prompt(user_prompt)
                if blocks[0] == BLOCKS[0]:
                    if not self.second_failed.wait(timeout=5):
                        raise AssertionError("second chunk did not fail")
                    raise TranslationError("chunk-one failure")
                self.second_failed.set()
                raise TranslationError("chunk-two failure")

        logs: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                with self.assertRaises(TranslationError) as context:
                    TranslationService(
                        TwoFailures(),
                        config,
                        cache,
        on_log=log_collector(logs),
                    ).translate(make_document(BLOCKS))
        self.assertEqual(str(context.exception), "chunk-one failure")
        self.assertTrue(any("chunk-two failure" in line for line in logs))


if __name__ == "__main__":
    unittest.main()
