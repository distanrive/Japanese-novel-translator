"""Parse-stage glossary generation grounded in local text + Wikipedia.

Flow (between document parsing and translation):

1. ask the model to pick candidate terms from the parsed Japanese text only;
2. search DeepSeek's standalone Search API with a ``site:`` filter limited to
   ``ja.wikipedia.org`` / ``zh.wikipedia.org`` and ``need_content=true``,
   validate result URLs against a strict host allowlist, and use the returned
   page content directly (the generator no longer calls the Fetch API);
3. ask the model to generate the glossary from the local parsed text and the
   programmatically restricted Wikipedia evidence.

The module never scans the input folder: callers pass the already parsed text
blocks.  Other websites are never fetched; non-Wikipedia results returned by
search are discarded and counted in the report.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import urldefrag, urlsplit

from .errors import PipelineCancelled
from .glossary import GlossaryEntry

PROMPT_PATH = (
    Path(__file__).resolve().parent / "prompts" / "glossary_generation_zh.json"
)
PROMPT_SCHEMA_VERSION = 2
GENERATION_SCHEMA_VERSION = 1

ALLOWED_WIKIPEDIA_HOSTS: tuple[str, ...] = ("ja.wikipedia.org", "zh.wikipedia.org")
CATEGORIES = (
    "Person",
    "Organization",
    "Location",
    "Item",
    "Skill",
    "Creature",
    "Other",
)
CONFIDENCE_VALUES = ("high", "medium", "low")

MAX_CANDIDATES = 60
MAX_ENTRIES = 80
MAX_SEARCH_RESULTS = 5
MAX_EVIDENCE_RESULTS = 3
MAX_PAGE_CHARS = 3000
MAX_TOTAL_PAGES_CHARS = 120000
MAX_CONTENT_PAGES = 40
MAX_RATIONALE_CHARS = 300
MAX_SUMMARY_CHARS = 500

_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?```$", flags=re.S)
_WHITESPACE_RE = re.compile(r"\s+")
_SITE_FILTER_RE = re.compile(r"(?<![A-Za-z0-9_])-?(?:site|lang):\S+", flags=re.I)
_KANA_RE = re.compile(r"[\u3041-\u30ff]")
REVIEWABLE_CATEGORIES = frozenset({"Organization", "Item", "Skill", "Other"})
PROTECTED_NOTE_MARKERS = ("作品主标题", "作品副标题", "卷名副标题")
MAX_REVIEW_CONTEXTS = 5
MAX_REVIEW_CONTEXT_CHARS = 360


class GlossaryGenerationError(RuntimeError):
    """The parse-stage glossary generation failed (no silent fallback)."""


@dataclass(frozen=True)
class GenerationPrompt:
    version: str
    candidate_system: str
    candidate_user: str
    glossary_system: str
    glossary_user: str
    review_system: str
    review_user: str
    prompt_hash: str


@dataclass
class GeneratedGlossary:
    entries: list[GlossaryEntry]
    metadata: dict[str, Any]


# --------------------------------------------------------------------- prompts


def _prompt_hash(version: str, payload: dict[str, str]) -> str:
    encoded = json.dumps(
        {"version": version, **payload}, ensure_ascii=False, sort_keys=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_generation_prompt(path: str | Path | None = None) -> GenerationPrompt:
    prompt_path = Path(path) if path is not None else PROMPT_PATH
    try:
        payload = json.loads(prompt_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise GlossaryGenerationError(f"无法读取术语表生成提示词：{exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != PROMPT_SCHEMA_VERSION:
        raise GlossaryGenerationError("术语表生成提示词格式错误或 schema_version 不匹配")
    version = payload.get("version")
    fields = (
        "candidate_system_prompt",
        "candidate_user_template",
        "glossary_system_prompt",
        "glossary_user_template",
        "review_system_prompt",
        "review_user_template",
    )
    texts = [payload.get(field) for field in fields]
    if not isinstance(version, str) or not version.strip() or not all(
        isinstance(text, str) and text.strip() for text in texts
    ):
        raise GlossaryGenerationError("术语表生成提示词缺少必填字段")
    candidate_user, glossary_user = texts[1], texts[3]
    review_user = texts[5]
    for placeholder in ("{{SOURCE_TEXT}}", "{{BOOK_HINT}}"):
        if placeholder not in candidate_user:
            raise GlossaryGenerationError(
                f"术语表生成提示词候选模板缺少 {placeholder} 占位符"
            )
    for placeholder in (
        "{{SOURCE_TEXT}}",
        "{{BOOK_HINT}}",
        "{{CANDIDATES}}",
        "{{EVIDENCE}}",
        "{{WIKI_PAGES}}",
    ):
        if placeholder not in glossary_user:
            raise GlossaryGenerationError(
                f"术语表生成提示词模板缺少 {placeholder} 占位符"
            )
    for placeholder in ("{{ENTRIES}}", "{{BOOK_HINT}}"):
        if placeholder not in review_user:
            raise GlossaryGenerationError(
                f"术语表终审提示词模板缺少 {placeholder} 占位符"
            )
    values = {
        "candidate_system": texts[0],
        "candidate_user": texts[1],
        "glossary_system": texts[2],
        "glossary_user": texts[3],
        "review_system": texts[4],
        "review_user": texts[5],
    }
    return GenerationPrompt(
        version=version.strip(),
        candidate_system=texts[0],
        candidate_user=texts[1],
        glossary_system=texts[2],
        glossary_user=texts[3],
        review_system=texts[4],
        review_user=texts[5],
        prompt_hash=_prompt_hash(version.strip(), values),
    )


# ---------------------------------------------------------------------- helpers


def _compact(text: str) -> str:
    return _WHITESPACE_RE.sub("", str(text or ""))


def _key(text: str) -> str:
    return _compact(text).casefold()


def _strip_code_fence(raw: str) -> str:
    text = str(raw or "").strip()
    match = _CODE_FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _clip(text: object, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def _clean_search_term(value: object, *, fallback: str = "") -> str:
    text = str(value or "").strip()
    text = _SITE_FILTER_RE.sub(" ", text)
    text = text.replace('"', " ").replace("“", " ").replace("”", " ")
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        text = _WHITESPACE_RE.sub(" ", str(fallback or "")).strip()
    return text[:160]


def compile_search_query(term: str, work_hint: str = "") -> str:
    """Build a Wikipedia-only Search API query (site filter is code-owned)."""

    query_term = _clean_search_term(term)
    hint = _clean_search_term(work_hint)
    parts: list[str] = []
    if query_term:
        parts.append(f'"{query_term}"')
    if hint:
        parts.append(f'"{hint}"')
    parts.append("site:ja.wikipedia.org OR site:zh.wikipedia.org")
    return " ".join(parts)


def normalize_wikipedia_url(url: object) -> str:
    """Return the canonical Wikipedia URL without Search-result fragments.

    DeepSeek Search results carry a rank/anchor fragment (for example ``#1``
    or ``#2``) on otherwise identical article URLs.  Fragments are never sent
    to an HTTP server and must not split the page cache: Fetch expects the
    canonical page URL.  Canonicalizing here also deduplicates evidence URLs.
    """

    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        canonical, _fragment = urldefrag(raw)
    except ValueError:
        return ""
    return canonical.strip()


def is_allowed_wikipedia_url(url: object) -> bool:
    """Only HTTPS URLs on the Japanese or Chinese Wikipedia are allowed."""

    try:
        parsed = urlsplit(normalize_wikipedia_url(url))
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_WIKIPEDIA_HOSTS:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is not None and port != 443:
        return False
    return bool(parsed.path and parsed.path != "/")


def filter_wikipedia_results(
    results: Sequence[object],
) -> tuple[list[dict[str, Any]], int]:
    """Keep only allowed Wikipedia result objects; return (allowed, dropped)."""

    allowed: list[dict[str, Any]] = []
    dropped = 0
    for item in results:
        if not isinstance(item, dict):
            dropped += 1
            continue
        url = normalize_wikipedia_url(item.get("url", ""))
        if not is_allowed_wikipedia_url(url):
            dropped += 1
            continue
        cleaned = dict(item)
        cleaned["url"] = url
        allowed.append(cleaned)
    return allowed, dropped


def _wikipedia_language(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    if host == "ja.wikipedia.org":
        return "ja"
    if host == "zh.wikipedia.org":
        return "zh"
    return ""


def _category(value: object) -> str:
    text = str(value or "").strip()
    return text if text in CATEGORIES else "Other"


def _confidence(value: object) -> str:
    mapping = {
        "high": "high",
        "高": "high",
        "medium": "medium",
        "中": "medium",
        "low": "low",
        "低": "low",
    }
    return mapping.get(str(value or "").strip().lower(), "low")


# ----------------------------------------------------------- response parsing


def parse_candidate_response(
    raw: str, *, source_text: str, max_candidates: int | None = None
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Parse the candidate-extraction reply; returns (work_hint, candidates, warnings)."""

    limit = MAX_CANDIDATES if max_candidates is None else max_candidates
    warnings: list[str] = []
    try:
        payload = json.loads(_strip_code_fence(raw))
    except json.JSONDecodeError as exc:
        raise GlossaryGenerationError(
            f"术语候选提取响应不是合法 JSON：{exc.msg}"
        ) from exc
    if isinstance(payload, list):
        payload = {"candidates": payload}
    if not isinstance(payload, dict) or not isinstance(payload.get("candidates"), list):
        raise GlossaryGenerationError("术语候选提取响应缺少 candidates 数组")
    work_hint = _clip(_clean_search_term(payload.get("work_hint", "")), 120)
    compact_source = _compact(source_text)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(payload["candidates"]):
        if not isinstance(item, dict):
            warnings.append(f"候选[{index}] 不是对象，已跳过")
            continue
        source = str(item.get("source", "") or "").strip()
        if not source:
            warnings.append(f"候选[{index}] 缺少 source，已跳过")
            continue
        if len(source) > 80:
            warnings.append(f"候选[{index}] source 过长，已跳过")
            continue
        if not _compact(source) or _compact(source) not in compact_source:
            warnings.append(f"候选[{index}] 的 source 未出现在解析正文，已跳过：{source[:40]}")
            continue
        key = _key(source)
        if key in seen:
            continue
        raw_aliases = item.get("aliases", [])
        aliases: list[str] = []
        if isinstance(raw_aliases, list):
            for alias in raw_aliases:
                if not isinstance(alias, str):
                    continue
                alias = alias.strip()
                if (
                    alias
                    and len(alias) <= 80
                    and _key(alias) != key
                    and _key(alias) in compact_source.casefold()
                    and alias not in aliases
                    and len(aliases) < 8
                ):
                    aliases.append(alias)
        search_query = _clean_search_term(
            item.get("search_query", ""), fallback=source
        ) or source
        candidates.append(
            {
                "source": source,
                "aliases": aliases,
                "category": _category(item.get("category")),
                "notes": _clip(item.get("notes", ""), 300),
                "search_query": search_query,
            }
        )
        seen.add(key)
        if len(candidates) >= limit:
            if index + 1 < len(payload["candidates"]):
                warnings.append(f"候选超过 {limit} 条，后续已截断")
            break
    return work_hint, candidates, warnings


def parse_glossary_response(
    raw: str,
    *,
    source_text: str,
    evidence_urls: set[str],
    content_urls: set[str] | None = None,
    max_entries: int = MAX_ENTRIES,
) -> tuple[list[GlossaryEntry], list[dict[str, Any]], list[str]]:
    """Parse the final glossary reply and validate it against the local source."""

    warnings: list[str] = []
    try:
        payload = json.loads(_strip_code_fence(raw))
    except json.JSONDecodeError as exc:
        raise GlossaryGenerationError(f"术语表生成响应不是合法 JSON：{exc.msg}") from exc
    if isinstance(payload, list):
        payload = {"entries": payload}
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise GlossaryGenerationError("术语表生成响应缺少 entries 数组")
    compact_source = _compact(source_text).casefold()
    allowed_evidence = {normalize_wikipedia_url(url) for url in evidence_urls}
    allowed_evidence.discard("")
    content_evidence = {
        normalize_wikipedia_url(url) for url in (content_urls or set())
    }
    content_evidence.discard("")
    entries: list[GlossaryEntry] = []
    records: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for index, item in enumerate(payload["entries"]):
        if not isinstance(item, dict):
            warnings.append(f"词条[{index}] 不是对象，已跳过")
            continue
        source = str(item.get("source", "") or "").strip()
        target = str(item.get("target", "") or "").strip()
        if not source or not target:
            warnings.append(f"词条[{index}] 缺少 source 或 target，已跳过")
            continue
        if len(source) > 80 or len(target) > 200:
            warnings.append(f"词条[{index}] 名称过长，已跳过：{source[:40]}")
            continue
        if _key(source) not in compact_source:
            warnings.append(f"词条[{index}] 的 source 未出现在解析正文，已丢弃：{source[:40]}")
            continue
        source_key = _key(source)
        if source_key in seen_sources:
            warnings.append(f"词条[{index}] 的 source 重复，已跳过：{source[:40]}")
            continue
        raw_aliases = item.get("aliases", [])
        aliases: list[str] = []
        if isinstance(raw_aliases, list):
            for alias in raw_aliases:
                if not isinstance(alias, str):
                    continue
                alias = alias.strip()
                if (
                    alias
                    and len(alias) <= 80
                    and _key(alias) != source_key
                    and _key(alias) in compact_source
                    and alias not in aliases
                    and len(aliases) < 10
                ):
                    aliases.append(alias)
        confidence = _confidence(item.get("confidence"))
        raw_urls = item.get("evidence_urls", [])
        valid_urls: list[str] = []
        invalid_urls: list[str] = []
        if isinstance(raw_urls, list):
            for url in raw_urls:
                if not isinstance(url, str):
                    continue
                cleaned_url = normalize_wikipedia_url(url)
                if not cleaned_url:
                    continue
                if cleaned_url in allowed_evidence and is_allowed_wikipedia_url(cleaned_url):
                    if cleaned_url not in valid_urls:
                        valid_urls.append(cleaned_url)
                elif cleaned_url not in invalid_urls:
                    invalid_urls.append(cleaned_url)
        if invalid_urls:
            warnings.append(
                f"词条 {source[:40]} 引用了未提供的链接，已忽略："
                + "、".join(_clip(url, 120) for url in invalid_urls[:3])
            )
        basis = "wikipedia" if valid_urls else "inferred"
        if valid_urls:
            evidence_level = (
                "search_content"
                if any(url in content_evidence for url in valid_urls)
                else "search_snippet"
            )
        else:
            evidence_level = "inferred"
        if basis == "inferred" and confidence == "high":
            confidence = "medium"
        notes = _clip(item.get("notes", ""), 300)
        rationale = _clip(item.get("rationale", ""), MAX_RATIONALE_CHARS)
        if not rationale:
            rationale = (
                "依据日文/中文维基百科资料与本地正文对照。"
                if basis == "wikipedia"
                else "未找到可确认的维基条目；按原文读音/用字与语境推断。"
            )
        entries.append(
            GlossaryEntry(
                source=source,
                target=target,
                aliases=tuple(aliases),
                category=_category(item.get("category")),
                notes=notes,
                locked=False,
                confidence=confidence,
                basis=evidence_level,
            )
        )
        records.append(
            {
                "source": source,
                "target": target,
                "aliases": aliases,
                "category": _category(item.get("category")),
                "confidence": confidence,
                "basis": basis,
                "evidence_level": evidence_level,
                "evidence_urls": valid_urls[:6],
                "rationale": rationale,
            }
        )
        seen_sources.add(source_key)
        if len(entries) >= max_entries:
            if index + 1 < len(payload["entries"]):
                warnings.append(f"词条超过 {max_entries} 条，后续已截断")
            break
    # Even if the model ignores the alias instruction, never let one surface
    # form be both a separate entry's source and another entry's alias: that
    # would make two different Chinese targets apply to the same text.
    source_targets = {_key(entry.source): entry.target for entry in entries}
    cleaned_entries: list[GlossaryEntry] = []
    cleaned_records: list[dict[str, Any]] = []
    for entry, record in zip(entries, records):
        conflicting = [
            alias for alias in entry.aliases if _key(alias) in source_targets
        ]
        if conflicting:
            warnings.append(
                f"词条 {entry.source[:40]} 的别名与其他词条 source 相同，"
                f"已移除歧义别名：{'、'.join(alias[:40] for alias in conflicting[:3])}"
            )
            entry = replace(
                entry,
                aliases=tuple(
                    alias for alias in entry.aliases if alias not in conflicting
                ),
            )
            record = dict(record)
            record["aliases"] = list(entry.aliases)
        cleaned_entries.append(entry)
        cleaned_records.append(record)
    return cleaned_entries, cleaned_records, warnings


# --------------------------------------------------------------- review pass


def _is_reviewable_entry(entry: GlossaryEntry) -> bool:
    """Only high-risk non-name entries can be changed by the final review."""

    if entry.category not in REVIEWABLE_CATEGORIES:
        return False
    return not any(marker in entry.notes for marker in PROTECTED_NOTE_MARKERS)


def _context_snippet(
    text: str, anchor: str, limit: int = MAX_REVIEW_CONTEXT_CHARS
) -> str:
    if len(text) <= limit:
        return text
    position = text.find(anchor) if anchor else -1
    if position < 0:
        return text[:limit]
    radius = max(60, (limit - len(anchor)) // 2)
    start = max(0, position - radius)
    end = min(len(text), position + len(anchor) + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return prefix + text[start:end] + suffix


def _review_contexts(
    entry: GlossaryEntry, text_blocks: Sequence[Any]
) -> list[dict[str, Any]]:
    needles = [needle for needle in entry.needles if needle]
    if not needles:
        return []
    hits = [
        index
        for index, block in enumerate(text_blocks)
        if any(needle in str(getattr(block, "text", "")) for needle in needles)
    ]
    if not hits:
        return []
    first = hits[0]
    chosen = list(range(max(0, first - 1), min(len(text_blocks), first + 3)))
    for extra in (hits[-1], hits[len(hits) // 2]):
        if len(chosen) >= MAX_REVIEW_CONTEXTS:
            break
        if extra not in chosen:
            chosen.append(extra)
    selected: list[dict[str, Any]] = []
    for index in sorted(dict.fromkeys(chosen))[:MAX_REVIEW_CONTEXTS]:
        block = text_blocks[index]
        text = str(getattr(block, "text", ""))
        anchor = next((needle for needle in needles if needle in text), entry.source)
        block_id = getattr(block, "block_id", -1)
        selected.append(
            {
                "block_id": block_id if isinstance(block_id, int) and block_id >= 0 else index,
                "japanese": _context_snippet(text, anchor),
            }
        )
    return selected


def _build_review_payload(
    entries: Sequence[GlossaryEntry],
    records: Sequence[dict[str, Any]],
    text_blocks: Sequence[Any],
) -> list[dict[str, Any]]:
    record_by_source = {record.get("source", ""): record for record in records}
    payload: list[dict[str, Any]] = []
    for entry in entries:
        record = record_by_source.get(entry.source, {})
        reviewable = _is_reviewable_entry(entry)
        item: dict[str, Any] = {
            "source": entry.source,
            "target": entry.target,
            "aliases": list(entry.aliases),
            "category": entry.category,
            "notes": entry.notes,
            "confidence": entry.confidence,
            "evidence_level": record.get("evidence_level", entry.basis),
            "rationale": record.get("rationale", ""),
            "reviewable": reviewable,
        }
        if reviewable:
            contexts = _review_contexts(entry, text_blocks)
            if contexts:
                item["contexts"] = contexts
        payload.append(item)
    return payload


def parse_review_response(
    raw: str,
    *,
    entries: Sequence[GlossaryEntry],
    records: Sequence[dict[str, Any]],
    reviewable_sources: set[str],
) -> tuple[list[GlossaryEntry], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Validate the final review and apply target/notes-only revisions."""

    warnings: list[str] = []
    try:
        payload = json.loads(_strip_code_fence(raw))
    except json.JSONDecodeError as exc:
        raise GlossaryGenerationError(f"术语表终审响应不是合法 JSON：{exc.msg}") from exc
    if isinstance(payload, list):
        payload = {"revisions": payload}
    if not isinstance(payload, dict) or not isinstance(payload.get("revisions"), list):
        raise GlossaryGenerationError("术语表终审响应缺少 revisions 数组")

    index_by_source = {entry.source: index for index, entry in enumerate(entries)}
    accepted: dict[int, tuple[str, str | None, str]] = {}
    for position, item in enumerate(payload["revisions"]):
        if not isinstance(item, dict):
            warnings.append(f"术语表终审修订[{position}] 不是对象，已跳过")
            continue
        source = str(item.get("source", "") or "").strip()
        target = str(item.get("target", "") or "").strip()
        if source not in index_by_source:
            warnings.append(f"术语表终审修订[{position}] 的 source 不存在，已跳过：{source[:40]}")
            continue
        if source not in reviewable_sources:
            warnings.append(f"术语表终审试图修改受保护条目，已忽略：{source[:40]}")
            continue
        if not target:
            warnings.append(f"术语表终审修订[{position}] 缺少 target，已跳过：{source[:40]}")
            continue
        if len(target) > 200:
            warnings.append(f"术语表终审修订[{position}] 的 target 过长，已跳过：{source[:40]}")
            continue
        if _KANA_RE.search(target):
            warnings.append(f"术语表终审修订[{position}] 的 target 含假名，已跳过：{source[:40]}")
            continue
        index = index_by_source[source]
        if index in accepted:
            warnings.append(f"术语表终审对同一条目重复修订，仅采用第一条：{source[:40]}")
            continue
        notes: str | None = None
        if isinstance(item.get("notes"), str) and item["notes"].strip():
            notes = _clip(item["notes"], 300)
        reason = _clip(item.get("reason", ""), MAX_RATIONALE_CHARS)
        accepted[index] = (target, notes, reason)

    new_entries: list[GlossaryEntry] = []
    new_records: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    for index, (entry, record) in enumerate(zip(entries, records)):
        revision = accepted.get(index)
        target = entry.target
        notes = entry.notes
        record_copy = dict(record)
        if revision is not None:
            target, new_notes, reason = revision
            if new_notes is not None:
                notes = new_notes
            if target != entry.target or notes != entry.notes:
                previous_target = entry.target
                entry = replace(entry, target=target, notes=notes)
                record_copy["target"] = target
                record_copy["target_before_review"] = previous_target
                record_copy["review_reason"] = reason
                changes.append(
                    {
                        "source": entry.source,
                        "before": previous_target,
                        "after": target,
                        "reason": reason,
                    }
                )
        new_entries.append(entry)
        new_records.append(record_copy)
    return new_entries, new_records, changes, warnings


# -------------------------------------------------------------------- merging


def merge_generated_glossary(
    manual: Sequence[GlossaryEntry], generated: Sequence[GlossaryEntry]
) -> tuple[list[GlossaryEntry], int]:
    """Append generated entries without overriding manual terms or aliases.

    Manual / series glossary entries are authoritative.  A generated entry is
    adopted only when none of its needles (source + aliases) collides with any
    manual entry or an earlier adopted generated entry.
    """

    merged = list(manual)
    used_keys: set[str] = {
        _key(needle) for entry in manual for needle in entry.needles if _key(needle)
    }
    adopted = 0
    for entry in generated:
        keys = [_key(needle) for needle in entry.needles if _key(needle)]
        if not keys or any(key in used_keys for key in keys):
            continue
        merged.append(entry)
        used_keys.update(keys)
        adopted += 1
    return merged, adopted


# ------------------------------------------------------------------ generation


def _call_llm(
    client: Any,
    system_prompt: str,
    user_prompt: str,
    *,
    stage: str,
) -> str:
    try:
        result = client.complete(system_prompt, user_prompt)
    except PipelineCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - wrap stage context for the UI
        raise GlossaryGenerationError(
            f"{stage}请求失败：{type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(result, str) or not result.strip():
        raise GlossaryGenerationError(f"{stage}返回了空响应")
    return result


def generate_glossary(
    blocks: Sequence[Any],
    *,
    book_hint: str,
    client: Any,
    config: Any = None,
    prompt: GenerationPrompt | None = None,
    on_log: Callable[..., None] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    stop_event: threading.Event | None = None,
) -> GeneratedGlossary:
    """Generate the glossary from parsed Japanese text and Wikipedia only.

    ``blocks`` are Document TextBlock objects (only their ``text`` is sent).
    ``client`` must provide ``complete(system, user)`` plus DeepSeek's
    ``search_web(query, count=..., need_content=True)`` method.  Page content
    comes from Search results; the Fetch API is not called.
    """

    def check_cancel() -> None:
        if stop_event is not None and stop_event.is_set():
            raise PipelineCancelled("任务已停止")

    def log(message: str, level: str = "INFO", detail: bool = False) -> None:
        if on_log is not None:
            try:
                on_log(message, level, detail)
            except Exception:  # noqa: BLE001
                pass

    def progress(current: int, total: int, message: str) -> None:
        if on_progress is not None:
            try:
                on_progress(current, total, message)
            except Exception:  # noqa: BLE001
                pass

    selected_prompt = prompt or load_generation_prompt()
    text_blocks = [block for block in blocks if str(getattr(block, "text", "")).strip()]
    if not text_blocks:
        raise GlossaryGenerationError("解析后的日文正文为空，无法生成术语表")
    source_text = "\n\n".join(
        f"[BLK:{index}]\n{str(getattr(block, 'text', '')).strip()}"
        for index, block in enumerate(text_blocks)
    )
    plain_source = "\n".join(str(getattr(block, "text", "")) for block in text_blocks)
    warnings: list[str] = []
    search_requests = 0
    ignored_results = 0

    # 1) candidate extraction from the locally parsed text only
    check_cancel()
    log("术语表阶段 1/4：开始提取候选")
    progress(0, 1, "解析后、翻译前：从本地解析正文挑选术语候选")
    candidate_prompt = selected_prompt.candidate_user.replace(
        "{{SOURCE_TEXT}}", source_text
    ).replace("{{BOOK_HINT}}", str(book_hint or "（无）"))
    raw_candidates = _call_llm(
        client,
        selected_prompt.candidate_system,
        candidate_prompt,
        stage="术语候选提取",
    )
    work_hint, candidates, candidate_warnings = parse_candidate_response(
        raw_candidates, source_text=plain_source
    )
    warnings.extend(candidate_warnings)
    log(
        f"术语候选：{len(candidates)} 条（从解析后的 {len(text_blocks)} 个文本块中识别）"
    )
    if not candidates:
        warnings.append("模型未从解析正文中识别出术语候选，未生成术语表条目")
        metadata = _metadata(
            prompt=selected_prompt,
            client=client,
            config=config,
            book_hint=book_hint,
            source_blocks=len(text_blocks),
            source_chars=len(plain_source),
            work_hint=work_hint,
            candidates=[],
            research=[],
            records=[],
            search_requests=0,
            content_pages=0,
            ignored_results=0,
            pages=[],
            warnings=warnings,
        )
        return GeneratedGlossary(entries=[], metadata=metadata)

    # 2) programmatic Wikipedia-only research with DeepSeek Search content.
    # Fetch has been removed from this path: Search is requested with
    # need_content=true and its returned page content is used directly.
    search_web = getattr(client, "search_web", None)
    if not callable(search_web):
        raise GlossaryGenerationError(
            "当前 API 客户端不支持 DeepSeek 搜索接口，无法生成维基百科术语表"
        )
    log("术语表阶段 2/4：开始维基百科检索")
    page_cache: dict[str, dict[str, Any]] = {}
    total_page_chars = 0
    pages_with_content = 0
    evidence_urls: set[str] = set()
    research: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates, start=1):
        check_cancel()
        queries: list[str] = []
        if work_hint:
            queries.append(compile_search_query(candidate["search_query"], work_hint))
        queries.append(compile_search_query(candidate["search_query"]))
        # Preserve order, drop duplicates.
        queries = list(dict.fromkeys(queries))
        allowed_results: list[dict[str, Any]] = []
        used_queries: list[str] = []
        for query in queries:
            try:
                raw_results = search_web(
                    query,
                    count=MAX_SEARCH_RESULTS,
                    need_content=True,
                )
            except PipelineCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                raise GlossaryGenerationError(
                    f"维基百科检索失败（{candidate['source']}）：{type(exc).__name__}: {exc}"
                ) from exc
            search_requests += 1
            used_queries.append(query)
            if not isinstance(raw_results, (list, tuple)):
                raise GlossaryGenerationError(
                    f"维基百科检索响应格式异常（{candidate['source']}）：缺少结果数组"
                )
            allowed, dropped = filter_wikipedia_results(raw_results)
            ignored_results += dropped
            if dropped:
                log(
                    f"已丢弃 {dropped} 条非日文/中文维基百科结果（候选：{candidate['source']}）",
                    detail=True,
                )
            if allowed:
                allowed_results = allowed
                break
        evidence_records: list[dict[str, Any]] = []
        seen_result_urls: set[str] = set()
        for result in allowed_results[:MAX_EVIDENCE_RESULTS]:
            url = str(result.get("url", "")).strip()
            if not url or url in seen_result_urls:
                continue
            seen_result_urls.add(url)
            evidence_urls.add(url)
            evidence_records.append(
                {
                    "url": url,
                    "title": _clip(result.get("title", ""), 200),
                    "summary": _clip(
                        result.get("summary") or result.get("snippet") or "",
                        MAX_SUMMARY_CHARS,
                    ),
                    "content_chars": len(
                        str(result.get("content", "") or "").strip()
                    ),
                }
            )
        # Use only fresh, allowlisted results that actually returned page
        # content.  Prefer one page per language; never call Fetch.
        chosen_results: list[dict[str, Any]] = []
        chosen_hosts: set[str] = set()
        for result in allowed_results:
            url = str(result.get("url", "")).strip()
            host = (urlsplit(url).hostname or "").lower()
            if not url or url in page_cache or host in chosen_hosts:
                continue
            if not str(result.get("content", "") or "").strip():
                continue
            chosen_results.append(result)
            chosen_hosts.add(host)
            if len(chosen_results) >= 2:
                break
        content_for_candidate: list[str] = []
        for result in chosen_results:
            if (
                pages_with_content >= MAX_CONTENT_PAGES
                or total_page_chars >= MAX_TOTAL_PAGES_CHARS
            ):
                break
            check_cancel()
            url = str(result.get("url", "")).strip()
            content = _clip(str(result.get("content", "") or ""), MAX_PAGE_CHARS)
            if not content:
                continue
            title = _clip(result.get("title", ""), 200)
            page_cache[url] = {
                "url": url,
                "title": title,
                "lang": _wikipedia_language(url),
                "content": content,
            }
            evidence_urls.add(url)
            content_for_candidate.append(url)
            pages_with_content += 1
            total_page_chars += len(content)
        research.append(
            {
                "source": candidate["source"],
                "search_query": candidate["search_query"],
                "queries": used_queries,
                "results": evidence_records,
                "content_urls": content_for_candidate,
                "status": "wikipedia" if evidence_records else "not_found",
            }
        )
        progress(
            index,
            len(candidates),
            f"术语表检索 {index} / {len(candidates)}",
        )
    if not evidence_urls:
        warnings.append("未找到可用的日文维基百科/中文维基百科结果，仅依据解析正文推断术语")
    search_summary = (
        f"Search {search_requests} 次（need_content=true），"
        f"取得网页正文 {len(page_cache)} 个 URL，"
        f"未调用 Fetch；丢弃非日文/中文维基结果 {ignored_results} 条"
    )
    log(f"维基百科检索完成：{search_summary}")

    # 3) final glossary from local text + restricted Wikipedia evidence
    check_cancel()
    candidates_payload = {
        "work_hint": work_hint,
        "candidates": candidates,
    }
    pages_payload = list(page_cache.values())
    final_prompt = (
        selected_prompt.glossary_user.replace("{{SOURCE_TEXT}}", source_text)
        .replace(
            "{{CANDIDATES}}", json.dumps(candidates_payload, ensure_ascii=False, indent=2)
        )
        .replace("{{EVIDENCE}}", json.dumps(research, ensure_ascii=False, indent=2))
        .replace("{{WIKI_PAGES}}", json.dumps(pages_payload, ensure_ascii=False, indent=2))
        .replace("{{BOOK_HINT}}", str(book_hint or "（无）"))
    )
    progress(len(candidates), len(candidates), "根据本地解析正文与维基百科资料生成术语表")
    log("术语表阶段 3/4：开始生成终稿")
    raw_glossary = _call_llm(
        client,
        selected_prompt.glossary_system,
        final_prompt,
        stage="术语表生成",
    )
    entries, records, response_warnings = parse_glossary_response(
        raw_glossary,
        source_text=plain_source,
        evidence_urls=evidence_urls,
        content_urls=set(page_cache),
    )
    warnings.extend(response_warnings)
    wiki_count = sum(1 for record in records if record["basis"] == "wikipedia")
    log(
        f"术语表生成：{len(entries)} 条（维基百科检索依据（链接/摘要）{wiki_count} 条，"
        f"本地文本推断 {len(entries) - wiki_count} 条；"
        f"Search 返回正文页面 {len(page_cache)} 个）"
    )

    # 4) Focused target review.  This call never edits names, locations,
    # creatures or work titles; it only resolves high-risk non-name targets
    # (events, organisations, props, skills and other setting terms).
    review: dict[str, Any] = {
        "performed": False,
        "status": "skipped",
        "revisions": [],
        "reason": "",
    }
    reviewable_sources = {
        entry.source for entry in entries if _is_reviewable_entry(entry)
    }
    if reviewable_sources:
        progress(
            len(candidates),
            len(candidates),
            "术语表终审：复核赛事、机构、技艺与道具译名",
        )
        log(
            f"术语表阶段 4/4：开始终审（复核 {len(reviewable_sources)} 个高风险条目）"
        )
        check_cancel()
        review_payload = _build_review_payload(entries, records, text_blocks)
        review_user = selected_prompt.review_user.replace(
            "{{ENTRIES}}",
            json.dumps(review_payload, ensure_ascii=False, indent=2),
        ).replace("{{BOOK_HINT}}", str(book_hint or "（无）"))
        review["performed"] = True
        try:
            raw_review = _call_llm(
                client,
                selected_prompt.review_system,
                review_user,
                stage="术语表终审",
            )
            entries, records, changes, review_warnings = parse_review_response(
                raw_review,
                entries=entries,
                records=records,
                reviewable_sources=reviewable_sources,
            )
        except PipelineCancelled:
            raise
        except GlossaryGenerationError as exc:
            warnings.append(f"术语表终审失败，保留初审术语表：{exc}")
            review["status"] = "failed"
            review["reason"] = str(exc)
            log(f"术语表终审失败，保留初审术语表：{exc}", "WARN")
        else:
            warnings.extend(review_warnings)
            review["status"] = "completed"
            review["revision_count"] = len(changes)
            review["revisions"] = changes
            if changes:
                summary = "；".join(
                    f"{change['source']}：{change['before']} → {change['after']}"
                    for change in changes
                )
                log(f"术语表终审：修改 {len(changes)} 条")
                log(f"术语表终审修改明细：{summary}", detail=True)
            else:
                log("术语表终审：未修改条目")
    else:
        review["reason"] = "无可复核的高风险条目"
        log("术语表终审：跳过（无可复核条目）")

    metadata = _metadata(
        prompt=selected_prompt,
        client=client,
        config=config,
        book_hint=book_hint,
        source_blocks=len(text_blocks),
        source_chars=len(plain_source),
        work_hint=work_hint,
        candidates=candidates,
        research=research,
        records=records,
        search_requests=search_requests,
        content_pages=len(page_cache),
        ignored_results=ignored_results,
        pages=pages_payload,
        warnings=warnings,
        review=review,
    )
    return GeneratedGlossary(entries=entries, metadata=metadata)


def _metadata(
    *,
    prompt: GenerationPrompt,
    client: Any,
    config: Any,
    book_hint: str,
    source_blocks: int,
    source_chars: int,
    work_hint: str,
    candidates: list[dict[str, Any]],
    research: list[dict[str, Any]],
    records: list[dict[str, Any]],
    search_requests: int,
    content_pages: int,
    ignored_results: int,
    pages: list[dict[str, Any]],
    warnings: list[str],
    review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    category_counts: dict[str, int] = {}
    confidence_counts: dict[str, int] = {}
    evidence_counts: dict[str, int] = {}
    for record in records:
        category_counts[record["category"]] = (
            category_counts.get(record["category"], 0) + 1
        )
        confidence_counts[record["confidence"]] = (
            confidence_counts.get(record["confidence"], 0) + 1
        )
        evidence = str(record.get("evidence_level", "inferred"))
        evidence_counts[evidence] = evidence_counts.get(evidence, 0) + 1
    from .utils import utc_now

    api = getattr(config, "api", None)
    return {
        "schema_version": GENERATION_SCHEMA_VERSION,
        "generated_at": utc_now(),
        "prompt_version": prompt.version,
        "prompt_hash": prompt.prompt_hash,
        "model": str(getattr(client, "model_name", "") or getattr(api, "model", "") or ""),
        "provider": "deepseek",
        "protocol": "openai_chat",
        "base_url": str(getattr(client, "base_url", "") or getattr(api, "base_url", "") or ""),
        "reasoning_mode": str(getattr(api, "reasoning_mode", "") or ""),
        "book_hint": book_hint,
        "work_hint": work_hint,
        "source_blocks": source_blocks,
        "source_chars": source_chars,
        "candidate_count": len(candidates),
        "entry_count": len(records),
        "wikipedia_entries": sum(1 for record in records if record["basis"] == "wikipedia"),
        "inferred_entries": sum(1 for record in records if record["basis"] == "inferred"),
        "category_counts": category_counts,
        "confidence_counts": confidence_counts,
        "evidence_counts": evidence_counts,
        "search_requests": search_requests,
        "search_need_content": True,
        "search_content_pages": content_pages,
        "fetch_requests": 0,
        "fetch_failure_count": 0,
        "fetch_failures": [],
        "ignored_non_wikipedia_results": ignored_results,
        "fetched_pages": 0,
        "wiki_pages": [
            {"url": page["url"], "title": page["title"], "lang": page["lang"]}
            for page in pages
        ],
        "candidates": research,
        "entries": records,
        "review": dict(
            review
            or {
                "performed": False,
                "status": "skipped",
                "revisions": [],
                "reason": "未生成术语表条目",
            }
        ),
        "warnings": list(warnings),
        "network_policy": {
            "search_api": "https://api.deepseek.com/v1/tools/search",
            "search_need_content": True,
            "fetch_api": "not used (Search page content only)",
            "allowed_wikipedia_hosts": list(ALLOWED_WIKIPEDIA_HOSTS),
            "non_wikipedia_results": "discarded",
            "local_input": "parsed Japanese document text only",
        },
    }


# ------------------------------------------------------------------- reporting


def _md_cell(value: object) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def _lang_label(url: str) -> str:
    language = _wikipedia_language(url)
    if language == "ja":
        return "日文维基"
    if language == "zh":
        return "中文维基"
    return "维基百科"


def render_generation_review(metadata: dict[str, Any]) -> str:
    """Chinese review sheet with per-entry confidence/basis/evidence."""

    records = list(metadata.get("entries", []))
    lines: list[str] = [
        "# 术语表生成报告（解析完成后、翻译开始前）",
        "",
        f"- 生成时间：{metadata.get('generated_at', '')}",
        f"- 提示词：`{metadata.get('prompt_version', '')}`（`{metadata.get('prompt_hash', '')}`）",
        f"- 模型：`{metadata.get('model', '')}`（DeepSeek，{metadata.get('reasoning_mode', '')}）",
        f"- 本地输入：解析后的日文正文，{metadata.get('source_blocks', 0)} 个文本块 / "
        f"{metadata.get('source_chars', 0)} 字（不使用输入目录中的其他文件）",
        "- 联网查询：DeepSeek Search API（`need_content=true`），仅允许 `ja.wikipedia.org`（日文维基百科）与 "
        "`zh.wikipedia.org`（中文维基百科）；其它网站的结果已由程序丢弃。",
        f"- 搜索请求 {metadata.get('search_requests', 0)} 次；Search 返回网页正文 "
        f"{metadata.get('search_content_pages', 0)} 个 URL；未调用 Fetch；"
        f"丢弃非日文/中文维基百科结果 {metadata.get('ignored_non_wikipedia_results', 0)} 条",
        f"- 候选 {metadata.get('candidate_count', 0)} 条 → 术语 {metadata.get('entry_count', 0)} 条："
        f"维基百科检索依据（链接/摘要）{metadata.get('wikipedia_entries', 0)} 条，"
        f"本地文本推断 {metadata.get('inferred_entries', 0)} 条",
        f"- 分类：{json.dumps(metadata.get('category_counts', {}), ensure_ascii=False)}；"
        f"置信度：{json.dumps(metadata.get('confidence_counts', {}), ensure_ascii=False)}",
        f"- 证据等级：{json.dumps(metadata.get('evidence_counts', {}), ensure_ascii=False)}"
        "（Search 返回网页正文 / 仅搜索摘要 / 本地推断；搜索摘要不等于页面正文）",
        "",
        "> 生成的术语表写入 `work/generated_glossary.json`（`locked: false`）。"
        "手工配置的本书/系列术语表条目优先，不会被自动生成结果覆盖。",
        "",
    ]
    warnings = list(metadata.get("warnings", []))
    if warnings:
        lines.append("## 警告")
        lines.append("")
        lines.extend(f"- {warning}" for warning in warnings)
        lines.append("")
    review = metadata.get("review") or {}
    if review:
        lines.append("## 术语表终审")
        lines.append("")
        if not review.get("performed"):
            lines.append(f"- 未执行：{review.get('reason', '')}")
        elif review.get("status") == "completed":
            changes = list(review.get("revisions", []))
            lines.append(f"- 已复核高风险条目；修订 {len(changes)} 条。")
            for change in changes:
                lines.append(
                    f"- {change.get('source', '')}："
                    f"{change.get('before', '')} → {change.get('after', '')}"
                    f"（{change.get('reason', '')}）"
                )
        else:
            lines.append(
                f"- 终审失败，保留初审术语表：{review.get('reason', '')}"
            )
        lines.append("")
    lines.extend(
        [
            "## 词条与依据",
            "",
            "| 原文 | 译名 | 类别 | 别名 | 置信度 | 证据等级 | 依据 | 说明 |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    if not records:
        lines.append("| （无） |  |  |  |  |  |  |  |")
    for record in records:
        urls = list(record.get("evidence_urls", []))
        if urls:
            evidence = "；".join(
                f"[{_lang_label(url)}]({url})" for url in urls
            )
        else:
            evidence = "未找到可确认的维基条目（本地文本推断）"
        lines.append(
            "| "
            + " | ".join(
                [
                    _md_cell(record.get("source", "")),
                    _md_cell(record.get("target", "")),
                    _md_cell(record.get("category", "")),
                    _md_cell("、".join(record.get("aliases", [])) or "—"),
                    _md_cell(record.get("confidence", "")),
                    _md_cell(record.get("evidence_level", "")),
                    _md_cell(evidence),
                    _md_cell(record.get("rationale", "")),
                ]
            )
            + " |"
        )
    lines.append("")
    return "\n".join(lines)
