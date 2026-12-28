"""Run the offline frozen-case translation benchmark on saved snapshots.

Example:
    python scripts/translation_benchmark.py \
        --benchmark private-benchmark.json \
        --candidate old5=path/to/output_with_suffix \
        --candidate new=path/to/new_output

No API is called.  Real novel cases must stay outside version control.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from novel_translator.translation_benchmark import (  # noqa: E402
    BenchmarkError,
    evaluate_translation_benchmark,
    load_benchmark,
    load_candidate_units,
    render_report_markdown,
)


def _candidate(value: str) -> tuple[str, str]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("候选格式应为 LABEL=PATH")
    label, path = value.split("=", 1)
    label = label.strip()
    path = path.strip()
    if not label or not path:
        raise argparse.ArgumentTypeError("候选格式应为 LABEL=PATH")
    return label, path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", required=True, help="私有 JSON 评测基准")
    parser.add_argument(
        "--candidate",
        action="append",
        required=True,
        type=_candidate,
        metavar="LABEL=PATH",
        help="可重复；PATH 为输出目录或 work/translation_units.jsonl",
    )
    parser.add_argument("--json-report", help="可选：将完整 JSON 报告写到该路径")
    args = parser.parse_args()
    try:
        benchmark = load_benchmark(args.benchmark)
        reports: list[dict] = []
        for label, path in args.candidate:
            units, metadata = load_candidate_units(path)
            report = evaluate_translation_benchmark(
                benchmark,
                units,
                candidate_label=label,
                candidate_path=str(Path(path).resolve()),
                candidate_meta=metadata,
            )
            reports.append(report)
            print(render_report_markdown(report))
    except BenchmarkError as exc:
        print(f"评测失败：{exc}", file=sys.stderr)
        return 2
    if args.json_report:
        target = Path(args.json_report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "benchmark_path": str(Path(args.benchmark).resolve()),
                    "reports": reports,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
