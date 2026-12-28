"""Offline evaluation against a frozen translation regression benchmark.

The benchmark is a private, human-curated JSON file.  It stores a small set
of source blocks, deterministic constraints ("required"/"forbidden" regular
expressions) and human-review items.  The runner deliberately does not call
any model: it compares already-produced translation snapshots so a future
model can be evaluated under the same source, prompt and check conditions.

Only synthetic examples belong in the repository.  Real novel excerpts stay
in a private directory outside version control.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audit import audit_blocks

BENCHMARK_SCHEMA_VERSION = 1
UNIT_SCHEMA_VERSION = 2
CHECK_KINDS = ("required_regex", "forbidden_regex")
SEVERITIES = ("critical", "major", "minor")


class BenchmarkError(ValueError):
    """A benchmark or candidate snapshot is malformed."""


@dataclass(frozen=True)
class BenchmarkBlock:
    block_id: int
    text: str

    @property
    def sha256(self) -> str:
        return sha256_text(self.text)


@dataclass(frozen=True)
class BenchmarkCheck:
    check_id: str
    kind: str
    pattern: re.Pattern[str]
    severity: str
    note: str


@dataclass(frozen=True)
class HumanReviewItem:
    item: str
    severity: str
    guidance: str


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    blocks: tuple[BenchmarkBlock, ...]
    checks: tuple[BenchmarkCheck, ...]
    tags: tuple[str, ...]
    human_review: tuple[HumanReviewItem, ...]


@dataclass(frozen=True)
class Benchmark:
    name: str
    description: str
    cases: tuple[BenchmarkCase, ...]
    path: str

    @property
    def block_count(self) -> int:
        return sum(len(case.blocks) for case in self.cases)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_string(value: object, where: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise BenchmarkError(f"{where} 必须是字符串")
    if not allow_empty and not value.strip():
        raise BenchmarkError(f"{where} 不能为空")
    return value.strip()


def _string_list(value: object, where: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise BenchmarkError(f"{where} 必须是字符串数组")
    result: list[str] = []
    for item in value:
        item = item.strip()
        if item and item not in result:
            result.append(item)
    return tuple(result)


def _parse_block(raw: object, where: str) -> BenchmarkBlock:
    if not isinstance(raw, dict):
        raise BenchmarkError(f"{where} 必须是对象")
    allowed = {"block_id", "text"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise BenchmarkError(f"{where} 包含未知字段：{', '.join(unknown)}")
    block_id = raw.get("block_id")
    if isinstance(block_id, bool) or not isinstance(block_id, int) or block_id < 0:
        raise BenchmarkError(f"{where}.block_id 必须是非负整数")
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        raise BenchmarkError(f"{where}.text 必须是非空字符串")
    return BenchmarkBlock(block_id=block_id, text=text)


def _parse_check(raw: object, where: str) -> BenchmarkCheck:
    if not isinstance(raw, dict):
        raise BenchmarkError(f"{where} 必须是对象")
    allowed = {"check_id", "kind", "pattern", "severity", "note"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise BenchmarkError(f"{where} 包含未知字段：{', '.join(unknown)}")
    check_id = _require_string(raw.get("check_id"), f"{where}.check_id")
    kind = _require_string(raw.get("kind"), f"{where}.kind")
    if kind not in CHECK_KINDS:
        raise BenchmarkError(f"{where}.kind 只支持：{', '.join(CHECK_KINDS)}")
    pattern_text = _require_string(raw.get("pattern"), f"{where}.pattern")
    try:
        pattern = re.compile(pattern_text)
    except re.error as exc:
        raise BenchmarkError(f"{where}.pattern 不是合法正则：{exc}") from exc
    severity = _require_string(
        raw.get("severity", "critical"), f"{where}.severity"
    )
    if severity not in SEVERITIES:
        raise BenchmarkError(f"{where}.severity 只支持：{', '.join(SEVERITIES)}")
    note = raw.get("note", "")
    if not isinstance(note, str):
        raise BenchmarkError(f"{where}.note 必须是字符串")
    return BenchmarkCheck(
        check_id=check_id,
        kind=kind,
        pattern=pattern,
        severity=severity,
        note=note.strip(),
    )


def _parse_human_review(raw: object, where: str) -> HumanReviewItem:
    if isinstance(raw, str):
        raw = {"item": raw}
    if not isinstance(raw, dict):
        raise BenchmarkError(f"{where} 必须是字符串或对象")
    allowed = {"item", "severity", "guidance"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise BenchmarkError(f"{where} 包含未知字段：{', '.join(unknown)}")
    item = _require_string(raw.get("item"), f"{where}.item")
    severity = _require_string(
        raw.get("severity", "critical"), f"{where}.severity"
    )
    if severity not in SEVERITIES:
        raise BenchmarkError(f"{where}.severity 只支持：{', '.join(SEVERITIES)}")
    guidance = raw.get("guidance", "")
    if not isinstance(guidance, str):
        raise BenchmarkError(f"{where}.guidance 必须是字符串")
    return HumanReviewItem(item=item, severity=severity, guidance=guidance.strip())


def _parse_case(raw: object, where: str) -> BenchmarkCase:
    if not isinstance(raw, dict):
        raise BenchmarkError(f"{where} 必须是对象")
    allowed = {"case_id", "blocks", "checks", "tags", "human_review"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise BenchmarkError(f"{where} 包含未知字段：{', '.join(unknown)}")
    case_id = _require_string(raw.get("case_id"), f"{where}.case_id")
    raw_blocks = raw.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise BenchmarkError(f"{where}.blocks 必须是非空数组")
    blocks = tuple(
        _parse_block(item, f"{where}.blocks[{index}]")
        for index, item in enumerate(raw_blocks)
    )
    block_ids = [block.block_id for block in blocks]
    if len(block_ids) != len(set(block_ids)):
        raise BenchmarkError(f"{where}.blocks 存在重复 block_id")
    raw_checks = raw.get("checks", [])
    if not isinstance(raw_checks, list):
        raise BenchmarkError(f"{where}.checks 必须是数组")
    checks = tuple(
        _parse_check(item, f"{where}.checks[{index}]")
        for index, item in enumerate(raw_checks)
    )
    check_ids = [check.check_id for check in checks]
    if len(check_ids) != len(set(check_ids)):
        raise BenchmarkError(f"{where}.checks 存在重复 check_id")
    raw_human = raw.get("human_review", [])
    if not isinstance(raw_human, list):
        raise BenchmarkError(f"{where}.human_review 必须是数组")
    human = tuple(
        _parse_human_review(item, f"{where}.human_review[{index}]")
        for index, item in enumerate(raw_human)
    )
    return BenchmarkCase(
        case_id=case_id,
        blocks=blocks,
        checks=checks,
        tags=_string_list(raw.get("tags"), f"{where}.tags"),
        human_review=human,
    )


def load_benchmark(path: str | Path) -> Benchmark:
    """Load and validate a versioned benchmark JSON file."""

    file_path = Path(path)
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BenchmarkError(f"无法读取评测基准 {file_path}：{exc}") from exc
    if not isinstance(raw, dict):
        raise BenchmarkError("评测基准顶层必须是 JSON 对象")
    allowed = {"schema_version", "name", "description", "cases"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise BenchmarkError(f"评测基准包含未知字段：{', '.join(unknown)}")
    if raw.get("schema_version") != BENCHMARK_SCHEMA_VERSION:
        raise BenchmarkError(
            f"评测基准 schema_version 必须为 {BENCHMARK_SCHEMA_VERSION}"
        )
    name = _require_string(raw.get("name"), "name")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise BenchmarkError("description 必须是字符串")
    raw_cases = raw.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise BenchmarkError("cases 必须是非空数组")
    cases = tuple(
        _parse_case(item, f"cases[{index}]")
        for index, item in enumerate(raw_cases)
    )
    case_ids = [case.case_id for case in cases]
    if len(case_ids) != len(set(case_ids)):
        raise BenchmarkError("cases 存在重复 case_id")
    return Benchmark(
        name=name,
        description=description.strip(),
        cases=cases,
        path=str(file_path),
    )


def load_candidate_units(path: str | Path) -> tuple[dict[int, dict[str, Any]], dict[str, str]]:
    """Load a ``translation_units.jsonl`` snapshot (or its output directory)."""

    file_path = Path(path)
    if file_path.is_dir():
        file_path = file_path / "work" / "translation_units.jsonl"
    try:
        lines = file_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise BenchmarkError(f"无法读取候选译文快照 {file_path}：{exc}") from exc
    units: dict[int, dict[str, Any]] = {}
    metadata: dict[str, str] = {}
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            unit = json.loads(line)
        except json.JSONDecodeError as exc:
            raise BenchmarkError(
                f"候选译文快照第 {line_number} 行不是合法 JSON：{exc.msg}"
            ) from exc
        if not isinstance(unit, dict):
            raise BenchmarkError(f"候选译文快照第 {line_number} 行必须是对象")
        block_id = unit.get("block_id")
        source = unit.get("source_text")
        translation = unit.get("machine_translation")
        if isinstance(block_id, bool) or not isinstance(block_id, int) or block_id < 0:
            raise BenchmarkError(
                f"候选译文快照第 {line_number} 行 block_id 必须是非负整数"
            )
        if not isinstance(source, str) or not isinstance(translation, str):
            raise BenchmarkError(
                f"候选译文快照第 {line_number} 行缺少 source_text/machine_translation"
            )
        if block_id in units:
            raise BenchmarkError(f"候选译文快照存在重复 block_id：{block_id}")
        units[block_id] = {
            "source_text": source,
            "machine_translation": translation,
        }
        for key in (
            "schema_version",
            "model",
            "provider",
            "protocol",
            "prompt_version",
            "prompt_hash",
            "reasoning_mode",
        ):
            value = unit.get(key)
            if key not in metadata and value not in (None, ""):
                metadata[key] = str(value)
    if not units:
        raise BenchmarkError(f"候选译文快照为空：{file_path}")
    return units, metadata


def _check_result(
    check: BenchmarkCheck,
    blocks: tuple[BenchmarkBlock, ...],
    translations: list[str],
) -> dict[str, Any]:
    """A required regex passes if any block matches; forbidden means none do."""

    match_block_id: int | None = None
    excerpt = ""
    matched = False
    for block, translation in zip(blocks, translations):
        match = check.pattern.search(translation)
        if match is None:
            continue
        matched = True
        match_block_id = block.block_id
        excerpt = match.group(0)[:120]
        break
    passed = matched if check.kind == "required_regex" else not matched
    return {
        "check_id": check.check_id,
        "kind": check.kind,
        "severity": check.severity,
        "status": "pass" if passed else "fail",
        "note": check.note,
        "match_block_id": match_block_id,
        "match_excerpt": excerpt,
    }


def evaluate_translation_benchmark(
    benchmark: Benchmark,
    units: dict[int, dict[str, Any]],
    *,
    candidate_label: str,
    candidate_path: str = "",
    candidate_meta: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Evaluate already-produced block translations against a loaded benchmark."""

    case_reports: list[dict[str, Any]] = []
    summary = {
        "cases": len(benchmark.cases),
        "valid_cases": 0,
        "passed_cases": 0,
        "failed_cases": 0,
        "invalid_cases": 0,
        "checks": 0,
        "failed_checks": 0,
        "critical_failures": 0,
        "human_review_items": 0,
    }
    tag_summary: dict[str, dict[str, int]] = {}
    for case in benchmark.cases:
        invalid_reasons: list[str] = []
        sources: list[str] = []
        translations: list[str] = []
        for block in case.blocks:
            unit = units.get(block.block_id)
            if unit is None:
                invalid_reasons.append(f"缺少 block {block.block_id}")
                continue
            if sha256_text(str(unit["source_text"])) != block.sha256:
                invalid_reasons.append(f"block {block.block_id} 的源文与基准不一致")
                continue
            sources.append(block.text)
            translations.append(str(unit["machine_translation"]))
        case_report: dict[str, Any] = {
            "case_id": case.case_id,
            "tags": list(case.tags),
            "status": "invalid",
            "invalid_reasons": invalid_reasons,
            "checks": [],
            "human_review": [
                {
                    "item": item.item,
                    "severity": item.severity,
                    "guidance": item.guidance,
                    "status": "pending",
                }
                for item in case.human_review
            ],
        }
        if not invalid_reasons:
            summary["valid_cases"] += 1
            check_results = [
                _check_result(check, case.blocks, translations)
                for check in case.checks
            ]
            failed = [item for item in check_results if item["status"] == "fail"]
            audit = audit_blocks(sources, translations)
            passed = not failed
            case_report.update(
                {
                    "status": "pass" if passed else "fail",
                    "checks": check_results,
                    "audit": {
                        "passed": audit.passed,
                        "flags": list(audit.flags),
                    },
                }
            )
            summary["checks"] += len(check_results)
            summary["failed_checks"] += len(failed)
            summary["critical_failures"] += sum(
                1 for item in failed if item["severity"] == "critical"
            )
            if passed:
                summary["passed_cases"] += 1
            else:
                summary["failed_cases"] += 1
        else:
            summary["invalid_cases"] += 1
        summary["human_review_items"] += len(case.human_review)
        for tag in case.tags:
            entry = tag_summary.setdefault(
                tag, {"cases": 0, "valid": 0, "passed": 0, "failed": 0, "invalid": 0}
            )
            entry["cases"] += 1
            if case_report["status"] == "invalid":
                entry["invalid"] += 1
            else:
                entry["valid"] += 1
                if case_report["status"] == "pass":
                    entry["passed"] += 1
                else:
                    entry["failed"] += 1
        case_reports.append(case_report)
    return {
        "schema_version": 1,
        "benchmark": {
            "name": benchmark.name,
            "description": benchmark.description,
            "cases": len(benchmark.cases),
            "blocks": benchmark.block_count,
            "path": benchmark.path,
        },
        "candidate": {
            "label": candidate_label,
            "path": candidate_path,
            "metadata": dict(candidate_meta or {}),
        },
        "summary": summary,
        "tags": tag_summary,
        "cases": case_reports,
    }


def render_report_markdown(report: dict[str, Any]) -> str:
    """Render a compact text report without copying full novel translations."""

    summary = report["summary"]
    benchmark = report["benchmark"]
    candidate = report["candidate"]
    lines = [
        f"# 固定样本翻译评测：{benchmark['name']}",
        "",
        f"- 候选：{candidate['label']}",
        f"- 用例/源块：{benchmark['cases']} / {benchmark['blocks']}",
        (
            "- 结果：通过 {passed}，失败 {failed}，无效 {invalid}；"
            "硬约束失败 {check_failed}（critical {critical}）"
        ).format(
            passed=summary["passed_cases"],
            failed=summary["failed_cases"],
            invalid=summary["invalid_cases"],
            check_failed=summary["failed_checks"],
            critical=summary["critical_failures"],
        ),
        (
            f"- 人工复核项：{summary['human_review_items']}（本工具不自动判定；"
            "真实语义/代词/关系必须按盲评清单人工确认）"
        ),
        "",
    ]
    metadata = candidate.get("metadata") or {}
    if metadata:
        lines.append(
            "- 快照元数据："
            + "，".join(f"{key}={value}" for key, value in metadata.items())
        )
        lines.append("")
    for case in report["cases"]:
        lines.append(f"## {case['case_id']} — {case['status']}")
        if case.get("tags"):
            lines.append("标签：" + "、".join(case["tags"]))
        if case.get("invalid_reasons"):
            lines.append("无效原因：" + "；".join(case["invalid_reasons"]))
        audit = case.get("audit")
        if audit is not None:
            lines.append("基础审计：" + ("通过" if audit["passed"] else "，".join(audit["flags"])))
        for check in case["checks"]:
            if check["status"] == "fail":
                excerpt = (
                    f"（block {check['match_block_id']}，命中“{check['match_excerpt']}”）"
                    if check["match_block_id"] is not None
                    else ""
                )
                lines.append(
                    f"- 未通过 {check['check_id']} [{check['severity']}] "
                    f"{check['kind']}：{check['note']}{excerpt}"
                )
        if case["human_review"]:
            lines.append("人工复核（尚未填写）：")
            for item in case["human_review"]:
                guidance = f"：{item['guidance']}" if item["guidance"] else ""
                lines.append(
                    f"- [ ] {item['item']}（{item['severity']}）{guidance}"
                )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
