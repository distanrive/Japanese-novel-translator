"""Explainable OCR quality signals and the manual-review policy.

The quality pass never edits, drops or re-recognizes OCR text.  It reports
three independent groups of evidence:

* confidence: page mean plus line-level minimum and weak-line count;
* text plausibility: replacement/control characters, unsupported symbols,
  Japanese character ratio and repeated lines;
* layout/length: page length compared with nearby body pages, separating
  ordinary short pages (chapter/volume boundaries) from suspicious truncation.

Line scores are beam-search scores, not calibrated error probabilities.  A low
line score is therefore only a review hint; line-level findings never trigger
automatic deletion or re-OCR.  Decorative symbol rows are reported separately
from quoted silence (``「……」``) so dialogue is not mistaken for noise.
"""

from __future__ import annotations

import math
import statistics
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import OcrConfig
from .ocr_engine import (
    OcrLine,
    box_area,
    detect_writing_mode,
    lines_to_text,
    order_lines,
    split_ruby_candidates,
)

ACCEPT_DECISIONS = {"accept", "accepted", "approve", "approved", "ok", "yes", "确认", "通过", "接受"}
# Reporting-only weak signal.  Many correct 48px lines score 0.4-0.6, so this
# threshold deliberately catches only very low outliers, not "probable errors".
LOW_LINE_CONFIDENCE = 0.30
PLAUSIBLE_TEXT_FLOOR = 0.70

_JP_CODEPOINT_RANGES = (
    (0x3040, 0x30FF),  # hiragana + katakana
    (0x3400, 0x4DBF),  # CJK extension A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
)
_JP_EXTRA = frozenset("\u3005\u3006\u3007")
_QUOTE_OPENERS = frozenset("「『（(【[〈《〔“‘\"'")
_QUOTE_CLOSERS = frozenset("」』）)】]〉》〕”’\"'")


class QualityGateError(RuntimeError):
    """Raised when strict mode finds pages that still need OCR review."""

    def __init__(self, pages: list[int], report_path: Path):
        self.pages = pages
        self.report_path = Path(report_path)
        page_list = "、".join(str(page) for page in pages[:12])
        suffix = " 等" if len(pages) > 12 else ""
        super().__init__(
            f"严格质量检查：有 {len(pages)} 页需要人工复核（第 {page_list}{suffix} 页）。"
            f"请查看 {self.report_path}，可将 ocr_retry.csv 的 decision 填为 accept 后重试。"
        )


@dataclass
class LineSignals:
    min_confidence: float | None
    low_confidence_count: int
    decoration_count: int
    suspicious: list[dict[str, Any]]


@dataclass
class PageEvaluation:
    raw_lines: list[OcrLine]
    text_lines: list[OcrLine]
    ruby_rows: list[dict[str, Any]]
    text: str
    writing_mode: str
    char_count: int
    box_count: int
    raw_box_count: int
    mean_confidence: float | None
    text_density: float | None
    kind: str
    reason: str
    text_plausibility: float
    line_min_confidence: float | None
    low_confidence_line_count: int
    decoration_line_count: int
    suspicious_lines: list[dict[str, Any]]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def mean_confidence(lines: list[OcrLine]) -> float | None:
    scores = [
        float(line.score)
        for line in lines
        if line.score is not None
        and isinstance(line.score, (int, float))
        and not isinstance(line.score, bool)
        and math.isfinite(line.score)
    ]
    if not scores:
        return None
    return round(sum(scores) / len(scores), 4)


def _is_japanese_char(char: str) -> bool:
    if char in _JP_EXTRA:
        return True
    code = ord(char)
    return any(low <= code <= high for low, high in _JP_CODEPOINT_RANGES)


def _is_supported_char(char: str) -> bool:
    """Letters, numbers, punctuation, symbols and spaces are expected in OCR."""

    category = unicodedata.category(char)
    return category[0] in {"L", "N", "P", "S"} or category in {"Zs", "Zl", "Zp"}


def text_plausibility(text: str) -> float:
    """Score whether recognised text looks like intact written language.

    The score is multiplicative and diagnostic only: it does not decide page
    kind, translation eligibility or automatic retries.
    """

    compact = [char for char in text if not char.isspace()]
    if not compact:
        return 0.0
    total = len(compact)
    replacement = sum(char == "\ufffd" for char in compact)
    unsupported = sum(
        char != "\ufffd" and not _is_supported_char(char) for char in compact
    )
    japanese_ratio = sum(_is_japanese_char(char) for char in compact) / total
    lines = [line.strip() for line in text.splitlines() if len(line.strip()) >= 3]
    duplicate_ratio = (
        1.0 - len(set(lines)) / len(lines) if lines else 0.0
    )

    score = 1.0
    score *= max(0.0, 1.0 - (replacement + unsupported) / total * 2.5)
    score *= max(0.0, 1.0 - replacement * 0.06)
    if japanese_ratio < 0.30:
        score *= 0.65 + japanese_ratio
    score *= max(0.0, 1.0 - duplicate_ratio * 0.5)
    return round(min(1.0, max(0.25, score)), 4)


def is_decoration_line(text: str) -> bool:
    """True for unquoted rows made only of symbols (``＊ ＊``, ``──``, ...)."""

    stripped = text.strip()
    if not stripped:
        return False
    if (
        len(stripped) >= 2
        and stripped[0] in _QUOTE_OPENERS
        and stripped[-1] in _QUOTE_CLOSERS
    ):
        # Silence/ellipsis dialogue such as 「……」 is real text, not noise.
        return False
    return not any(_is_supported_char(char) and char.isalnum() for char in stripped)


def line_signals(lines: list[OcrLine]) -> LineSignals:
    """Collect line-level confidence and decoration hints for review."""

    scores: list[float] = []
    low_confidence_count = 0
    decoration_count = 0
    suspicious: list[dict[str, Any]] = []
    for position, line in enumerate(lines, start=1):
        text = line.text.strip()
        if not text:
            continue
        score = line.score if _is_number(line.score) else None
        if score is not None:
            scores.append(float(score))
        flags: list[str] = []
        if score is not None and float(score) < LOW_LINE_CONFIDENCE:
            low_confidence_count += 1
            flags.append("low_confidence")
        if is_decoration_line(text):
            decoration_count += 1
            flags.append("decoration")
        if flags:
            line_number = (
                line.source_index + 1
                if line.source_index is not None
                else position
            )
            suspicious.append(
                {
                    "line": line_number,
                    "text": text[:80],
                    "score": None if score is None else round(float(score), 4),
                    "flags": flags,
                }
            )
    return LineSignals(
        min_confidence=round(min(scores), 4) if scores else None,
        low_confidence_count=low_confidence_count,
        decoration_count=decoration_count,
        suspicious=suspicious,
    )


def image_area(page: dict[str, Any]) -> float | None:
    width = page.get("width")
    height = page.get("height")
    if _is_number(width) and _is_number(height) and width > 0 and height > 0:
        return float(width) * float(height)
    return None


def classify_after_ocr(
    page: dict[str, Any],
    text_lines: list[OcrLine],
    density: float | None,
) -> tuple[str, str]:
    """Classify a page after OCR using visual evidence and text metrics."""

    current = str(page.get("kind", "unknown"))
    if current in {"cover", "illustration", "toc", "copyright", "blank"}:
        return current, "kept filename/manual classification"

    char_count = sum(len(line.text.strip()) for line in text_lines)
    box_count = len(text_lines)
    ink = page.get("ink_ratio")
    color = page.get("color_ratio")
    ink_ratio = float(ink) if _is_number(ink) else 0.0
    color_ratio = float(color) if _is_number(color) else 0.0
    looks_like_art = ink_ratio >= 0.18 or color_ratio >= 0.08

    if box_count == 0 or char_count == 0:
        if ink_ratio >= 0.025 or color_ratio >= 0.02:
            return "illustration", "no OCR text; page contains artwork"
        return "blank", "no OCR text detected"

    if looks_like_art:
        # OCR can hallucinate one or two large low-score boxes on artwork
        # (density then looks high), so visual evidence wins when there is
        # barely any text.
        if char_count < 80 or density is None or density < 0.025:
            return "illustration", "artwork-like page with little recognised text"
    else:
        # A page with just a few characters (title page, part opener) is kept
        # as body text.
        if box_count <= 3 and char_count <= 20:
            return "body", "short text page; kept as body text"
        if density is not None and density < 0.012 and char_count < 80:
            return "body", "sparse text page; kept as body text"
    return "body", "OCR metrics suggest body text"


def evaluate_lines(
    raw_lines: list[OcrLine],
    page: dict[str, Any],
    config: OcrConfig,
    *,
    lock_kind: bool = False,
) -> PageEvaluation:
    """Evaluate OCR lines with ruby separation, ordering and review signals."""

    mode = detect_writing_mode(raw_lines)
    text_lines = raw_lines
    ruby_rows: list[dict[str, Any]] = []
    if config.strip_ruby:
        text_lines, ruby_rows = split_ruby_candidates(
            raw_lines, config.ruby_width_ratio, mode=mode
        )
    ordered = order_lines(text_lines, mode)
    text = lines_to_text(ordered)
    char_count = sum(len(line.text.strip()) for line in ordered)
    confidence = mean_confidence(raw_lines)
    area = image_area(page)
    density = (
        round(sum(box_area(line.points) for line in ordered) / area, 6)
        if area
        else None
    )
    if lock_kind:
        kind = str(page.get("kind", "body"))
        reason = str(page.get("kind_reason") or "kept current classification")
    else:
        kind, reason = classify_after_ocr(page, ordered, density)
    plausibility = text_plausibility(text)
    signals = line_signals(raw_lines)
    return PageEvaluation(
        raw_lines=raw_lines,
        text_lines=ordered,
        ruby_rows=ruby_rows,
        text=text,
        writing_mode=mode,
        char_count=char_count,
        box_count=len(ordered),
        raw_box_count=len(raw_lines),
        mean_confidence=confidence,
        text_density=density,
        kind=kind,
        reason=reason,
        text_plausibility=plausibility,
        line_min_confidence=signals.min_confidence,
        low_confidence_line_count=signals.low_confidence_count,
        decoration_line_count=signals.decoration_count,
        suspicious_lines=signals.suspicious,
    )


def local_reference_chars(pages: list[dict[str, Any]], position: int, radius: int = 3) -> int | None:
    """Median character count of nearby body pages (excluding this page)."""

    if not pages or position < 0 or position >= len(pages):
        return None
    window = range(max(0, position - radius), min(len(pages), position + radius + 1))
    counts = []
    for index in window:
        if index == position:
            continue
        nearby = pages[index]
        if nearby.get("kind") != "body":
            continue
        value = nearby.get("char_count")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            counts.append(value)
    if not counts:
        return None
    return round(statistics.median(counts))


def _short_page_is_suspicious(page: dict[str, Any], config: OcrConfig) -> bool:
    """A short page needs review when confidence or text quality also looks off."""

    confidence = page.get("mean_confidence")
    if not _is_number(confidence) or confidence < config.confidence_threshold:
        return True
    plausibility = page.get("text_plausibility")
    if _is_number(plausibility) and plausibility < PLAUSIBLE_TEXT_FLOOR:
        return True
    low_lines = page.get("low_confidence_line_count")
    return _is_number(low_lines) and low_lines > 0


def page_retry_reasons(
    pages: list[dict[str, Any]],
    position: int,
    config: OcrConfig,
) -> tuple[list[str], int | None]:
    """Return review reasons for a body page and its nearby length reference."""

    page = pages[position]
    if page.get("kind") != "body":
        return [], None
    if str(page.get("ocr_status", "")) not in {"done"}:
        return [], None
    reasons: list[str] = []
    confidence = page.get("mean_confidence")
    if _is_number(confidence) and confidence < config.confidence_threshold:
        reasons.append(f"confidence<{config.confidence_threshold:.2f}")
    reference = local_reference_chars(pages, position)
    chars = page.get("char_count")
    if (
        isinstance(reference, int)
        and reference >= config.min_reference_chars
        and isinstance(chars, int)
        and not isinstance(chars, bool)
        and chars < reference * config.text_ratio_threshold
    ):
        if _short_page_is_suspicious(page, config):
            reasons.append(
                f"char_count<{config.text_ratio_threshold:.2f}*nearby_median({reference})"
            )
        else:
            reasons.append(
                f"short_page(chars={chars}; nearby_median={reference}; confidence_ok)"
            )
    return reasons, reference


def status_for_retry(
    *,
    had_low_confidence: bool,
    remaining_reasons: list[str],
    accepted: bool,
) -> str:
    """Return the manual-review status for a flagged OCR page."""

    if accepted:
        return "accepted"
    if had_low_confidence:
        return "blocking_review"
    if any(reason.startswith("char_count<") for reason in remaining_reasons):
        return "length_review"
    if any(reason.startswith("short_page") for reason in remaining_reasons):
        return "short_page"
    return "recovered"
