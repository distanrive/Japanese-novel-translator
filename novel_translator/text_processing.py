"""Japanese OCR text clean-up and geometry-assisted paragraph rebuilding.

The original project wrote one Markdown line per OCR column. For translation
that creates artificial line breaks, so this module reconstructs paragraphs
from column geometry (indentation, short final columns) plus punctuation and
opening-quote cues. It also carries over the conservative ruby cleanup and
OCR correction rules from the original project.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable

from .ocr_engine import HORIZONTAL, OcrLine

OPEN_QUOTES = ("「", "『", "“")
CLOSE_QUOTES = ("」", "』", "”")
TERMINAL_PUNCTUATION = set("。！？!?…‥")
TRAILING_CLOSERS = "」』）)】》〉”’\"'"
PUNCTUATION_ONLY = re.compile(r"^[。、，,．.！？!?…‥」』）)】》〉]{1,3}$")
SECTION_MARKER = re.compile(r"^[0-9０-９]{1,2}$")
ASCII_LETTER_NOISE = re.compile(r"^[A-Za-z]{1,2}$")


@dataclass
class CorrectionRule:
    label: str
    note: str
    transform: Callable[[str], tuple[str, int]]


def _replace_all(text: str, old: str, new: str) -> tuple[str, int]:
    occurrences = text.count(old)
    if not occurrences:
        return text, 0
    return text.replace(old, new), occurrences


def _replace_with_neighbours(
    text: str,
    needle: str,
    replacement: str,
    *,
    previous: str = "",
    following: tuple[str, ...] = (),
) -> tuple[str, int]:
    """Replace occurrences whose adjacent characters match a small context."""

    pieces: list[str] = []
    cursor = 0
    search_from = 0
    replacements = 0
    while True:
        position = text.find(needle, search_from)
        if position < 0:
            break
        before_ok = not previous or (
            position > 0 and text[position - 1] in previous
        )
        after_ok = not following or any(
            text.startswith(candidate, position + len(needle))
            for candidate in following
        )
        if before_ok and after_ok:
            pieces.append(text[cursor:position])
            pieces.append(replacement)
            cursor = position + len(needle)
            replacements += 1
        search_from = position + 1
    if not replacements:
        return text, 0
    pieces.append(text[cursor:])
    return "".join(pieces), replacements


# General, high-confidence OCR mistakes only. Series-specific spellings belong
# in the glossary or should be fixed in review, not in global replacements.
# Each rule is an explicit string transformation rather than a table copied
# from another project; the report labels stay stable for existing CSVs.
CORRECTION_RULES = [
    CorrectionRule(
        "missing_small_tsu",
        "past negative ending: insert the small っ",
        lambda text: _replace_all(text, "なかた", "なかった"),
    ),
    CorrectionRule(
        "missing_small_tsu",
        "past copula ending: insert the small っ",
        lambda text: _replace_all(text, "だた", "だった"),
    ),
    CorrectionRule(
        "missing_small_tsu",
        "じっと before common following words",
        lambda text: _replace_with_neighbours(
            text,
            "じと",
            "じっと",
            following=("外界", "見", "観察", "息", "待", "睨"),
        ),
    ),
    CorrectionRule(
        "missing_small_tsu",
        "乗っ取 after the object particle を",
        lambda text: _replace_with_neighbours(text, "乗取", "乗っ取", previous="を"),
    ),
    CorrectionRule(
        "missing_small_tsu",
        "覆う inflections after the object particle を",
        lambda text: _replace_with_neighbours(
            text,
            "覆",
            "覆っ",
            previous="を",
            following=("そう", "す", "せ", "した", "して", "し"),
        ),
    ),
]


@dataclass
class LocalBlock:
    text: str
    heading_level: int = 0
    explicit_start: bool = False


@dataclass
class PageLines:
    index: int
    filename: str
    lines: list[OcrLine]
    mode: str
    width: int | None
    height: int | None


def apply_corrections(text: str) -> tuple[str, list[tuple[CorrectionRule, str, str]]]:
    corrected = text
    changes: list[tuple[CorrectionRule, str, str]] = []
    for rule in CORRECTION_RULES:
        next_text, count = rule.transform(corrected)
        if count:
            changes.append((rule, corrected, next_text))
            corrected = next_text
    return corrected, changes


def normalize_section_marker(text: str) -> str | None:
    stripped = text.strip()
    if not SECTION_MARKER.fullmatch(stripped):
        return None
    digits = stripped.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    value = int(digits)
    if value < 1 or value > 99:
        return None
    return str(value)


def _quote_delta(text: str) -> int:
    return sum(text.count(opening) for opening in OPEN_QUOTES) - sum(
        text.count(closing) for closing in CLOSE_QUOTES
    )


def is_terminated_text(text: str) -> bool:
    """Heuristic: does this text finish a paragraph rather than continue it?"""

    stripped = text.rstrip()
    if not stripped:
        return True
    if _quote_delta(stripped) > 0:
        return False
    if stripped[-1] in CLOSE_QUOTES or stripped[-1] in "）)】》〉":
        return True
    core = stripped.rstrip(TRAILING_CLOSERS)
    return bool(core) and core[-1] in TERMINAL_PUNCTUATION


def _join_pieces(pieces: list[str], mode: str) -> str:
    result = ""
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        if not result:
            result = piece
            continue
        if (
            mode == HORIZONTAL
            and len(result) > 0
            and len(piece) > 0
            and result[-1].isascii()
            and result[-1].isalnum()
            and piece[0].isascii()
            and piece[0].isalnum()
        ):
            result += " "
        result += piece
    return result


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return ordered[index]


def _is_running_margin_candidate(text: str) -> bool:
    """Text that may safely be treated as a repeated running head/footer."""

    stripped = text.strip()
    if not 2 <= len(stripped) <= 40:
        return False
    if re.search(r"[。！？!?「」『』“”\"']", stripped):
        return False
    if re.fullmatch(r"[0-9０-９ivxlcdmIVXLCDM\s]+", stripped):
        return False
    return True


def collect_repeated_margin_texts(
    raw_lines_by_page: Mapping[int, Sequence[OcrLine]],
    manifest_pages: Sequence[Mapping[str, Any]],
) -> set[tuple[str, str]]:
    """Find short labels repeated in the same top/bottom edge on 2+ pages."""

    hits: dict[tuple[str, str], set[int]] = {}
    for page in manifest_pages:
        if page.get("kind") != "body" or page.get("export_status") == "failed":
            continue
        try:
            index = int(page["index"])
            height = float(page.get("height"))
        except (KeyError, TypeError, ValueError):
            continue
        if height <= 0:
            continue
        for line in raw_lines_by_page.get(index, ()) or ():
            if not line.points:
                continue
            text = line.text.strip()
            if not _is_running_margin_candidate(text):
                continue
            if line.cy < height * 0.06:
                hits.setdefault((text, "top"), set()).add(index)
            elif line.cy > height * 0.94:
                hits.setdefault((text, "bottom"), set()).add(index)
    return {key for key, page_indexes in hits.items() if len(page_indexes) >= 2}


def remove_margin_lines(
    page: PageLines,
    manifest_page: dict[str, Any],
    repeated_margin_texts: set[tuple[str, str]] | None = None,
) -> tuple[PageLines, list[dict[str, Any]]]:
    """Remove only obvious page numbers and repeated running labels.

    Position alone is not proof that a line is a header/footer: vertical
    Japanese columns commonly end close to the top or bottom edge. Auto-removal
    therefore requires a page-number pattern or a short label repeated in the
    same edge band on multiple pages; every other box stays in the prose.
    """

    width = manifest_page.get("width")
    height = manifest_page.get("height")
    if not isinstance(width, (int, float)) or not isinstance(height, (int, float)) or width <= 0 or height <= 0:
        return page, []
    repeated = repeated_margin_texts or set()
    digit_only = re.compile(r"^[0-9０-９ivxlcdmIVXLCDM]{1,5}$")
    kept: list[OcrLine] = []
    margin: list[tuple[OcrLine, str]] = []
    for line in page.lines:
        if not line.points:
            kept.append(line)
            continue
        text = line.text.strip()
        top = line.cy < height * 0.06
        bottom = line.cy > height * 0.94
        top_bottom = top or bottom
        edge = "top" if top else "bottom" if bottom else ""
        side_page_number = (
            (line.cx < width * 0.055 or line.cx > width * 0.945)
            and line.width > line.height * 1.2
            and bool(digit_only.fullmatch(text))
        )
        if (top_bottom or side_page_number) and digit_only.fullmatch(text):
            margin.append((line, "page number"))
        elif top_bottom and (text, edge) in repeated:
            margin.append((line, "repeated header/footer"))
        else:
            kept.append(line)

    records: list[dict[str, Any]] = []
    margin_reasons = {id(line): reason for line, reason in margin}
    for line in page.lines:
        if id(line) not in margin_reasons:
            continue
        margin_reason = margin_reasons[id(line)]
        records.append(
            {
                "page": page.index,
                "filename": page.filename,
                "text": line.text.strip(),
                "reason": margin_reason,
            }
        )
    updated = PageLines(
        index=page.index,
        filename=page.filename,
        lines=kept,
        mode=page.mode,
        width=page.width,
        height=page.height,
    )
    return updated, records


def clean_page_lines(page: PageLines) -> tuple[PageLines, list[dict[str, Any]]]:
    """Apply conservative OCR corrections.

    Inline furigana removal is intentionally *not* performed here. Text-only
    regex rules cannot reliably distinguish a reading from ordinary kana
    (for example, 受話器の向こうから知らない or 小さく笑った), and deleting real
    prose is worse than leaving a rare merged reading for the translator to
    interpret. Geometry-based ruby separation is still applied for vertical
    pages before this step.
    """

    correction_rows: list[dict[str, Any]] = []
    cleaned_lines: list[OcrLine] = []
    for position, line in enumerate(page.lines, start=1):
        original = line.text.strip()
        if not original:
            continue
        corrected, changes = apply_corrections(original)
        for rule, before, after in changes:
            correction_rows.append(
                {
                    "page": page.index,
                    "filename": page.filename,
                    "line": position,
                    "type": rule.label,
                    "before": before,
                    "after": after,
                    "note": rule.note,
                }
            )
        text = corrected.strip()
        if text:
            cleaned_lines.append(
                OcrLine(
                    text=text,
                    score=line.score,
                    points=line.points,
                    source_index=line.source_index,
                )
            )
    cleaned_page = PageLines(
        index=page.index,
        filename=page.filename,
        lines=cleaned_lines,
        mode=page.mode,
        width=page.width,
        height=page.height,
    )
    return cleaned_page, correction_rows


def filter_obvious_noise(
    lines: list[OcrLine],
) -> tuple[list[OcrLine], list[dict[str, Any]]]:
    """Drop tiny ASCII-only boxes that are almost certainly OCR noise.

    OCR engines sometimes hallucinate a low-confidence ``O``/``l`` from scan
    artifacts. Real Japanese dialogue (even a single kana) is never dropped by
    this rule.
    """

    kept: list[OcrLine] = []
    dropped: list[dict[str, Any]] = []
    for line in lines:
        text = line.text.strip()
        if (
            text
            and line.score is not None
            and line.score < 0.45
            and ASCII_LETTER_NOISE.fullmatch(text)
        ):
            dropped.append({"text": text, "score": line.score})
            continue
        kept.append(line)
    return kept, dropped


def merge_punctuation_fragments(lines: list[OcrLine]) -> list[OcrLine]:
    """Merge tiny punctuation-only boxes into the preceding text line.

    The detector occasionally emits a full stop or closing quote as a separate
    box. Leaving it as its own paragraph makes both the Markdown and the
    translation look broken, so it is appended to the previous line (or
    prepended to the first line if it appears at the top of the page).
    """

    result: list[OcrLine] = []
    leading: list[str] = []
    for line in lines:
        text = line.text.strip()
        if PUNCTUATION_ONLY.fullmatch(text):
            if result:
                previous = result[-1]
                result[-1] = OcrLine(
                    text=previous.text.rstrip() + text,
                    score=previous.score,
                    points=previous.points,
                    source_index=previous.source_index,
                )
            else:
                leading.append(text)
            continue
        if leading:
            text = "".join(leading) + text
            leading = []
        result.append(
            OcrLine(
                text=text,
                score=line.score,
                points=line.points,
                source_index=line.source_index,
            )
        )
    if leading:
        if result:
            first = result[0]
            result[0] = OcrLine(
                text="".join(leading) + first.text,
                score=first.score,
                points=first.points,
                source_index=first.source_index,
            )
        else:
            result = [OcrLine(text="".join(leading), score=None, points=[])]
    return result


def _geometry_params(lines: list[OcrLine], mode: str) -> dict[str, float]:
    boxed = [line for line in lines if line.points]
    if not boxed:
        return {"indent_ref": 0.0, "char_size": 1.0, "max_extent": 1.0, "indent_threshold": 6.0}
    if mode == HORIZONTAL:
        indent_values = [line.bounds[0] for line in boxed]
        char_size = statistics.median(max(1.0, line.height) for line in boxed)
        extents = [max(1.0, line.width) for line in boxed]
    else:
        indent_values = [line.bounds[1] for line in boxed]
        char_size = statistics.median(max(1.0, line.width) for line in boxed)
        extents = [max(1.0, line.height) for line in boxed]
    # In a dialogue-heavy page roughly half of all columns can be paragraph
    # starts. A median would then sit between "top" and "indented", making
    # the indentation test fail. The lower quartile reliably tracks the
    # non-indented column top.
    indent_ref = _percentile(indent_values, 0.25)
    max_extent = _percentile(extents, 0.90)
    indent_threshold = max(6.0, char_size * (0.45 if mode != HORIZONTAL else 0.5))
    return {
        "indent_ref": float(indent_ref),
        "char_size": float(char_size),
        "max_extent": float(max_extent),
        "indent_threshold": float(indent_threshold),
    }


def _line_is_indented(line: OcrLine, mode: str, params: dict[str, float]) -> bool:
    if not line.points:
        return False
    if mode == HORIZONTAL:
        return (line.bounds[0] - params["indent_ref"]) > params["indent_threshold"]
    return (line.bounds[1] - params["indent_ref"]) > params["indent_threshold"]


def _line_extent(line: OcrLine, mode: str) -> float:
    return max(1.0, line.width if mode == HORIZONTAL else line.height)


def build_local_blocks(page: PageLines) -> list[LocalBlock]:
    """Turn cleaned, ordered OCR lines into paragraph/heading blocks."""

    if not page.lines:
        return []
    headings: dict[int, str] = {}
    body_lines: list[OcrLine] = []
    for position, line in enumerate(page.lines):
        marker = normalize_section_marker(line.text)
        if marker is not None:
            headings[position] = marker
        else:
            body_lines.append(line)
    params = _geometry_params(body_lines, page.mode)
    blocks: list[LocalBlock] = []
    current: list[str] = []
    current_explicit = False
    quote_balance = 0

    def flush() -> None:
        nonlocal current, current_explicit, quote_balance
        if current:
            blocks.append(
                LocalBlock(
                    text=_join_pieces(current, page.mode),
                    heading_level=0,
                    explicit_start=current_explicit,
                )
            )
            current = []
            current_explicit = False
            quote_balance = 0

    for position, line in enumerate(page.lines):
        text = line.text.strip()
        if position in headings:
            flush()
            blocks.append(
                LocalBlock(text=headings[position], heading_level=2, explicit_start=True)
            )
            continue
        if not text:
            continue
        indented = _line_is_indented(line, page.mode, params)
        starts_quote = text.startswith(OPEN_QUOTES)
        if not current:
            current_explicit = indented or starts_quote
            current.append(text)
            quote_balance = _quote_delta(text)
            continue
        previous = current[-1]
        previous_line = page.lines[position - 1] if position > 0 else line
        previous_short = _line_extent(previous_line, page.mode) < params["max_extent"] * 0.72
        starts_new = False
        if indented:
            starts_new = True
        elif starts_quote and quote_balance <= 0:
            starts_new = True
        elif (
            previous_short
            and quote_balance <= 0
            and is_terminated_text(previous)
        ):
            starts_new = True
        if starts_new:
            flush()
            current_explicit = indented or starts_quote
            current.append(text)
            quote_balance = _quote_delta(text)
        else:
            current.append(text)
            quote_balance += _quote_delta(text)
    flush()
    return blocks


def page_text_from_lines(page: PageLines) -> str:
    pieces = [line.text.strip() for line in page.lines if line.text.strip()]
    return "\n".join(pieces) + ("\n" if pieces else "")
