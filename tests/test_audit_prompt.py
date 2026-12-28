from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from novel_translator.audit import audit_blocks, parse_marked_blocks
from novel_translator.glossary import load_glossary, select_glossary
from novel_translator.prompting import PROMPT_VERSION, SYSTEM_PROMPT, build_user_prompt


class ParserAndAuditTests(unittest.TestCase):
    def test_marked_blocks_parse(self) -> None:
        raw = "[BLK:0]\n你好\n\n[BLK:1]\n世界"
        blocks, errors = parse_marked_blocks(raw, 2)
        self.assertEqual(blocks, ["你好", "世界"])
        self.assertEqual(errors, [])

    def test_marked_blocks_accepts_code_fence(self) -> None:
        raw = "```markdown\n[BLK:0]\n你好\n```"
        blocks, errors = parse_marked_blocks(raw, 1)
        self.assertEqual(blocks, ["你好"])
        self.assertEqual(errors, [])

    def test_marked_blocks_reject_missing_or_extra_blocks(self) -> None:
        blocks, errors = parse_marked_blocks("[BLK:0]\n你好", 2)
        self.assertIsNone(blocks)
        self.assertTrue(any("缺少" in error for error in errors))

        blocks, errors = parse_marked_blocks("[BLK:1]\n你好\n[BLK:0]\n世界", 2)
        self.assertIsNone(blocks)
        self.assertTrue(errors)

        blocks, errors = parse_marked_blocks("[BLK:0]\n你好\n[BLK:0]\n重复", 1)
        self.assertIsNone(blocks)
        self.assertTrue(any("重复" in error for error in errors))

    def test_marked_blocks_reject_preamble_and_absence(self) -> None:
        blocks, errors = parse_marked_blocks("以下是翻译：\n[BLK:0]\n你好", 1)
        self.assertIsNone(blocks)
        self.assertTrue(any("多余文字" in error for error in errors))
        blocks, errors = parse_marked_blocks("你好", 1)
        self.assertIsNone(blocks)
        self.assertTrue(errors)

    def test_marked_blocks_ignores_only_trailing_empty_extra_sentinel(self) -> None:
        blocks, errors = parse_marked_blocks(
            "[BLK:0]\n你好\n\n[BLK:1]\n世界\n[BLK:2]\n", 2
        )
        self.assertEqual(blocks, ["你好", "世界"])
        self.assertEqual(errors, [])

        blocks, errors = parse_marked_blocks(
            "[BLK:0]\n你好\n\n[BLK:1]\n世界\n[BLK:2]\n不应存在的译文", 2
        )
        self.assertIsNone(blocks)
        self.assertTrue(any("多余" in error for error in errors))

        blocks, errors = parse_marked_blocks(
            "[BLK:0]\n你好\n\n[BLK:2]\n\n[BLK:1]\n世界", 2
        )
        self.assertIsNone(blocks)
        self.assertTrue(errors)

        blocks, errors = parse_marked_blocks(
            "[BLK:0]\n你好\n[BLK:0]\n\n[BLK:1]\n世界", 2
        )
        self.assertIsNone(blocks)
        self.assertTrue(any("重复" in error for error in errors))

    def test_audit_passes_for_reasonable_translation(self) -> None:
        source = ["彼女は窓の外を見つめていた。雨はまだ降り続いている。"]
        translation = ["她望着窗外，雨还在不停地下着。"]
        audit = audit_blocks(source, translation)
        self.assertTrue(audit.passed)
        self.assertEqual(audit.status, "pass")
        self.assertEqual(audit.flags, [])

    def test_audit_flags_missing_block_and_empty_translation(self) -> None:
        source = ["彼女は窓の外を見つめていた。", "雨はまだ降り続いている。"]
        audit = audit_blocks(source, ["她望着窗外。"])
        self.assertIn("block_count_mismatch", audit.flags)
        audit = audit_blocks(source, ["她望着窗外。", "   "])
        self.assertIn("empty_translation", audit.flags)

    def test_audit_flags_meta_commentary(self) -> None:
        source = ["彼女は窓の外を見つめていた。"]
        audit = audit_blocks(source, ["以下是翻译：\n她望着窗外。"])
        self.assertIn("model_meta_commentary", audit.flags)

    def test_audit_flags_short_and_long_translation(self) -> None:
        source = ["彼女は窓の外を見つめていた。" * 8]
        short_audit = audit_blocks(source, ["她望着窗外。"])
        self.assertIn("translation_too_short", short_audit.flags)
        long_audit = audit_blocks(source, ["很长的中文翻译。" * 100])
        self.assertIn("translation_too_long", long_audit.flags)

    def test_audit_flags_japanese_leakage_and_copied_source(self) -> None:
        source = ["これは日本語の文章です。小さな声で笑った。"]
        leaked = audit_blocks(source, ["これは日本語の文章です。" * 6])
        self.assertIn("excessive_japanese_leakage", leaked.flags)
        long_source = "彼女は窓の外を見つめていた。" + "あ" * 70
        copied = audit_blocks([long_source], [long_source + "，这是一段非常长的中文译文。" * 40])
        self.assertIn("source_lines_copied", copied.flags)


class PromptAndGlossaryTests(unittest.TestCase):
    def test_prompt_is_generic_and_contains_block_contract(self) -> None:
        for forbidden in ("某作品", "某系列", "主角名", "原作标题"):
            self.assertNotIn(forbidden, SYSTEM_PROMPT)
        self.assertIn("[BLK:n]", SYSTEM_PROMPT)
        self.assertIn("[BLK:0]", build_user_prompt(["テスト"]))
        self.assertTrue(PROMPT_VERSION)

    def test_prompt_restricts_gender_pronouns_to_evidence(self) -> None:
        self.assertEqual(PROMPT_VERSION, "2026-12-28-v4")
        self.assertIn("【第三人称代词的性别】", SYSTEM_PROMPT)
        self.assertIn("不得仅凭第一人称自称", SYSTEM_PROMPT)
        self.assertIn("如少女/少年、彼女/彼", SYSTEM_PROMPT)
        self.assertIn("依据不足、资料留空或标为“未知”时", SYSTEM_PROMPT)
        self.assertIn("不要一律回避有依据的“他/她”", SYSTEM_PROMPT)
        self.assertIn("【对话、引号与说话人】", SYSTEM_PROMPT)
        self.assertIn("一对双引号只对应一名说话人的一次发言", SYSTEM_PROMPT)
        self.assertIn("【词义、惯用语与上下文】", SYSTEM_PROMPT)

    def test_user_prompt_populates_sections(self) -> None:
        prompt = build_user_prompt(
            ["彼女は振り返った。"],
            glossary_text="サンプル太郎 → サンプル太郎",
            context_before="前文の原文。",
            context_after="後文の原文。",
        )
        self.assertIn("サンプル太郎 → サンプル太郎", prompt)
        self.assertIn("前文の原文。", prompt)
        self.assertIn("後文の原文。", prompt)
        self.assertIn("【前文原文（仅作上下文参考，不是待翻译内容）】", prompt)
        self.assertIn("【后文原文（仅作上下文参考，不是待翻译内容）】", prompt)
        self.assertIn("[BLK:0]\n彼女は振り返った。", prompt)
        empty_prompt = build_user_prompt(["テスト"])
        self.assertIn("（无）", empty_prompt)
        self.assertNotIn("{{PREV_CONTEXT}}", empty_prompt)
        self.assertNotIn("{{NEXT_CONTEXT}}", empty_prompt)

    def test_glossary_loading_and_matching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "glossary.txt"
            path.write_text(
                "\n".join(
                    [
                        "# 注释",
                        "source\t中文",
                        "サンプル太郎 → サンプル太郎",
                        "サンプル＝ワード → 示例＝词语",
                        "別名 太郎\t別名太郎",
                        "<ruby>例山<rt>れいざん</rt></ruby> → 例山",
                        "无箭头行",
                    ]
                ),
                encoding="utf-8",
            )
            entries = load_glossary(path)
            self.assertEqual(len(entries), 4)
            self.assertEqual(entries[3].source, "例山")
            selected = select_glossary(
                entries,
                "サンプル＝ワードとサンプル太郎、例山が現れた。",
            )
            self.assertIn("サンプル＝ワード → 示例＝词语", selected)
            self.assertIn("サンプル太郎 → サンプル太郎", selected)
            self.assertIn("例山 → 例山", selected)
            self.assertNotIn("別名", selected)
            self.assertEqual(select_glossary(entries, "何もない本文"), "")


if __name__ == "__main__":
    unittest.main()
