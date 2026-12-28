from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from novel_translator.translation_benchmark import (
    BenchmarkError,
    evaluate_translation_benchmark,
    load_benchmark,
    load_candidate_units,
    render_report_markdown,
)


def synthetic_benchmark() -> dict:
    return {
        "schema_version": 1,
        "name": "unit-test",
        "description": "合成测试基准。",
        "cases": [
            {
                "case_id": "pronoun",
                "tags": ["pronoun", "gender"],
                "blocks": [{"block_id": 3, "text": "少女は席に戻った。"}],
                "checks": [
                    {
                        "check_id": "no-he",
                        "kind": "forbidden_regex",
                        "pattern": "(?<!其)他(?!人|们)",
                        "severity": "critical",
                        "note": "测试禁止男性代词。",
                    }
                ],
                "human_review": [
                    {"item": "主语是否仍是少女", "severity": "critical"}
                ],
            },
            {
                "case_id": "term",
                "tags": ["term"],
                "blocks": [
                    {"block_id": 5, "text": "りんごを二つ買った。"},
                    {"block_id": 6, "text": "父はその袋を受け取った。"},
                ],
                "checks": [
                    {
                        "check_id": "must-contain",
                        "kind": "required_regex",
                        "pattern": "苹果",
                        "severity": "major",
                        "note": "测试必须包含关键词。",
                    }
                ],
            },
        ],
    }


def write_json(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def write_units(path: Path, units: list[dict]) -> Path:
    path.write_text(
        "".join(json.dumps(unit, ensure_ascii=False) + "\n" for unit in units),
        encoding="utf-8",
    )
    return path


def base_units() -> list[dict]:
    return [
        {
            "schema_version": 2,
            "block_id": 3,
            "source_text": "少女は席に戻った。",
            "machine_translation": "少女回到了座位上。",
            "model": "fake-model",
            "reasoning_mode": "max",
            "prompt_version": "fake-v1",
        },
        {
            "schema_version": 2,
            "block_id": 5,
            "source_text": "りんごを二つ買った。",
            "machine_translation": "买了两个苹果。",
        },
        {
            "schema_version": 2,
            "block_id": 6,
            "source_text": "父はその袋を受け取った。",
            "machine_translation": "父亲接过了那个袋子。",
        },
    ]


class TranslationBenchmarkTests(unittest.TestCase):
    def test_benchmark_passes_with_clean_synthetic_translations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            benchmark = load_benchmark(
                write_json(root / "bench.json", synthetic_benchmark())
            )
            units_path = write_units(root / "units.jsonl", base_units())
            units, metadata = load_candidate_units(units_path)
            report = evaluate_translation_benchmark(
                benchmark,
                units,
                candidate_label="clean",
                candidate_meta=metadata,
            )
            self.assertEqual(report["summary"]["passed_cases"], 2)
            self.assertEqual(report["summary"]["failed_checks"], 0)
            self.assertEqual(report["summary"]["human_review_items"], 1)
            self.assertEqual(report["candidate"]["metadata"]["model"], "fake-model")
            text = render_report_markdown(report)
            self.assertIn("通过 2，失败 0，无效 0", text)
            self.assertIn("人工复核（尚未填写）", text)

    def test_failed_check_contains_evidence_but_not_full_translation(self) -> None:
        data = synthetic_benchmark()
        units = base_units()
        units[0]["machine_translation"] = "他回到了座位上。"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            benchmark = load_benchmark(
                write_json(root / "bench.json", data)
            )
            units_path = write_units(root / "units.jsonl", units)
            loaded, _ = load_candidate_units(units_path)
            report = evaluate_translation_benchmark(
                benchmark, loaded, candidate_label="bad"
            )
            self.assertEqual(report["summary"]["failed_cases"], 1)
            self.assertEqual(report["summary"]["critical_failures"], 1)
            case = report["cases"][0]
            self.assertEqual(case["status"], "fail")
            failed = case["checks"][0]
            self.assertEqual(failed["match_excerpt"], "他")
            self.assertEqual(failed["match_block_id"], 3)
            self.assertNotIn("他回到了座位上", render_report_markdown(report))

    def test_source_mismatch_and_missing_block_are_invalid(self) -> None:
        units = base_units()
        units[0]["source_text"] = "少女は眠った。"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            benchmark = load_benchmark(
                write_json(root / "bench.json", synthetic_benchmark())
            )
            path = write_units(root / "units.jsonl", units)
            loaded, _ = load_candidate_units(path)
            report = evaluate_translation_benchmark(
                benchmark, loaded, candidate_label="mismatch"
            )
            self.assertEqual(report["summary"]["invalid_cases"], 1)
            self.assertIn("源文与基准不一致", report["cases"][0]["invalid_reasons"][0])
            del loaded[5]
            report = evaluate_translation_benchmark(
                benchmark, loaded, candidate_label="missing"
            )
            self.assertEqual(report["summary"]["invalid_cases"], 2)
            self.assertIn("缺少 block 5", " ".join(report["cases"][1]["invalid_reasons"]))

    def test_output_directory_and_duplicate_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "book_output" / "work"
            work.mkdir(parents=True)
            write_units(work / "translation_units.jsonl", base_units())
            loaded, _ = load_candidate_units(root / "book_output")
            self.assertEqual(set(loaded), {3, 5, 6})
            duplicated = base_units() + [base_units()[0]]
            path = write_units(root / "duplicated.jsonl", duplicated)
            with self.assertRaisesRegex(BenchmarkError, "重复 block_id"):
                load_candidate_units(path)

    def test_malformed_benchmark_files_fail_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [
                ("bad-schema", {"schema_version": 2, "name": "x", "cases": []}),
                ("empty-cases", {"schema_version": 1, "name": "x", "cases": []}),
                (
                    "bad-regex",
                    {
                        "schema_version": 1,
                        "name": "x",
                        "cases": [
                            {
                                "case_id": "x",
                                "blocks": [{"block_id": 0, "text": "テスト"}],
                                "checks": [
                                    {
                                        "check_id": "bad",
                                        "kind": "required_regex",
                                        "pattern": "(",
                                    }
                                ],
                            }
                        ],
                    },
                ),
                (
                    "bad-kind",
                    {
                        "schema_version": 1,
                        "name": "x",
                        "cases": [
                            {
                                "case_id": "x",
                                "blocks": [{"block_id": 0, "text": "テスト"}],
                                "checks": [
                                    {
                                        "check_id": "bad",
                                        "kind": "unexpected",
                                        "pattern": "x",
                                    }
                                ],
                            }
                        ],
                    },
                ),
                (
                    "duplicate-block",
                    {
                        "schema_version": 1,
                        "name": "x",
                        "cases": [
                            {
                                "case_id": "x",
                                "blocks": [
                                    {"block_id": 0, "text": "テスト"},
                                    {"block_id": 0, "text": "テスト2"},
                                ],
                            }
                        ],
                    },
                ),
            ]
            for name, data in cases:
                with self.subTest(name=name):
                    path = write_json(root / f"{name}.json", data)
                    with self.assertRaises(BenchmarkError):
                        load_benchmark(path)
            with self.assertRaises(BenchmarkError):
                load_benchmark(root / "missing.json")


if __name__ == "__main__":
    unittest.main()
