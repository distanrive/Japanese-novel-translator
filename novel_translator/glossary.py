"""Glossary schema, legacy text compatibility and chunk-local term matching.

Legacy text files (``source → target`` / tab) remain supported. Extended JSON
glossaries add aliases, category, notes and a lock flag. Loading a glossary
never injects the whole table into a prompt: only entries whose source or alias
occurs in the current chunk are selected.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .utils import atomic_write_text

GLOSSARY_SCHEMA_VERSION = 1
CONFIDENCE_LABELS = {"high": "高", "medium": "中", "low": "低"}
EVIDENCE_LABELS = {
    "search_content": "Search 返回的维基正文",
    "fetched_page": "已抓取维基正文",
    "search_snippet": "仅维基搜索摘要（未抓取正文）",
    "inferred": "仅本地文本推断",
}

_ARROW_RE = re.compile(r"\s*(?:→|=>|->)\s*")
_RUBY_RE = re.compile(r"<ruby>(.*?)<rt>.*?</rt></ruby>", flags=re.I | re.S)
_WHITESPACE_RE = re.compile(r"\s+")
_HEADER_SOURCES = {"source", "日文", "原文", "术语", "term"}


class GlossaryError(ValueError):
    """A structured glossary file is malformed or unsupported."""


@dataclass(frozen=True)
class GlossaryEntry:
    source: str
    target: str
    aliases: tuple[str, ...] = ()
    category: str = ""
    notes: str = ""
    locked: bool = False
    # Runtime-only provenance.  The portable glossary JSON keeps its seven
    # established fields; the generation report stores full confidence/URLs
    # and the translation prompt receives these labels during the same run.
    confidence: str = ""
    basis: str = ""

    @property
    def needles(self) -> tuple[str, ...]:
        return tuple(
            needle
            for needle in (self.source, *self.aliases)
            if str(needle).strip()
        )


def _clean_source(text: str) -> str:
    text = html.unescape(text)
    text = _RUBY_RE.sub(r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return text.strip()


def _entry_from_json(data: object, index: int) -> GlossaryEntry:
    if not isinstance(data, dict):
        raise GlossaryError(f"术语表 entries[{index}] 必须是 JSON 对象")
    source = _clean_source(str(data.get("source", "")))
    target = str(data.get("target", "")).strip()
    if not source or not target:
        raise GlossaryError(f"术语表 entries[{index}] 缺少 source 或 target")
    raw_aliases = data.get("aliases", [])
    if raw_aliases is None:
        raw_aliases = []
    if not isinstance(raw_aliases, list) or not all(
        isinstance(alias, str) for alias in raw_aliases
    ):
        raise GlossaryError(f"术语表 entries[{index}].aliases 必须是字符串数组")
    aliases: list[str] = []
    for alias in raw_aliases:
        cleaned = _clean_source(alias)
        if cleaned and cleaned != source and cleaned not in aliases:
            aliases.append(cleaned)
    category = data.get("category", "")
    notes = data.get("notes", "")
    locked = data.get("locked", False)
    if not isinstance(category, str) or not isinstance(notes, str):
        raise GlossaryError(f"术语表 entries[{index}] 的 category/notes 必须是字符串")
    if not isinstance(locked, bool):
        raise GlossaryError(f"术语表 entries[{index}].locked 必须是布尔值")
    allowed = {"source", "target", "aliases", "category", "notes", "locked"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise GlossaryError(
            f"术语表 entries[{index}] 包含未知字段：{', '.join(unknown)}"
        )
    return GlossaryEntry(
        source=source,
        target=target,
        aliases=tuple(aliases),
        category=category.strip(),
        notes=notes.strip(),
        locked=locked,
    )


def glossary_to_dict(entries: Iterable[GlossaryEntry]) -> dict:
    return {
        "schema_version": GLOSSARY_SCHEMA_VERSION,
        "entries": [
            {
                "source": entry.source,
                "target": entry.target,
                "aliases": list(entry.aliases),
                "category": entry.category,
                "notes": entry.notes,
                "locked": bool(entry.locked),
            }
            for entry in entries
        ],
    }


def _load_text_glossary(text: str) -> list[GlossaryEntry]:
    entries: list[GlossaryEntry] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = _ARROW_RE.split(line, maxsplit=1)
        if len(parts) != 2:
            parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        source = _clean_source(parts[0])
        target = parts[1].strip()
        if not source or not target:
            continue
        if source.casefold() in _HEADER_SOURCES and target.casefold() in {"zh", "中文", "译文", "翻译"}:
            continue
        entries.append(GlossaryEntry(source=source, target=target))
    return entries


def load_glossary(path: str | Path) -> list[GlossaryEntry]:
    """Read a legacy text glossary or a versioned JSON glossary."""

    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise GlossaryError(f"无法读取术语表 {file_path}：{exc}") from exc
    if file_path.suffix.lower() == ".json" or text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GlossaryError(f"术语表不是合法 JSON：{file_path}（{exc}）") from exc
        if not isinstance(data, dict):
            raise GlossaryError(f"术语表顶层必须是 JSON 对象：{file_path}")
        if data.get("schema_version") != GLOSSARY_SCHEMA_VERSION:
            raise GlossaryError(
                f"术语表 schema_version 必须为 {GLOSSARY_SCHEMA_VERSION}：{file_path}"
            )
        unknown = sorted(set(data) - {"schema_version", "entries"})
        if unknown:
            raise GlossaryError(f"术语表包含未知字段：{', '.join(unknown)}")
        raw_entries = data.get("entries")
        if not isinstance(raw_entries, list):
            raise GlossaryError(f"术语表 entries 必须是数组：{file_path}")
        return [_entry_from_json(item, index) for index, item in enumerate(raw_entries)]
    return _load_text_glossary(text)


def save_glossary(path: str | Path, entries: Iterable[GlossaryEntry]) -> Path:
    """Write a stable JSON glossary, or legacy text when no extended fields exist."""

    file_path = Path(path)
    items = list(entries)
    if file_path.suffix.lower() == ".json":
        text = json.dumps(glossary_to_dict(items), ensure_ascii=False, indent=2) + "\n"
    else:
        extended = any(
            entry.aliases or entry.category or entry.notes or entry.locked
            for entry in items
        )
        if extended:
            raise GlossaryError(
                "含 aliases/category/notes/locked 的术语表必须使用 .json 后缀保存，"
                "否则扩展字段会丢失"
            )
        text = "\n".join(f"{entry.source} → {entry.target}" for entry in items)
        text += "\n" if text else ""
    atomic_write_text(file_path, text)
    return file_path


def merge_glossaries(
    base: Iterable[GlossaryEntry],
    overlay: Iterable[GlossaryEntry],
) -> list[GlossaryEntry]:
    """Merge series/base with book/overlay; locked base entries are immutable."""

    merged = list(base)
    positions = {entry.source.casefold(): index for index, entry in enumerate(merged)}
    for entry in overlay:
        key = entry.source.casefold()
        if key not in positions:
            positions[key] = len(merged)
            merged.append(entry)
            continue
        position = positions[key]
        current = merged[position]
        if current.locked:
            continue
        merged[position] = entry
    return merged


def _display_line(entry: GlossaryEntry) -> str:
    details: list[str] = []
    if entry.aliases:
        details.append("别名：" + "、".join(entry.aliases))
    if entry.category:
        details.append("分类：" + entry.category)
    if entry.notes:
        details.append("备注：" + entry.notes)
    if entry.confidence:
        details.append(
            "置信度：" + CONFIDENCE_LABELS.get(entry.confidence, entry.confidence)
        )
    if entry.basis:
        details.append("依据：" + EVIDENCE_LABELS.get(entry.basis, entry.basis))
    line = f"{entry.source} → {entry.target}"
    if details:
        line += "（" + "；".join(details) + "）"
    return line


def select_glossary(
    entries: list[GlossaryEntry],
    source_text: str,
    *,
    limit: int = 240,
) -> str:
    """Return only entries whose source or alias occurs in the current chunk."""

    compact_source = _WHITESPACE_RE.sub("", source_text)
    matches: list[tuple[int, str]] = []
    seen: set[tuple[str, str, tuple[str, ...], str, str]] = set()
    for entry in entries:
        needles = [
            _WHITESPACE_RE.sub("", needle)
            for needle in entry.needles
        ]
        matched_lengths = [len(needle) for needle in needles if needle and needle in compact_source]
        if not matched_lengths:
            continue
        key = (
            entry.source,
            entry.target,
            entry.aliases,
            entry.category,
            entry.notes,
        )
        if key in seen:
            continue
        seen.add(key)
        matches.append((max(matched_lengths), _display_line(entry)))
    matches.sort(key=lambda item: (-item[0], item[1]))
    return "\n".join(line for _, line in matches[:limit])
