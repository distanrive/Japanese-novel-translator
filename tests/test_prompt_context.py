from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.audit import audit_blocks
from novel_translator.cache import TranslationCache
from novel_translator.config import AppConfig
from novel_translator.document import Document, TextBlock
from novel_translator.prompting import (
    PromptLoadError,
    build_user_prompt,
    load_prompt_bundle,
    load_style_notes,
)
from novel_translator.translator import TranslationService, chunks_fingerprint
from tests.support import FakeTranslationClient


def make_document(texts: list[str]) -> Document:
    return Document(
        items=[TextBlock(text=text, block_id=i) for i, text in enumerate(texts)]
    )


def long_blocks(count: int = 3) -> list[str]:
    return [
        "彼女は窓の外を見つめていた。雨はまだ降り続いている。"
        "遠くの街灯が水たまりに揺れていた。",
        "「今日はどこにも行けないね」と彼は静かに言った。"
        "彼女は小さくうなずいて、傘の柄を握り直した。",
        "その声はどこか懐かしかった。少年は一度だけ深呼吸をしてから答えた。"
        "二人は並んで扉を開けた。",
    ][:count]


class PromptBundleTests(unittest.TestCase):
    def test_default_prompt_is_external_versioned_and_hashable(self) -> None:
        bundle = load_prompt_bundle()
        self.assertTrue(bundle.version)
        self.assertTrue(Path(bundle.source_path).is_file())
        self.assertEqual(len(bundle.prompt_hash), 64)
        self.assertIn("{{BLOCKS}}", bundle.user_template)
        prompt = build_user_prompt(
            ["テスト"],
            style_notes="语气简练。",
            template=bundle.user_template,
        )
        self.assertIn("语气简练。", prompt)
        self.assertIn("[BLK:0]\nテスト", prompt)

    def test_prompt_context_is_whole_source_and_not_character_truncated(self) -> None:
        long_before = "前文の原文：" + ("あ" * 1500) + "。"
        long_after = "後文の原文：" + ("い" * 1500) + "。"
        prompt = build_user_prompt(
            ["テスト"],
            context_before=long_before,
            context_after=long_after,
        )
        before, after = context_sections(prompt)
        self.assertEqual(before, long_before)
        self.assertEqual(after, long_after)

    def test_custom_prompt_loads_and_missing_placeholders_are_appended(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prompt.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "version": "custom-v1",
                        "system_prompt": "只输出译文。",
                        "user_template": "请翻译：\n{{BLOCKS}}",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bundle = load_prompt_bundle(path)
            self.assertEqual(bundle.version, "custom-v1")
            self.assertNotEqual(bundle.prompt_hash, load_prompt_bundle().prompt_hash)
            for placeholder in (
                "{{GLOSSARY}}",
                "{{PREV_CONTEXT}}",
                "{{NEXT_CONTEXT}}",
                "{{STYLE_NOTES}}",
            ):
                self.assertIn(placeholder, bundle.user_template)
            prompt = build_user_prompt(
                ["テスト"], style_notes="轻小说语气", template=bundle.user_template
            )
            self.assertIn("轻小说语气", prompt)

    def test_bad_prompt_and_style_files_fail_clearly_without_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = {
                "missing.json": None,
                "syntax.json": "{not json",
                "unknown.json": json.dumps({"schema_version": 1, "version": "x", "system_prompt": "s", "user_template": "{{BLOCKS}}", "evil": "x"}),
                "blocks.json": json.dumps({"schema_version": 1, "version": "x", "system_prompt": "s", "user_template": "no placeholder"}),
                "version.json": json.dumps({"schema_version": 9, "version": "x", "system_prompt": "s", "user_template": "{{BLOCKS}}"}),
            }
            for name, text in cases.items():
                path = root / name
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                with self.subTest(name=name):
                    with self.assertRaises(PromptLoadError):
                        load_prompt_bundle(path)
            yaml_path = root / "evil.yaml"
            yaml_path.write_text("!!python/object/apply:os.system ['echo hacked']", encoding="utf-8")
            with self.assertRaises(PromptLoadError):
                load_prompt_bundle(yaml_path)
            with self.assertRaises(PromptLoadError):
                load_style_notes(root / "missing.txt")
            notes = root / "notes.txt"
            notes.write_text("语气自然。\n", encoding="utf-8")
            self.assertEqual(load_style_notes(notes), "语气自然。")


def context_sections(prompt: str) -> tuple[str, str]:
    before = prompt.split(
        "【前文原文（仅作上下文参考，不是待翻译内容）】（不要翻译、复述或输出）\n",
        1,
    )[1].split("\n\n【后文原文", 1)[0]
    after = prompt.split(
        "【后文原文（仅作上下文参考，不是待翻译内容）】（不要翻译、复述或输出）\n",
        1,
    )[1].split("\n\n【项目翻译说明", 1)[0]
    return before, after


class RecordingClient(FakeTranslationClient):
    def __init__(self) -> None:
        super().__init__()
        self.user_prompts: list[str] = []

    def complete(self, system_prompt, user_prompt, history=None):
        self.user_prompts.append(user_prompt)
        return super().complete(system_prompt, user_prompt, history)


class FingerprintAndContextTests(unittest.TestCase):
    def test_fingerprint_includes_prompt_notes_context_and_policy(self) -> None:
        base = chunks_fingerprint(
            ["日本語"],
            "",
            model="m",
            base_url="http://x",
            temperature=0.35,
            max_output_tokens=128,
        )
        variants = [
            {"system_prompt": "other"},
            {"prompt_hash": "a" * 64},
            {"style_notes_hash_value": "b" * 64},
            {"context_before": "前文"},
            {"context_after": "后文"},
            {"context_paragraphs": 2},
        ]
        for overrides in variants:
            with self.subTest(overrides=overrides):
                self.assertNotEqual(
                    base,
                    chunks_fingerprint(
                        ["日本語"],
                        "",
                        model="m",
                        base_url="http://x",
                        temperature=0.35,
                        max_output_tokens=128,
                        **overrides,
                    ),
                )

    def test_custom_prompt_and_style_notes_are_used_and_change_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "prompt.json"
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "version": "custom-v2",
                        "system_prompt": "CUSTOM-SYSTEM",
                        "user_template": "【待翻译内容】\n{{BLOCKS}}\n\n现在开始翻译：",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bundle = load_prompt_bundle(path)
            client = FakeTranslationClient()
            config = AppConfig()
            config.translation.max_blocks = 1
            config.translation.context_paragraphs = 1
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                service = TranslationService(
                    client,
                    config,
                    cache,
                    prompt_bundle=bundle,
                    style_notes="STYLE-NOTES-123",
                )
                summary = service.translate(make_document(long_blocks(1)))
                self.assertEqual(summary.prompt_hash, bundle.prompt_hash)
                self.assertEqual(summary.prompt_source, str(path))
                self.assertTrue(summary.style_notes_hash)
                self.assertEqual(summary.rows[0].prompt_hash, bundle.prompt_hash)
                self.assertEqual(client.calls, 1)

    def test_context_is_original_source_from_both_sides_in_whole_paragraphs(self) -> None:
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 2
        config.translation.concurrency = 1
        texts = [
            f"第{i + 1}段：彼女は窓の外を見つめていた。"
            "雨はまだ降り続いている。遠くの街灯が水たまりに揺れていた。"
            for i in range(5)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            client = RecordingClient()
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                service = TranslationService(client, config, cache)
                summary = service.translate(make_document(texts))
                self.assertEqual(summary.chunks, 5)
                self.assertEqual(summary.context_paragraphs, 2)
                self.assertEqual(client.calls, 5)
                self.assertTrue(all(not history for history in client.history_calls))
                for index, prompt in enumerate(client.user_prompts):
                    before, after = context_sections(prompt)
                    self.assertEqual(
                        before,
                        "\n\n".join(texts[max(0, index - 2) : index]) or "（无）",
                    )
                    self.assertEqual(
                        after,
                        "\n\n".join(texts[index + 1 : index + 3]) or "（无）",
                    )
                    self.assertNotIn("这是用于验证翻译流程的中文测试译文", before + after)

    def test_context_uses_whole_paragraphs_and_can_be_disabled(self) -> None:
        texts = long_blocks(3)
        config = AppConfig()
        config.translation.max_blocks = 1
        config.translation.context_paragraphs = 1
        config.translation.concurrency = 1
        with tempfile.TemporaryDirectory() as tmp:
            client = RecordingClient()
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                TranslationService(client, config, cache).translate(make_document(texts))
            before, after = context_sections(client.user_prompts[1])
            self.assertEqual(before, texts[0])
            self.assertEqual(after, texts[2])

            off = AppConfig()
            off.translation.max_blocks = 1
            off.translation.context_paragraphs = 0
            client_off = RecordingClient()
            with TranslationCache(Path(tmp) / "off.sqlite3") as cache:
                TranslationService(client_off, off, cache).translate(make_document(texts))
            for prompt in client_off.user_prompts:
                self.assertEqual(context_sections(prompt), ("（无）", "（无）"))

    def test_split_fallback_passes_sibling_source_as_nearest_context(self) -> None:
        class SplitTriggerClient(RecordingClient):
            def complete(self, system_prompt, user_prompt, history=None):
                result = super().complete(system_prompt, user_prompt, history)
                if self.calls <= 2:
                    return "[BLK:0]\n" + ("这是用于验证翻译流程的中文测试译文。" * 4)
                return result

        config = AppConfig()
        config.translation.max_blocks = 2
        config.translation.context_paragraphs = 1
        config.translation.concurrency = 1
        texts = long_blocks(3) + [long_blocks(3)[0] + "もう一度。"]
        client = SplitTriggerClient()
        with tempfile.TemporaryDirectory() as tmp:
            with TranslationCache(Path(tmp) / "cache.sqlite3") as cache:
                summary = TranslationService(client, config, cache).translate(
                    make_document(texts)
                )
        self.assertEqual(summary.chunks, 2)
        self.assertEqual(client.calls, 5)
        # Calls 0..1 were the two failed attempts for the whole 2-block chunk;
        # calls 2 and 3 are the split left/right halves.
        left_before, left_after = context_sections(client.user_prompts[2])
        right_before, right_after = context_sections(client.user_prompts[3])
        self.assertEqual(left_before, "（无）")
        self.assertEqual(left_after, texts[1])
        self.assertEqual(right_before, texts[0])
        self.assertEqual(right_after, texts[2])

    def test_changing_context_paragraphs_invalidates_old_chunk_cache(self) -> None:
        off = AppConfig()
        off.translation.max_blocks = 1
        off.translation.context_paragraphs = 0
        on = AppConfig()
        on.translation.max_blocks = 1
        on.translation.context_paragraphs = 1
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.sqlite3"
            with TranslationCache(path) as cache:
                first = FakeTranslationClient()
                TranslationService(first, off, cache).translate(make_document(long_blocks(3)))
                self.assertEqual(first.calls, 3)
                repeated = FakeTranslationClient()
                cached = TranslationService(repeated, off, cache).translate(
                    make_document(long_blocks(3))
                )
                self.assertEqual(repeated.calls, 0)
                self.assertEqual(cached.cache_hits, 3)
            with TranslationCache(path) as cache:
                second = FakeTranslationClient()
                TranslationService(second, on, cache).translate(make_document(long_blocks(3)))
                self.assertEqual(second.calls, 3)


class ExtraAuditTests(unittest.TestCase):
    def test_normal_chinese_with_onomatopoeia_is_not_flagged(self) -> None:
        source = (
            "夜の帳が降りて、遠くで雷が轟いていた。彼女は肩をすくめて傘を前に押し出した。"
            "軒下の雨が細い線になって流れ落ちる。街灯が濡れた石畳に長い影を落としていた。"
            "彼は何か小さく呟いたが、風の音にかき消されてしまった。"
            "二人は静かな商店街をゆっくりと歩いていった。"
        )
        translation = (
            "夜色沉了下来，远处传来轰隆隆的雷声。她缩了缩肩膀，把伞又往前撑了一些。"
            "屋檐下的雨水哗啦啦淌成一条细线。街灯在湿漉漉的石板上拉出长长的影子。"
            "他低声说了一句什么，却被风声盖过去了。两人沿着空荡荡的商店街慢慢往前走。"
        )
        audit = audit_blocks([source], [translation])
        self.assertTrue(audit.passed, audit.flags)
        self.assertGreater(audit.han_ratio, 0.9)

    def test_duplicate_outputs_and_repetition_are_flagged(self) -> None:
        source = ["彼女は窓の外を見つめていた。" * 2, "少年は静かにうなずいて扉を開けた。" * 2]
        same = "这是一个完整而自然的中文译文句子，用来检测异常重复输出。" * 2
        duplicate = audit_blocks(source, [same, same])
        self.assertIn("consecutive_identical_translations", duplicate.flags)

        long_source = ["彼女は窓の外を見つめていた。" * 10]
        repeated_text = "这是一段反复出现的句子。" * 9
        repeated = audit_blocks(long_source, [repeated_text])
        self.assertIn("repetitive_translation", repeated.flags)

    def test_mostly_non_chinese_translation_is_flagged(self) -> None:
        source = ["彼女は窓の外を見つめていた。" * 12]
        english = (
            "This is a deliberately long English translation with no Chinese characters at all. "
            "It keeps going for a while so the target language check can notice the mismatch."
        )
        audit = audit_blocks(source, [english])
        self.assertIn("low_chinese_ratio", audit.flags)
        self.assertEqual(audit.han_chars, 0)


if __name__ == "__main__":
    unittest.main()
