"""Machine-only translation snapshot used by stage reuse.

``work/translation_units.jsonl`` records the machine translation for every
text block so a later ``--export-only`` run can re-render Markdown without
calling OCR or any API.  It is an application-owned, read-only artifact:
there is no human translation field, no import path and no override/backup
logic.  The snapshot is intentionally independent from the SQLite chunk cache
because it is ordered by document block id.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .document import Document
from .utils import atomic_write_text

TRANSLATION_UNITS_SCHEMA_VERSION = 2

REQUIRED_UNIT_FIELDS = (
    "schema_version",
    "unit_id",
    "block_id",
    "source_text",
    "machine_translation",
    "start_page",
    "end_page",
    "heading_level",
    "audit_flags",
    "model",
    "provider",
    "protocol",
    "prompt_version",
    "prompt_hash",
)
OPTIONAL_UNIT_FIELDS = (
    "reasoning_mode",
    "reasoning_budget_tokens",
)
UNIT_FIELDS = REQUIRED_UNIT_FIELDS + OPTIONAL_UNIT_FIELDS


class TranslationUnitsError(ValueError):
    """The machine translation snapshot failed validation (no partial reuse)."""


def unit_id_for(block_id: int) -> str:
    return f"block-{int(block_id):04d}"


def _unit_error(
    block_id: int | None, message: str, line: int | None = None
) -> TranslationUnitsError:
    prefix = []
    if line is not None:
        prefix.append(f"第 {line} 行")
    if block_id is not None:
        prefix.append(f"块 {block_id}")
    return TranslationUnitsError(
        (" / ".join(prefix) + "：" if prefix else "") + message
    )


def _audit_flags_by_block(summary: Any) -> dict[int, list[str]]:
    flags: dict[int, list[str]] = {}
    if summary is None:
        return flags
    for row in getattr(summary, "rows", []) or []:
        for block_number in range(int(row.block_start), int(row.block_end) + 1):
            flags[block_number - 1] = list(row.flags)
    return flags


def build_translation_units(
    document: Document,
    summary: Any | None = None,
    *,
    machine_translations: dict[int, str] | None = None,
    audit_flags: dict[int, list[str]] | None = None,
) -> list[dict[str, Any]]:
    """Build stable, serializable machine-translation records for every block."""

    machine_translations = machine_translations or {}
    flags_map = audit_flags if audit_flags is not None else _audit_flags_by_block(summary)
    units: list[dict[str, Any]] = []
    for block in document.text_blocks():
        block_id = int(block.block_id)
        machine = str(
            machine_translations.get(block_id)
            if block_id in machine_translations
            else (block.translated or "")
        )
        units.append(
            {
                "schema_version": TRANSLATION_UNITS_SCHEMA_VERSION,
                "unit_id": unit_id_for(block_id),
                "block_id": block_id,
                "source_text": block.text,
                "machine_translation": machine,
                "start_page": int(block.start_page),
                "end_page": int(block.end_page),
                "heading_level": int(block.heading_level),
                "audit_flags": list(flags_map.get(block_id, [])),
                "model": str(getattr(summary, "model", "") or ""),
                "provider": str(getattr(summary, "provider", "") or ""),
                "protocol": str(getattr(summary, "protocol", "") or ""),
                "prompt_version": str(getattr(summary, "prompt_version", "") or ""),
                "prompt_hash": str(getattr(summary, "prompt_hash", "") or ""),
                "reasoning_mode": str(
                    getattr(summary, "reasoning_mode", "") or ""
                ),
                "reasoning_budget_tokens": int(
                    getattr(summary, "reasoning_budget_tokens", 0) or 0
                ),
            }
        )
    return units


def _require_str(unit: dict[str, Any], field: str, block_id: int | None) -> None:
    if not isinstance(unit.get(field), str):
        raise _unit_error(block_id, f"字段 {field} 必须是字符串")


def validate_translation_units(
    units: Iterable[dict[str, Any]],
    expected_sources: list[str] | None = None,
    *,
    require_translated: bool = False,
) -> list[dict[str, Any]]:
    """Validate the whole snapshot in memory before any caller mutates state."""

    records = list(units)
    allowed = set(UNIT_FIELDS)
    block_ids: list[int] = []
    seen: set[int] = set()
    for position, unit in enumerate(records):
        if not isinstance(unit, dict):
            raise _unit_error(None, "每一行必须是 JSON 对象", position + 1)
        unknown = sorted(set(unit) - allowed)
        if unknown:
            raise _unit_error(
                None,
                f"包含未知字段：{', '.join(unknown)}（只接受机器译文快照，不再导入人工译文）",
                position + 1,
            )
        missing = [field for field in REQUIRED_UNIT_FIELDS if field not in unit]
        if missing:
            raise _unit_error(None, f"缺少字段：{', '.join(missing)}", position + 1)
        if (
            isinstance(unit.get("schema_version"), bool)
            or unit.get("schema_version") != TRANSLATION_UNITS_SCHEMA_VERSION
        ):
            raise _unit_error(
                None,
                f"schema_version 必须为 {TRANSLATION_UNITS_SCHEMA_VERSION}"
                f"（实际为 {unit.get('schema_version')!r}）",
                position + 1,
            )
        block_id = unit.get("block_id")
        if isinstance(block_id, bool) or not isinstance(block_id, int):
            raise _unit_error(None, "block_id 必须是整数", position + 1)
        if block_id in seen:
            raise _unit_error(block_id, "block_id 重复", position + 1)
        seen.add(block_id)
        block_ids.append(block_id)
        for field in (
            "unit_id",
            "source_text",
            "machine_translation",
            "model",
            "provider",
            "protocol",
            "prompt_version",
            "prompt_hash",
        ):
            _require_str(unit, field, block_id)
        if unit["unit_id"] != unit_id_for(block_id):
            raise _unit_error(block_id, "unit_id 与 block_id 不匹配", position + 1)
        if not unit["source_text"].strip():
            raise _unit_error(block_id, "source_text 不能为空", position + 1)
        for field in ("start_page", "end_page", "heading_level"):
            value = unit.get(field)
            if isinstance(value, bool) or not isinstance(value, int):
                raise _unit_error(block_id, f"字段 {field} 必须是整数", position + 1)
        if unit["start_page"] < 0 or unit["end_page"] < unit["start_page"]:
            raise _unit_error(block_id, "页码范围无效", position + 1)
        if unit["heading_level"] < 0:
            raise _unit_error(block_id, "heading_level 不能为负数", position + 1)
        flags = unit.get("audit_flags")
        if not isinstance(flags, list) or not all(
            isinstance(flag, str) for flag in flags
        ):
            raise _unit_error(block_id, "audit_flags 必须是字符串数组", position + 1)
        if "reasoning_mode" in unit and not isinstance(unit["reasoning_mode"], str):
            raise _unit_error(block_id, "字段 reasoning_mode 必须是字符串", position + 1)
        if "reasoning_budget_tokens" in unit:
            budget = unit["reasoning_budget_tokens"]
            if isinstance(budget, bool) or not isinstance(budget, int) or budget < 0:
                raise _unit_error(
                    block_id,
                    "字段 reasoning_budget_tokens 必须是非负整数",
                    position + 1,
                )
        if require_translated and not unit["machine_translation"].strip():
            raise _unit_error(block_id, "机器译文为空", position + 1)

    expected_ids = list(range(len(records)))
    if block_ids != expected_ids:
        missing = [value for value in expected_ids if value not in seen]
        extra = [value for value in block_ids if value not in expected_ids]
        if missing:
            raise _unit_error(None, f"缺少 block_id：{missing}（不能静默丢段）")
        if extra:
            raise _unit_error(None, f"存在越界/多余 block_id：{extra}")
        raise _unit_error(None, "block_id 必须严格按 0..n-1 顺序排列")
    if expected_sources is not None:
        if len(records) != len(expected_sources):
            raise _unit_error(
                None,
                f"机器译文快照包含 {len(records)} 段，当前正文为 {len(expected_sources)} 段，数量不一致",
            )
        for unit, source in zip(records, expected_sources):
            if unit["source_text"] != source:
                raise _unit_error(
                    unit["block_id"],
                    "source_text 与当前 OCR/段落重建结果不一致，拒绝套用到不同原文",
                )
    return records


def load_translation_units(path: str | Path) -> list[dict[str, Any]]:
    file_path = Path(path)
    try:
        lines = file_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError as exc:
        raise TranslationUnitsError(
            f"无法读取机器译文快照 {file_path}：{exc}"
        ) from exc
    records: list[dict[str, Any]] = []
    for line_number, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise _unit_error(None, f"不是合法 JSON：{exc.msg}", line_number) from exc
        if not isinstance(item, dict):
            raise _unit_error(None, "每一行必须是 JSON 对象", line_number)
        records.append(item)
    return validate_translation_units(records)


def write_translation_units(
    path: str | Path,
    units: Iterable[dict[str, Any]],
) -> Path:
    records = validate_translation_units(units)
    text = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        for record in records
    )
    target = Path(path)
    atomic_write_text(target, text)
    return target


def document_sources(document: Document) -> list[str]:
    return [block.text for block in document.text_blocks()]
