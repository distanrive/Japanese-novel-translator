"""Deterministic checks for parsed DeepSeek block translations."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .glossary import GlossaryEntry

MARKER_RE = re.compile(r"\[BLK:(\d+)\]")
HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")
SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
CONSECUTIVE_REPEAT_RE = re.compile(r"(.{6,60}?)\1{2,}", re.S)

META_PATTERNS = [
    re.compile(r"以下是.{0,16}(?:翻译|译文)"),
    re.compile(r"译文如下"),
    re.compile(r"翻译如下"),
    re.compile(r"以下为.{0,10}(?:翻译|译文)"),
    re.compile(r"希望.{0,12}(?:帮助|对你有用)"),
    re.compile(r"如需.{0,12}(?:调整|修改)"),
    re.compile(r"如果需要我"),
    re.compile(r"如果你需要"),
    re.compile(r"我可以用"),
    re.compile(r"作为(?:一个)?(?:AI|人工智能)"),
    re.compile(r"[（(【\[]?译者注"),
    re.compile(r"翻译说明"),
]

FLAG_LABELS = {
    "block_count_mismatch": "块数量不一致",
    "empty_translation": "存在空译文块",
    "translation_too_short": "译文明显过短",
    "translation_too_long": "译文明显过长",
    "excessive_japanese_leakage": "日文假名残留过多",
    "source_lines_copied": "复制了日文原文",
    "model_meta_commentary": "包含模型说明文字",
    "consecutive_identical_translations": "相邻不同原文得到完全相同的译文",
    "repetitive_translation": "译文存在异常重复",
    "low_chinese_ratio": "译文中文占比异常偏低",
}

CONSISTENCY_FLAG_LABELS = {
    "glossary_source_residue": "术语源文残留",
    "glossary_alias_target_missing": "术语别名译名未落实",
    "kana_residue": "假名残留",
    "english_residue": "英文残留",
}

KANA_RESIDUE_RE = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc]{2,}")
LOWERCASE_LATIN_RE = re.compile(r"(?<![A-Za-z])[a-z]{5,}(?![A-Za-z])")
ALLOWED_LOWERCASE_WORDS = frozenset({"https", "http", "www", "email"})


@dataclass
class AuditResult:
    source_chars: int
    translation_chars: int
    length_ratio: float
    kana_count: int
    copied_source_lines: int
    flags: list[str] = field(default_factory=list)
    meta_hits: list[str] = field(default_factory=list)
    han_chars: int = 0
    han_ratio: float = 0.0
    repeated_segments: int = 0
    duplicate_blocks: int = 0

    @property
    def passed(self) -> bool:
        return not self.flags

    @property
    def status(self) -> str:
        return "pass" if self.passed else "fail"


@dataclass(frozen=True)
class ConsistencyIssue:
    """A block-level issue that should be fixed before accepting a chunk text."""

    block_index: int
    code: str
    detail: str

    @property
    def label(self) -> str:
        return CONSISTENCY_FLAG_LABELS.get(self.code, self.code)

    def as_text(self, *, block_id: int | None = None) -> str:
        prefix = f"段落 {block_id + 1}：" if block_id is not None else ""
        return f"{prefix}[{self.label}] {self.detail}"


def _compact(text: str) -> str:
    return "".join(text.split())


def _is_kana_char(char: str) -> bool:
    code = ord(char)
    return (
        0x3041 <= code <= 0x3096
        or 0x30A1 <= code <= 0x30F4
        or code == 0x30FC
    )


def _kana_count(text: str) -> int:
    return sum(1 for char in text if _is_kana_char(char))


def _covered_by_longer_glossary_form(
    source: str,
    form: str,
    entries: list["GlossaryEntry"],
) -> bool:
    """Whether every occurrence of ``form`` is inside a longer known term.

    Short aliases can overlap a longer official name (for example
    ``サンプル`` inside ``サンプル協会``).  Treating the inner occurrence as
    an independent event mention produces a false consistency warning when
    the longer entry's own target is correctly used.  Only suppress the
    check when *all* occurrences are covered; a standalone occurrence still
    requires the short entry's target.
    """

    longer: list[str] = []
    for entry in entries:
        if getattr(entry, "confidence", "") == "low":
            continue
        for needle in entry.needles:
            if (
                len(needle) > len(form)
                and form in needle
                and needle not in longer
            ):
                longer.append(needle)
    if not longer:
        return False
    alias_positions: list[int] = []
    position = source.find(form)
    while position >= 0:
        alias_positions.append(position)
        position = source.find(form, position + 1)
    if not alias_positions:
        return False
    longer_spans: list[tuple[int, int]] = []
    for needle in longer:
        start = source.find(needle)
        while start >= 0:
            longer_spans.append((start, start + len(needle)))
            start = source.find(needle, start + 1)
    return all(
        any(start <= position and position + len(form) <= end for start, end in longer_spans)
        for position in alias_positions
    )


def _strip_outer_code_fence(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            return "\n".join(lines[1:-1]).strip()
    return text


def parse_marked_blocks(raw: str, expected_count: int) -> tuple[list[str] | None, list[str]]:
    """Parse a strict ``[BLK:n]`` response; return (blocks, errors)."""

    text = _strip_outer_code_fence(raw)
    matches = list(MARKER_RE.finditer(text))
    if not matches:
        return None, ["没有找到任何 [BLK:n] 块标记"]
    preamble = text[: matches[0].start()].strip()
    if preamble:
        return None, ["第一个块标记前存在多余文字"]
    indices = [int(match.group(1)) for match in matches]
    expected = list(range(expected_count))
    if indices != expected:
        # A frequent harmless model quirk is appending an empty sentinel such
        # as ``[BLK:40]`` after an otherwise complete 0..39 reply.  Drop only
        # strictly trailing, non-empty-label-free extra markers; anything with
        # actual translated text, or any missing/duplicate/reordered marker,
        # still goes through the normal retry path.
        raw_segments = [
            text[match.end() : matches[position + 1].start() if position + 1 < len(matches) else len(text)].strip()
            for position, match in enumerate(matches)
        ]
        if (
            len(expected) > 0
            and len(matches) > len(expected)
            and indices[: len(expected)] == expected
            and all(index not in expected for index in indices[len(expected) :])
            and all(not segment for segment in raw_segments[len(expected) :])
        ):
            return raw_segments[: len(expected)], []
        missing = [index for index in expected if index not in indices]
        duplicates = sorted({index for index in indices if indices.count(index) > 1})
        extra = [index for index in indices if index not in expected]
        problems: list[str] = []
        if missing:
            problems.append("缺少 " + ", ".join(f"[BLK:{index}]" for index in missing))
        if duplicates:
            problems.append("重复 " + ", ".join(f"[BLK:{index}]" for index in duplicates))
        if extra:
            problems.append("多余 " + ", ".join(f"[BLK:{index}]" for index in extra))
        if not problems:
            problems.append("块标记顺序错误")
        return None, problems
    blocks = [
        text[match.end() : matches[position + 1].start() if position + 1 < len(matches) else len(text)].strip()
        for position, match in enumerate(matches)
    ]
    return blocks, []


_MIN_COPY_SOURCE_LINE = 8
_MIN_KANA_IN_COPY_SOURCE = 4
_LENGTH_CHECK_SOURCE_FLOOR = 80
_MIN_LENGTH_RATIO = 0.38
_MAX_LENGTH_RATIO = 2.2
_KANA_LEAK_BASE = 30
_KANA_LEAK_RATE = 0.015
_COPY_LINE_COUNT = 2
_COPY_LINE_LENGTH = 60


def _distinctive_source_line(raw_line: str) -> str | None:
    line = raw_line.strip()
    if len(line) < _MIN_COPY_SOURCE_LINE:
        return None
    if _kana_count(line) < _MIN_KANA_IN_COPY_SOURCE:
        return None
    return _compact(line)


def meaningful_source_lines(text: str) -> list[str]:
    """Return distinctive Japanese source lines used for copy detection."""

    return [
        line
        for line in map(_distinctive_source_line, text.splitlines())
        if line is not None
    ]


def _shape_checks(
    source_compact: str,
    translation_compact: str,
    copied: list[str],
) -> tuple[float, int, list[str]]:
    """Length and Japanese-residue checks on compact text."""

    ratio = len(translation_compact) / max(1, len(source_compact))
    flags: list[str] = []
    if len(source_compact) >= _LENGTH_CHECK_SOURCE_FLOOR:
        if ratio < _MIN_LENGTH_RATIO:
            flags.append("translation_too_short")
        elif ratio > _MAX_LENGTH_RATIO:
            flags.append("translation_too_long")
    kana_count = _kana_count(translation_compact)
    kana_limit = max(_KANA_LEAK_BASE, round(len(translation_compact) * _KANA_LEAK_RATE))
    if kana_count > kana_limit:
        flags.append("excessive_japanese_leakage")
    copied_long = any(len(line) >= _COPY_LINE_LENGTH for line in copied)
    if len(copied) >= _COPY_LINE_COUNT or copied_long:
        flags.append("source_lines_copied")
    return ratio, kana_count, flags


def _meta_hits(translation: str) -> list[str]:
    return [
        pattern.pattern
        for pattern in META_PATTERNS
        if pattern.search(translation)
    ]


def audit_blocks(source_blocks: list[str], translation_blocks: list[str]) -> AuditResult:
    source = "\n\n".join(source_blocks)
    translation = "\n\n".join(translation_blocks)
    source_compact = _compact(source)
    translation_compact = _compact(translation)
    copied = [
        line
        for line in meaningful_source_lines(source)
        if line in translation_compact
    ]
    ratio, kana_count, quality_flags = _shape_checks(
        source_compact, translation_compact, copied
    )
    meta_hits = _meta_hits(translation)
    flags: list[str] = []
    if len(source_blocks) != len(translation_blocks):
        flags.append("block_count_mismatch")
    if any(not block.strip() for block in translation_blocks):
        flags.append("empty_translation")
    flags.extend(quality_flags)
    if meta_hits:
        flags.append("model_meta_commentary")

    # Conservative extra checks: only flag patterns that are very unlikely in
    # normal prose or onomatopoeia. Pure punctuation blocks are ignored.
    han_chars = len(HAN_RE.findall(translation))
    latin_chars = len(LATIN_RE.findall(translation))
    letters = han_chars + latin_chars
    han_ratio = han_chars / max(1, letters)
    if (
        len(translation_compact) >= 120
        and letters >= 80
        and han_ratio < 0.30
        and kana_count <= max(30, round(len(translation_compact) * 0.015))
    ):
        flags.append("low_chinese_ratio")

    compact_sources = [_compact(block) for block in source_blocks]
    compact_translations = [_compact(block) for block in translation_blocks]
    duplicate_blocks = 0
    for position in range(1, len(compact_translations)):
        left = compact_translations[position - 1]
        right = compact_translations[position]
        if (
            len(left) >= 8
            and left == right
            and compact_sources[position - 1] != compact_sources[position]
        ):
            duplicate_blocks += 1
    for compact in set(compact_translations):
        if len(compact) < 8:
            continue
        count = compact_translations.count(compact)
        if count >= 3:
            source_forms = {
                compact_sources[pos]
                for pos, value in enumerate(compact_translations)
                if value == compact
            }
            if len(source_forms) > 1:
                duplicate_blocks = max(duplicate_blocks, count - 1)
    if duplicate_blocks:
        flags.append("consecutive_identical_translations")

    repeated_segments = 0
    if len(translation_compact) >= 100:
        sentences = [
            _compact(part)
            for part in SENTENCE_SPLIT_RE.split(translation)
            if len(_compact(part)) >= 10
        ]
        for sentence in set(sentences):
            count = sentences.count(sentence)
            if count >= 4:
                repeated_segments += len(sentence) * (count - 1)
        for match in CONSECUTIVE_REPEAT_RE.finditer(translation_compact):
            unit = match.group(1)
            if HAN_RE.search(unit):
                repeated_segments += len(unit) * max(0, match.group(0).count(unit) - 1)
        if repeated_segments >= max(40, round(len(translation_compact) * 0.35)):
            flags.append("repetitive_translation")
    return AuditResult(
        source_chars=len(source_compact),
        translation_chars=len(translation_compact),
        length_ratio=round(ratio, 4),
        kana_count=kana_count,
        copied_source_lines=len(copied),
        flags=flags,
        meta_hits=meta_hits,
        han_chars=han_chars,
        han_ratio=round(han_ratio, 4),
        repeated_segments=repeated_segments,
        duplicate_blocks=duplicate_blocks,
    )


def audit_translation_consistency(
    source_blocks: list[str],
    translation_blocks: list[str],
    glossary_entries: list["GlossaryEntry"] | None = None,
    *,
    block_ids: list[int] | None = None,
) -> dict[int, list[ConsistencyIssue]]:
    """Return conservative, block-local residue issues for targeted repair.

    These checks complement the statistical audit above.  They intentionally
    flag only high-signal cases:

    * a glossary source form still appears verbatim while its target is absent
      (only when source and target are not simple substrings of each other);
    * a translation contains a two-or-more-character kana sequence that is not
      part of an already-accepted glossary target;
    * a lowercase English word of five+ letters (e.g. ``service``) appears in
      the Chinese output without occurring in the Japanese source or glossary.

    Longer/different proper-name transliterations and short natural
    abbreviations are deliberately left to the model and human review.
    """

    entries = list(glossary_entries or [])
    by_index: dict[int, list[ConsistencyIssue]] = {}
    for position, (source, translation) in enumerate(
        zip(source_blocks, translation_blocks)
    ):
        block_index = (
            int(block_ids[position])
            if block_ids is not None and position < len(block_ids)
            else position
        )
        found: list[ConsistencyIssue] = []
        seen: set[tuple[str, str]] = set()

        def add(code: str, detail: str) -> None:
            key = (code, detail)
            if key not in seen:
                seen.add(key)
                found.append(ConsistencyIssue(block_index, code, detail))

        for entry in entries:
            if getattr(entry, "confidence", "") == "low":
                # Low-confidence auto terms are advisory in the prompt; do not
                # spend a repair call enforcing a translation we do not trust.
                continue
            source_form = entry.source.strip()
            target_form = entry.target.strip()
            if not source_form or not target_form or source_form == target_form:
                continue
            # Legacy glossaries often pair a short source with a full-name
            # target (例花 → 示例例花).  Do not treat a natural short form as
            # residue; only direct untranslated source text is a hard signal.
            if source_form in target_form or target_form in source_form:
                continue
            if (
                source_form in source
                and source_form in translation
                and target_form not in translation
            ):
                add(
                    "glossary_source_residue",
                    f"“{source_form}”仍保留原文，期望术语译名“{target_form}”",
                )
            # Only Other-category setting/event terms are checked for alias
            # target usage.  Person short names and organisation abbreviations
            # are routinely shortened or replaced naturally in Chinese, while
            # an event/setting name must not silently become a different name.
            if (
                entry.category == "Other"
                and len(target_form) >= 2
                and not any(
                    marker in entry.notes
                    for marker in ("作品主标题", "作品副标题", "卷名副标题")
                )
            ):
                for alias in entry.aliases:
                    alias_form = str(alias).strip()
                    if (
                        len(alias_form) < 2
                        or alias_form == source_form
                        or alias_form not in source
                        or target_form in translation
                        or _covered_by_longer_glossary_form(
                            source, alias_form, entries
                        )
                    ):
                        continue
                    add(
                        "glossary_alias_target_missing",
                        f"别名“{alias_form}”出现，但译文未使用术语译名“{target_form}”",
                    )

        allowed_kana = [
            entry.target.casefold()
            for entry in entries
            if any("\u3041" <= char <= "\u30fa" for char in entry.target)
        ]
        for kana_run in dict.fromkeys(KANA_RESIDUE_RE.findall(translation)):
            folded = kana_run.casefold()
            if any(folded in target for target in allowed_kana):
                continue
            add("kana_residue", f"译文含未中文化的假名片段“{kana_run}”")

        allowed_latin = {
            token
            for entry in entries
            for text in (entry.source, entry.target, *entry.aliases)
            for token in LOWERCASE_LATIN_RE.findall(text)
        }
        source_folded = source.casefold()
        for word in dict.fromkeys(LOWERCASE_LATIN_RE.findall(translation)):
            if word in ALLOWED_LOWERCASE_WORDS or word in allowed_latin:
                continue
            if word in source_folded:
                continue
            add(
                "english_residue",
                f"译文含未翻译的英文词“{word}”（原文未见该写法）",
            )

        if found:
            by_index[block_index] = found
    return by_index
