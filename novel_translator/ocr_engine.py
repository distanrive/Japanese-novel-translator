"""OCR line model, geometry helpers and the compact line cache format.

The only OCR backend is ``ndlocr48`` (NDLOCR-Lite detection/layout + 48px
recognition).  The detector already emits lines in its own reading order, so
that order travels with every line as ``source_index`` and is trusted by
default.  The geometric ordering in this module is only a fallback for older
caches or imported line lists that carry no source order.

Furigana candidates are detected from local box geometry (size, position and
overlap relative to one nearby base column) instead of page-wide medians.
Only strong candidates are removed from the text stream; every candidate is
returned as a review record with its evidence.
"""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from typing import Any

VERTICAL = "vertical-rl"
HORIZONTAL = "horizontal-lr"

_KANA_RE = re.compile(r"^[\u3041-\u3096\u30a1-\u30f4\u30fc]+$")
_AXIS_X = 0
_AXIS_Y = 1
_ASPECT_THRESHOLD = 1.2
_GAP_EPSILON = 0.5
_OVERLAP_FRACTION = 0.5
_RUBY_OVERLAP_FRACTION = 0.5
_RUBY_PROXIMITY_FACTOR = 0.9


class OcrEngineError(RuntimeError):
    pass


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _optional_index(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _parse_points(raw: Any) -> list[tuple[float, float]]:
    if not isinstance(raw, (list, tuple)):
        return []
    points: list[tuple[float, float]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            x = float(item[0])
            y = float(item[1])
        except (TypeError, ValueError):
            continue
        if math.isfinite(x) and math.isfinite(y):
            points.append((x, y))
    return points


def box_bounds(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    if not points:
        return 0.0, 0.0, 0.0, 0.0
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def box_area(points: list[tuple[float, float]]) -> float:
    x1, y1, x2, y2 = box_bounds(points)
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


@dataclass
class OcrLine:
    text: str
    score: float | None
    points: list[tuple[float, float]]
    # Position in the OCR backend's own line output.  ``None`` means the line
    # came from an older cache or an external caller and has no trusted order.
    source_index: int | None = None

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return box_bounds(self.points)

    @property
    def cx(self) -> float:
        x1, _, x2, _ = self.bounds
        return (x1 + x2) / 2

    @property
    def cy(self) -> float:
        _, y1, _, y2 = self.bounds
        return (y1 + y2) / 2

    @property
    def width(self) -> float:
        x1, _, x2, _ = self.bounds
        return max(0.0, x2 - x1)

    @property
    def height(self) -> float:
        _, y1, _, y2 = self.bounds
        return max(0.0, y2 - y1)


def compact_lines(lines: list[OcrLine]) -> dict[str, Any]:
    """Serialize lines into the compact, version-compatible cache payload."""

    return {
        "lines": [
            {
                "text": line.text,
                "score": line.score,
                "points": [[round(x, 3), round(y, 3)] for x, y in line.points],
                "source_index": line.source_index,
            }
            for line in lines
        ]
    }


def extract_lines(payload: Any) -> list[OcrLine]:
    """Read the compact ``{"lines": [...]}`` contract used by all caches.

    PaddleOCR-shaped legacy payloads (``rec_texts``/``rec_polys``/``res``)
    are no longer produced or accepted; they yield an empty list.  Missing
    ``source_index`` (older caches) stays ``None`` so the caller can fall back
    to geometric ordering.
    """

    if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
        return []
    lines: list[OcrLine] = []
    for item in payload["lines"]:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if text is None:
            continue
        lines.append(
            OcrLine(
                text=str(text),
                score=_finite_float(item.get("score")),
                points=_parse_points(item.get("points")),
                source_index=_optional_index(item.get("source_index")),
            )
        )
    return lines


def _signed_aspect(line: OcrLine) -> float | None:
    if line.width <= 0 or line.height <= 0:
        return None
    return math.log(line.height / line.width)


def detect_writing_mode(lines: list[OcrLine]) -> str:
    """Guess the dominant writing direction from box proportions."""

    usable = [
        line
        for line in lines
        if line.points and line.text.strip() and line.width > 0 and line.height > 0
    ]
    if not usable:
        return VERTICAL
    ratios = [line.height / line.width for line in usable]
    return VERTICAL if statistics.median(ratios) >= _ASPECT_THRESHOLD else HORIZONTAL


def _interval(bounds: tuple[float, float, float, float], axis: int) -> tuple[float, float]:
    if axis == _AXIS_X:
        return bounds[0], bounds[2]
    return bounds[1], bounds[3]


def _boxed_items(
    lines: list[OcrLine],
) -> list[tuple[OcrLine, tuple[float, float, float, float]]]:
    return [(line, line.bounds) for line in lines if line.points]


def _region_mode(lines: list[OcrLine], fallback: str) -> str:
    votes: Counter[str] = Counter()
    for line in lines:
        aspect = _signed_aspect(line)
        if aspect is None:
            continue
        if aspect >= math.log(_ASPECT_THRESHOLD):
            votes[VERTICAL] += 1
        elif aspect <= -math.log(_ASPECT_THRESHOLD):
            votes[HORIZONTAL] += 1
    if not votes:
        return fallback
    vertical = votes.get(VERTICAL, 0)
    horizontal = votes.get(HORIZONTAL, 0)
    if vertical == horizontal:
        return fallback
    return VERTICAL if vertical > horizontal else HORIZONTAL


def _projection_groups(
    items: list[tuple[OcrLine, tuple[float, float, float, float]]],
    axis: int,
) -> list[list[tuple[OcrLine, tuple[float, float, float, float]]]]:
    """Split items wherever the one-dimensional projection has a real gap."""

    ordered = sorted(
        items,
        key=lambda item: (
            _interval(item[1], axis)[0],
            _interval(item[1], axis)[1],
        ),
    )
    groups: list[list[tuple[OcrLine, tuple[float, float, float, float]]]] = []
    current: list[tuple[OcrLine, tuple[float, float, float, float]]] = []
    reach: float | None = None
    for pair in ordered:
        low, high = _interval(pair[1], axis)
        if reach is None or low <= reach + _GAP_EPSILON:
            current.append(pair)
            reach = high if reach is None else max(reach, high)
        else:
            groups.append(current)
            current = [pair]
            reach = high
    if current:
        groups.append(current)
    return groups


def _overlap_groups(
    items: list[tuple[OcrLine, tuple[float, float, float, float]]],
    axis: int,
) -> list[list[tuple[OcrLine, tuple[float, float, float, float]]]]:
    """Cluster items whose projections overlap by at least half the shorter span."""

    ordered = sorted(
        items,
        key=lambda item: (
            _interval(item[1], axis)[0],
            _interval(item[1], axis)[1],
        ),
    )
    clusters: list[tuple[tuple[float, float], list]] = []
    for pair in ordered:
        low, high = _interval(pair[1], axis)
        span = max(0.0, high - low)
        placed = False
        for (anchor_low, anchor_high), members in clusters:
            anchor_span = max(0.0, anchor_high - anchor_low)
            shorter = min(span, anchor_span)
            if shorter <= 0:
                same = abs((low + high) - (anchor_low + anchor_high)) <= 1.0
            else:
                overlap = min(high, anchor_high) - max(low, anchor_low)
                same = overlap >= shorter * _OVERLAP_FRACTION
            if same:
                members.append(pair)
                placed = True
                break
        if not placed:
            clusters.append(((low, high), [pair]))
    return [members for _, members in clusters]


def _order_clusters(
    groups: list[list[tuple[OcrLine, tuple[float, float, float, float]]]],
    axis: int,
    mode: str,
) -> list[list[tuple[OcrLine, tuple[float, float, float, float]]]]:
    reverse = mode == VERTICAL and axis == _AXIS_X
    return sorted(
        groups,
        key=lambda group: min(_interval(bounds, axis)[0] for _, bounds in group),
        reverse=reverse,
    )


def _recursive_read_order(
    items: list[tuple[OcrLine, tuple[float, float, float, float]]],
    fallback_mode: str,
) -> list[OcrLine]:
    if len(items) <= 1:
        return [line for line, _ in items]
    mode = _region_mode([line for line, _ in items], fallback_mode)
    primary = _AXIS_X if mode == VERTICAL else _AXIS_Y
    secondary = _AXIS_Y if primary == _AXIS_X else _AXIS_X

    for axis in (primary, secondary):
        groups = _projection_groups(items, axis)
        if len(groups) == 1:
            groups = _overlap_groups(items, axis)
        if len(groups) > 1:
            ordered: list[OcrLine] = []
            for group in _order_clusters(groups, axis, mode):
                ordered.extend(_recursive_read_order(group, mode))
            return ordered

    # Boxes overlap in both directions and cannot be separated geometrically;
    # keep their input order inside this local group instead of guessing.
    return [line for line, _ in items]


def _has_source_order(lines: list[OcrLine]) -> bool:
    return bool(lines) and all(line.source_index is not None for line in lines)


def order_lines(lines: list[OcrLine], mode: str) -> list[OcrLine]:
    """Return lines in reading order.

    Lines carrying the backend's ``source_index`` keep that order exactly
    (NDLOCR-Lite already applies its layout/XY-cut reading order).  Only line
    lists without complete source order use the independent geometric
    fallback below: recursive XY-cut by projection gaps plus overlap clustering
    inside each region, with the direction decided per region.
    """

    if not lines:
        return []
    if _has_source_order(lines):
        return sorted(
            lines,
            key=lambda line: line.source_index if line.source_index is not None else -1,
        )
    fallback = VERTICAL if mode not in {VERTICAL, HORIZONTAL} else mode
    boxed = _boxed_items(lines)
    unboxed = [line for line in lines if not line.points]
    if not boxed:
        return list(lines)
    ordered = _recursive_read_order(boxed, fallback)
    return ordered + unboxed


def is_kana_only_text(text: str) -> bool:
    stripped = text.strip()
    return bool(stripped) and _KANA_RE.fullmatch(stripped) is not None


def _along_interval(bounds: tuple[float, float, float, float], mode: str) -> tuple[float, float]:
    return (bounds[1], bounds[3]) if mode == VERTICAL else (bounds[0], bounds[2])


def _across_interval(bounds: tuple[float, float, float, float], mode: str) -> tuple[float, float]:
    return (bounds[0], bounds[2]) if mode == VERTICAL else (bounds[1], bounds[3])


def _ruby_host(
    candidate: OcrLine,
    candidate_bounds: tuple[float, float, float, float],
    hosts: list[OcrLine],
    mode: str,
    width_ratio: float,
) -> tuple[OcrLine, float, float] | None:
    """Find the nearby base column a kana-only box may be annotating.

    Returns ``(host, along_overlap_fraction, perpendicular_distance)``.
    Evidence combines local size (candidate thickness vs. host thickness),
    annotation side (right of a vertical column, above a horizontal line),
    overlap along the line, and adjacency.  A box without such a host is
    never treated as furigana.
    """

    cand_along_low, cand_along_high = _along_interval(candidate_bounds, mode)
    cand_across_low, cand_across_high = _across_interval(candidate_bounds, mode)
    cand_cross = cand_across_high - cand_across_low
    cand_along = cand_along_high - cand_along_low
    if cand_cross <= 0 or cand_along <= 0:
        return None
    if cand_along < cand_cross:
        return None

    best: tuple[tuple[float, float], OcrLine, float, float] | None = None
    for host in hosts:
        if host is candidate:
            continue
        if is_kana_only_text(host.text):
            continue
        host_bounds = host.bounds
        host_along_low, host_along_high = _along_interval(host_bounds, mode)
        host_across_low, host_across_high = _across_interval(host_bounds, mode)
        host_cross = host_across_high - host_across_low
        host_along = host_along_high - host_along_low
        if host_cross <= 0 or host_along <= 0:
            continue
        if cand_cross > host_cross * width_ratio:
            continue
        if cand_along > host_along * 1.25:
            continue
        overlap = max(
            0.0,
            min(cand_along_high, host_along_high) - max(cand_along_low, host_along_low),
        )
        overlap_fraction = overlap / min(cand_along, host_along)
        if overlap_fraction < _RUBY_OVERLAP_FRACTION:
            continue
        if mode == VERTICAL:
            # Furigana sits to the right of a vertical base column.
            if candidate.cx - host.cx < host.width * 0.15:
                continue
            gap = max(0.0, cand_across_low - host_across_high)
        else:
            # Furigana sits above a horizontal base line.
            if host.cy - candidate.cy < host.height * 0.15:
                continue
            gap = max(0.0, host_across_low - cand_across_high)
        if gap > max(8.0, host_cross * _RUBY_PROXIMITY_FACTOR):
            continue
        rank = (gap, -overlap_fraction)
        if best is None or rank < best[0]:
            best = (rank, host, overlap_fraction, gap)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _ruby_record(
    line: OcrLine,
    base_text: str,
    detail: str,
    near_distance: float,
) -> dict[str, Any]:
    left, top, right, bottom = line.bounds
    record: dict[str, Any] = {
        "text": line.text.strip(),
        "score": "" if line.score is None else round(line.score, 4),
    }
    record.update(
        {
            key: round(value, 2)
            for key, value in (
                ("x1", left),
                ("y1", top),
                ("x2", right),
                ("y2", bottom),
            )
        }
    )
    record.update(
        {
            "width": round(line.width, 2),
            "height": round(line.height, 2),
            "near_text": base_text,
            "near_x_distance": round(near_distance, 2),
            "reason": detail,
        }
    )
    return record


def split_ruby_candidates(
    lines: list[OcrLine],
    width_ratio: float = 0.72,
    max_chars: int = 16,
    mode: str = VERTICAL,
) -> tuple[list[OcrLine], list[dict[str, Any]]]:
    """Separate strong local furigana candidates and report their evidence.

    Only kana-only, non-quoted, same-direction boxes that are clearly thinner
    than one adjacent non-kana base line and sit on the annotation side are
    removed.  Candidates without local evidence stay in the body stream.
    All removed boxes are kept in the returned review rows.
    """

    if mode not in {VERTICAL, HORIZONTAL}:
        mode = VERTICAL
    if not 0 < width_ratio <= 1:
        width_ratio = 0.72
    boxed = [line for line in lines if line.points and line.text.strip()]
    if not boxed:
        return lines, []

    ruby_ids: set[int] = set()
    ruby_rows: list[dict[str, Any]] = []
    for line in boxed:
        text = line.text.strip()
        if not is_kana_only_text(text) or len(text) > max_chars:
            continue
        if mode == VERTICAL and line.height < line.width:
            continue
        if mode == HORIZONTAL and line.width < line.height:
            continue
        found = _ruby_host(line, line.bounds, boxed, mode, width_ratio)
        if found is None:
            continue
        host, overlap_fraction, gap = found
        ruby_ids.add(id(line))
        if mode == VERTICAL:
            side = f"right of base; width<={width_ratio:.2f}x base width={host.width:.1f}"
            near_distance = abs(line.cx - host.cx)
        else:
            side = f"above base; height<={width_ratio:.2f}x base height={host.height:.1f}"
            near_distance = abs(line.cy - host.cy)
        detail = (
            f"kana-only {len(text)} chars; {side}; "
            f"along-overlap {overlap_fraction:.2f}; gap {gap:.1f}px"
        )
        ruby_rows.append(
            _ruby_record(line, host.text.strip(), detail, near_distance)
        )

    return [line for line in lines if id(line) not in ruby_ids], ruby_rows


def lines_to_text(lines: list[OcrLine]) -> str:
    chunks = [line.text.strip() for line in lines if line.text.strip()]
    return "\n".join(chunks).strip() + ("\n" if chunks else "")
