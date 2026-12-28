"""Optional glossary candidate extraction and explicit approval.

Candidates are written to ``work/glossary_candidates.jsonl`` and never modify
the approved glossary automatically.  Approval is a separate, explicit action
and still refuses to overwrite existing or locked entries.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable

from .document import TextBlock
from .errors import PipelineCancelled
from .glossary import GlossaryEntry
from .utils import atomic_write_text

CANDIDATE_SCHEMA_VERSION = 1
CATEGORIES = {
    "Person",
    "Location",
    "Organization",
    "Item",
    "Skill",
    "Creature",
    "Other",
}
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "glossary_extraction_zh.json"
MAX_EXTRACTION_CHARS = 2200
MAX_EXTRACTION_BLOCKS = 32

CANDIDATE_FIELDS = (
    "schema_version",
    "candidate_id",
    "source",
    "suggested_target",
    "aliases",
    "category",
    "notes",
    "confidence",
    "start_page",
    "end_page",
    "block_id",
    "context",
    "status",
    "model",
    "provider",
    "protocol",
)

_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", flags=re.S)


class GlossaryCandidateError(ValueError):
    pass


def _load_extraction_prompt() -> tuple[str, str, str]:
    try:
        payload = json.loads(PROMPT_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GlossaryCandidateError(f"无法读取术语候选提取提示词：{exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise GlossaryCandidateError("术语候选提取提示词格式错误或 schema_version 不匹配")
    system = payload.get("system_prompt")
    user = payload.get("user_template")
    version = payload.get("version")
    if not all(isinstance(value, str) and value.strip() for value in (system, user, version)):
        raise GlossaryCandidateError("术语候选提取提示词缺少必填字段")
    if "{{BLOCKS}}" not in user:
        raise GlossaryCandidateError("术语候选提取提示词缺少 {{BLOCKS}} 占位符")
    return version.strip(), system, user


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _strip_code_fence(raw: str) -> str:
    text = raw.strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _candidate_id(source: str, target: str) -> str:
    digest = hashlib.sha256(
        (source.casefold().strip() + "|" + target.casefold().strip()).encode("utf-8")
    ).hexdigest()
    return "term-" + digest[:16]


def _context_for(block: TextBlock, source: str) -> str:
    compact = _compact(block.text)
    needle = _compact(source)
    position = compact.find(needle)
    if position < 0:
        return compact[:160]
    start = max(0, position - 50)
    end = min(len(compact), position + len(needle) + 70)
    return compact[start:end]


def _iter_chunks(blocks: list[TextBlock]) -> list[list[TextBlock]]:
    chunks: list[list[TextBlock]] = []
    current: list[TextBlock] = []
    chars = 0
    for block in blocks:
        size = len(block.text)
        if current and (
            chars + size > MAX_EXTRACTION_CHARS or len(current) >= MAX_EXTRACTION_BLOCKS
        ):
            chunks.append(current)
            current = []
            chars = 0
        current.append(block)
        chars += size
    if current:
        chunks.append(current)
    return chunks


def _prompt_for_blocks(template: str, blocks: list[TextBlock]) -> str:
    rendered = "\n".join(
        f"[BLK:{index}]\n{block.text.strip()}"
        for index, block in enumerate(blocks)
    )
    return template.replace("{{BLOCKS}}", rendered)


def parse_candidate_response(
    raw: str,
    *,
    blocks: list[TextBlock],
    model: str = "",
    provider: str = "",
    protocol: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse a model JSON response; returns (valid candidates, warnings)."""

    warnings: list[str] = []
    try:
        payload = json.loads(_strip_code_fence(raw))
    except json.JSONDecodeError as exc:
        return [], [f"候选提取响应不是合法 JSON：{exc.msg}"]
    if not isinstance(payload, dict) or not isinstance(payload.get("new_terms"), list):
        return [], ["候选提取响应缺少 new_terms 数组"]
    combined = "\n".join(block.text for block in blocks)
    compact_combined = _compact(combined)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(payload["new_terms"]):
        if not isinstance(item, dict):
            warnings.append(f"new_terms[{index}] 不是对象，已跳过")
            continue
        source = str(item.get("source", "") or "").strip()
        target = str(item.get("suggested_target", "") or "").strip()
        if not source or not target:
            warnings.append(f"new_terms[{index}] 缺少 source 或 suggested_target，已跳过")
            continue
        if len(source) > 80 or len(target) > 160:
            warnings.append(f"new_terms[{index}] 名称过长，已跳过")
            continue
        if not source or _compact(source) not in compact_combined:
            warnings.append(f"new_terms[{index}] 的 source 未出现在源文中，已跳过")
            continue
        matched_block = next(
            (block for block in blocks if _compact(source) in _compact(block.text)),
            None,
        )
        if matched_block is None:
            continue
        raw_aliases = item.get("aliases") or []
        aliases: list[str] = []
        if isinstance(raw_aliases, list):
            for alias in raw_aliases:
                if not isinstance(alias, str):
                    continue
                alias = alias.strip()
                if (
                    alias
                    and alias.casefold() != source.casefold()
                    and alias not in aliases
                    and len(aliases) < 8
                    and len(alias) <= 80
                ):
                    aliases.append(alias)
        category = str(item.get("category", "Other") or "Other").strip()
        if category not in CATEGORIES:
            category = "Other"
        notes = str(item.get("notes", "") or "").strip()[:300]
        try:
            confidence = float(item.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence != confidence:
            confidence = 0.0
        confidence = min(1.0, max(0.0, confidence))
        candidate_id = _candidate_id(source, target)
        if candidate_id in seen:
            continue
        seen.add(candidate_id)
        candidates.append(
            {
                "schema_version": CANDIDATE_SCHEMA_VERSION,
                "candidate_id": candidate_id,
                "source": source,
                "suggested_target": target,
                "aliases": aliases,
                "category": category,
                "notes": notes,
                "confidence": round(confidence, 4),
                "start_page": int(matched_block.start_page),
                "end_page": int(matched_block.end_page),
                "block_id": int(matched_block.block_id),
                "context": _context_for(matched_block, source),
                "status": "pending",
                "model": model,
                "provider": provider,
                "protocol": protocol,
            }
        )
    return candidates, warnings


def extract_glossary_candidates(
    client: Any,
    blocks: list[TextBlock],
    *,
    model: str = "",
    provider: str = "",
    protocol: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    """Run opt-in extraction over source blocks; never writes the glossary."""

    _, system_prompt, user_template = _load_extraction_prompt()
    candidates: list[dict[str, Any]] = []
    warnings: list[str] = []
    for chunk in _iter_chunks(blocks):
        prompt = _prompt_for_blocks(user_template, chunk)
        try:
            raw = client.complete(system_prompt, prompt)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - extraction is optional
            warnings.append(f"术语候选提取请求失败：{type(exc).__name__}: {exc}")
            continue
        parsed, parse_warnings = parse_candidate_response(
            raw,
            blocks=chunk,
            model=model,
            provider=provider,
            protocol=protocol,
        )
        candidates.extend(parsed)
        warnings.extend(parse_warnings)
    return candidates, warnings


def _validate_candidate(candidate: object, line_number: int) -> dict[str, Any]:
    prefix = f"术语候选文件第 {line_number} 行"
    if not isinstance(candidate, dict):
        raise GlossaryCandidateError(f"{prefix}必须是 JSON 对象")
    unknown = sorted(set(candidate) - set(CANDIDATE_FIELDS))
    if unknown:
        raise GlossaryCandidateError(f"{prefix}包含未知字段：{', '.join(unknown)}")
    missing = [field for field in CANDIDATE_FIELDS if field not in candidate]
    if missing:
        raise GlossaryCandidateError(f"{prefix}缺少字段：{', '.join(missing)}")
    if candidate["schema_version"] != CANDIDATE_SCHEMA_VERSION:
        raise GlossaryCandidateError(f"{prefix} schema_version 不受支持")
    for field in ("candidate_id", "source", "suggested_target", "category", "notes", "context", "status", "model", "provider", "protocol"):
        if not isinstance(candidate[field], str):
            raise GlossaryCandidateError(f"{prefix}字段 {field} 必须是字符串")
    if not candidate["source"] or not candidate["suggested_target"]:
        raise GlossaryCandidateError(f"{prefix}缺少术语原文或建议译名")
    if not isinstance(candidate["aliases"], list) or not all(
        isinstance(alias, str) for alias in candidate["aliases"]
    ):
        raise GlossaryCandidateError(f"{prefix}aliases 必须是字符串数组")
    if isinstance(candidate["confidence"], bool) or not isinstance(candidate["confidence"], (int, float)):
        raise GlossaryCandidateError(f"{prefix}confidence 必须是数字")
    for field in ("block_id", "start_page", "end_page"):
        if isinstance(candidate[field], bool) or not isinstance(candidate[field], int):
            raise GlossaryCandidateError(f"{prefix}{field} 必须是整数")
    if candidate["status"] not in {"pending", "approved", "rejected", "already_exists", "locked_conflict"}:
        raise GlossaryCandidateError(f"{prefix}status 无效")
    return candidate


def load_glossary_candidates(path: str | Path) -> list[dict[str, Any]]:
    file_path = Path(path)
    if not file_path.exists():
        return []
    try:
        lines = file_path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        raise GlossaryCandidateError(f"无法读取术语候选文件 {file_path}：{exc}") from exc
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GlossaryCandidateError(
                f"术语候选文件第 {line_number} 行不是合法 JSON：{exc.msg}"
            ) from exc
        records.append(_validate_candidate(item, line_number))
    return records


def write_glossary_candidates(
    path: str | Path,
    candidates: Iterable[dict[str, Any]],
) -> Path:
    items = [_validate_candidate(item, index + 1) for index, item in enumerate(candidates)]
    text = "".join(
        json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
        for item in items
    )
    target = Path(path)
    atomic_write_text(target, text)
    return target


def merge_candidates(
    existing: Iterable[dict[str, Any]],
    new: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = [dict(item) for item in existing]
    seen = {str(item.get("candidate_id")) for item in merged}
    for item in new:
        candidate = dict(item)
        candidate_id = str(candidate.get("candidate_id"))
        if not candidate_id or candidate_id in seen:
            continue
        candidate.setdefault("status", "pending")
        merged.append(candidate)
        seen.add(candidate_id)
    return merged


def apply_candidate_approvals(
    entries: Iterable[GlossaryEntry],
    candidates: Iterable[dict[str, Any]],
    *,
    approved_ids: set[str] | None = None,
) -> tuple[list[GlossaryEntry], list[dict[str, Any]], dict[str, int]]:
    """Explicit approval: add only new sources; never overwrite existing ones."""

    result_entries = list(entries)
    existing = {entry.source.casefold(): index for index, entry in enumerate(result_entries)}
    result_candidates: list[dict[str, Any]] = []
    counts = {"approved": 0, "already_exists": 0, "locked_conflict": 0}
    for candidate in candidates:
        item = dict(candidate)
        if item.get("status") == "pending" and (
            approved_ids is None or str(item.get("candidate_id")) in approved_ids
        ):
            key = str(item.get("source", "")).strip().casefold()
            if key in existing:
                position = existing[key]
                locked = bool(result_entries[position].locked)
                status = "locked_conflict" if locked else "already_exists"
                counts[status] += 1
                item["status"] = status
            else:
                result_entries.append(
                    GlossaryEntry(
                        source=str(item["source"]).strip(),
                        target=str(item["suggested_target"]).strip(),
                        aliases=tuple(str(alias).strip() for alias in item.get("aliases", []) if str(alias).strip()),
                        category=str(item.get("category", "")).strip() or "Other",
                        notes=str(item.get("notes", "")).strip(),
                        locked=False,
                    )
                )
                existing[key] = len(result_entries) - 1
                counts["approved"] += 1
                item["status"] = "approved"
        result_candidates.append(item)
    return result_entries, result_candidates, counts
