from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.cli import main as cli_main
from novel_translator.config import AppConfig, save_config
from novel_translator.document import TextBlock
from novel_translator.glossary import (
    GlossaryEntry,
    GlossaryError,
    load_glossary,
    merge_glossaries,
    save_glossary,
    select_glossary,
)
from novel_translator.glossary_candidates import (
    apply_candidate_approvals,
    load_glossary_candidates,
    merge_candidates,
    parse_candidate_response,
    write_glossary_candidates,
)
from novel_translator.pipeline import run_pipeline
from tests.support import (
    FakeOcrEngine,
    FakeTranslationClient,
    default_test_config,
    make_book_images,
    page_lines_for_book,
)


def make_candidates() -> list[dict]:
    blocks = [
        TextBlock(text="アリスは森で出会った少女だ。", block_id=0, start_page=2, end_page=2),
        TextBlock(text="ボブはアリスのことを知っていた。", block_id=1, start_page=2, end_page=2),
    ]
    raw = json.dumps(
        {
            "new_terms": [
                {
                    "source": "アリス",
                    "suggested_target": "爱丽丝",
                    "aliases": ["アリスちゃん"],
                    "category": "Person",
                    "notes": "女主角",
                    "confidence": 0.9,
                },
                {
                    "source": "ボブ",
                    "suggested_target": "鲍勃",
                    "aliases": [],
                    "category": "Person",
                    "notes": "",
                    "confidence": 0.8,
                },
                {
                    "source": "存在しない",
                    "suggested_target": "不存在",
                    "category": "Person",
                    "confidence": 0.5,
                },
                {
                    "source": "アリス",
                    "suggested_target": "爱丽丝",
                    "category": "Person",
                    "confidence": 0.8,
                },
            ]
        },
        ensure_ascii=False,
    )
    candidates, _warnings = parse_candidate_response(raw, blocks=blocks)
    return candidates


class GlossarySchemaTests(unittest.TestCase):
    def test_legacy_text_and_extended_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy.txt"
            legacy.write_text("サンプル太郎 → サンプル太郎\n別名 太郎\t別名太郎\n", encoding="utf-8")
            old_entries = load_glossary(legacy)
            self.assertEqual([entry.source for entry in old_entries], ["サンプル太郎", "別名 太郎"])
            self.assertEqual(select_glossary(old_entries, "サンプル太郎が来た。"), "サンプル太郎 → サンプル太郎")

            structured = [
                GlossaryEntry(
                    source="アリス",
                    target="爱丽丝",
                    aliases=("アリスちゃん",),
                    category="Person",
                    notes="女主角",
                    locked=True,
                )
            ]
            json_path = root / "terms.json"
            save_glossary(json_path, structured)
            loaded = load_glossary(json_path)
            self.assertEqual(loaded, structured)
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 1)
            self.assertTrue(payload["entries"][0]["locked"])
            self.assertIn("アリスちゃん", payload["entries"][0]["aliases"])
            selected = select_glossary(loaded, "アリスちゃんが笑った。")
            self.assertIn("アリス → 爱丽丝", selected)
            self.assertIn("别名：アリスちゃん", selected)
            self.assertIn("分类：Person", selected)
            self.assertIn("备注：女主角", selected)
            self.assertEqual(select_glossary(loaded, "何もない本文"), "")

            with self.assertRaises(GlossaryError):
                save_glossary(root / "extended.txt", structured)
            bad = root / "bad.json"
            bad.write_text('{"schema_version": 99, "entries": []}', encoding="utf-8")
            with self.assertRaises(GlossaryError):
                load_glossary(bad)

    def test_series_merge_respects_locked_and_book_override(self) -> None:
        series = [
            GlossaryEntry("アリス", "爱丽丝", locked=True),
            GlossaryEntry("ボブ", "旧译名"),
            GlossaryEntry("王都", "王都"),
        ]
        book = [
            GlossaryEntry("アリス", "艾莉丝"),
            GlossaryEntry("ボブ", "鲍勃"),
            GlossaryEntry("新語", "新词"),
        ]
        merged = merge_glossaries(series, book)
        by_source = {entry.source: entry for entry in merged}
        self.assertEqual(by_source["アリス"].target, "爱丽丝")
        self.assertEqual(by_source["ボブ"].target, "鲍勃")
        self.assertEqual(by_source["新語"].target, "新词")
        self.assertEqual(len(merged), 4)


class CandidateParsingAndApprovalTests(unittest.TestCase):
    def test_parser_keeps_only_valid_grounded_unique_candidates(self) -> None:
        candidates = make_candidates()
        self.assertEqual([item["source"] for item in candidates], ["アリス", "ボブ"])
        alice = candidates[0]
        self.assertEqual(alice["suggested_target"], "爱丽丝")
        self.assertEqual(alice["category"], "Person")
        self.assertEqual(alice["block_id"], 0)
        self.assertEqual(alice["start_page"], 2)
        self.assertEqual(alice["status"], "pending")
        self.assertIn("アリス", alice["context"])
        self.assertTrue(alice["candidate_id"].startswith("term-"))

        bad, warnings = parse_candidate_response(
            "```json\n{\"new_terms\": [{\"source\": \"アリス\"}]}\n```",
            blocks=[TextBlock(text="アリス", block_id=0, start_page=1, end_page=1)],
        )
        self.assertEqual(bad, [])
        self.assertTrue(warnings)
        missing, warnings = parse_candidate_response("not json", blocks=[])
        self.assertEqual(missing, [])
        self.assertTrue(warnings)

    def test_merge_never_resurrects_rejected_status(self) -> None:
        candidates = make_candidates()
        first = dict(candidates[0], status="rejected")
        merged = merge_candidates([first], candidates)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["status"], "rejected")

    def test_explicit_approval_protects_locked_and_existing_entries(self) -> None:
        candidates = make_candidates()
        existing = [
            GlossaryEntry("アリス", "旧爱丽丝", locked=True),
            GlossaryEntry("ボブ", "既有鲍勃"),
        ]
        entries, updated, counts = apply_candidate_approvals(existing, candidates)
        self.assertEqual(counts, {"approved": 0, "already_exists": 1, "locked_conflict": 1})
        self.assertEqual(entries, existing)
        self.assertEqual(updated[0]["status"], "locked_conflict")
        self.assertEqual(updated[1]["status"], "already_exists")

        only_alice = {candidates[0]["candidate_id"]}
        entries2, updated2, counts2 = apply_candidate_approvals(
            [GlossaryEntry("ボブ", "既有鲍勃")],
            candidates,
            approved_ids=only_alice,
        )
        self.assertEqual(counts2["approved"], 1)
        self.assertEqual(entries2[-1].source, "アリス")
        self.assertEqual(updated2[0]["status"], "approved")
        self.assertEqual(updated2[1]["status"], "pending")

    def test_write_read_candidates_and_cli_approval(self) -> None:
        candidates = make_candidates()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate_path = root / "glossary_candidates.jsonl"
            write_glossary_candidates(candidate_path, candidates)
            self.assertEqual(load_glossary_candidates(candidate_path), candidates)
            target = root / "terms.json"
            save_glossary(
                target,
                [GlossaryEntry("アリス", "锁定的爱丽丝", locked=True)],
            )
            config_path = root / "config.json"
            save_config(AppConfig(), config_path)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli_main(
                    [
                        "--config",
                        str(config_path),
                        "--apply-glossary-candidates",
                        str(candidate_path),
                        "--glossary",
                        str(target),
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["approved"], 1)
            self.assertEqual(payload["locked_conflict"], 1)
            loaded = load_glossary(target)
            self.assertEqual({entry.source: entry.target for entry in loaded}["アリス"], "锁定的爱丽丝")
            self.assertEqual({entry.source: entry.target for entry in loaded}["ボブ"], "鲍勃")
            statuses = {item["source"]: item["status"] for item in load_glossary_candidates(candidate_path)}
            self.assertEqual(statuses, {"アリス": "locked_conflict", "ボブ": "approved"})

            before_target = target.read_text(encoding="utf-8")
            missing = root / "typo_candidates.jsonl"
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                bad_code = cli_main(
                    [
                        "--config",
                        str(config_path),
                        "--apply-glossary-candidates",
                        str(missing),
                        "--glossary",
                        str(target),
                    ]
                )
            self.assertEqual(bad_code, 1)
            self.assertIn("不存在", err.getvalue())
            self.assertFalse(missing.exists())
            self.assertEqual(target.read_text(encoding="utf-8"), before_target)


class CandidatePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input_dir = self.root / "book"
        self.output_dir = self.root / "out"
        make_book_images(self.input_dir)
        self.config = default_test_config()

    def test_extraction_is_opt_in_and_never_touches_formal_glossary(self) -> None:
        class CandidateClient(FakeTranslationClient):
            def complete(self, system_prompt, user_prompt, history=None):
                if "术语审校助手" in system_prompt:
                    self.calls += 1
                    self.history_calls.append(list(history or []))
                    return json.dumps(
                        {
                            "new_terms": [
                                {
                                    "source": "彼女",
                                    "suggested_target": "她",
                                    "category": "Other",
                                    "confidence": 0.4,
                                }
                            ]
                        },
                        ensure_ascii=False,
                    )
                return super().complete(system_prompt, user_prompt, history)

        formal_path = self.root / "terms.json"
        save_glossary(
            formal_path,
            [GlossaryEntry("彼女", "【锁定的正式译名】", locked=True)],
        )
        before = formal_path.read_text(encoding="utf-8")
        self.config.translation.glossary_path = str(formal_path)
        client_off = CandidateClient()
        run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=client_off,
            ocr_engine_factory=lambda _cfg: FakeOcrEngine(page_lines_for_book()),
        )
        self.assertEqual(client_off.calls, 1)
        self.assertFalse(
            (self.output_dir / "work" / "glossary_candidates.jsonl").exists()
        )
        self.assertEqual(formal_path.read_text(encoding="utf-8"), before)

        self.config.translation.extract_glossary = True
        client_on = CandidateClient()
        result = run_pipeline(
            self.input_dir,
            self.output_dir,
            self.config,
            client=client_on,
        )
        # Translation was a cache hit, so the only call is the opt-in
        # candidate extraction request.
        self.assertEqual(client_on.calls, 1)
        self.assertEqual(formal_path.read_text(encoding="utf-8"), before)
        candidate_path = self.output_dir / "work" / "glossary_candidates.jsonl"
        candidates = load_glossary_candidates(candidate_path)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["source"], "彼女")
        self.assertEqual(candidates[0]["status"], "pending")
        summary = json.loads(
            (self.output_dir / "work" / "reports" / "run_summary.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(summary["glossary"]["new_candidates"], 1)
        self.assertTrue(summary["glossary"]["extract_enabled"])
        self.assertGreater(result.api_calls, 0)


if __name__ == "__main__":
    unittest.main()
