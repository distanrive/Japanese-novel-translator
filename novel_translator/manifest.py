"""Book manifest: page order, cache signatures, OCR state and review flags."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .config import (
    FILENAME_HINT_KINDS,
    AppConfig,
    FilenameHintsConfig,
    default_filename_hints,
)
from .images import BookImage
from .ndlocr48_engine import NDLOCR48_ALGORITHM_VERSION
from .utils import atomic_write_json, read_json, utc_now

MANIFEST_VERSION = 3
QUALITY_ALGORITHM_VERSION = "quality-v3"
OCR_COORDINATE_TOLERANCE = 1.02

IMAGE_KINDS = frozenset({"cover", "illustration"})
# These pages are skipped before OCR based on their filename.
HINT_SKIP_KINDS = frozenset({"cover", "illustration", "toc", "copyright", "blank"})
# These pages are not translated and not inserted into the Markdown book.
SKIP_OUTPUT_KINDS = frozenset({"toc", "copyright", "blank"})


def _wildcard_match(name: str, token: str) -> bool:
    """Match a case-folded file stem; only ``*`` and ``?`` are wildcards."""

    pattern = "".join(
        ".*" if char == "*" else "." if char == "?" else re.escape(char)
        for char in token
    )
    return re.fullmatch(pattern, name, flags=re.DOTALL) is not None


def _contains_hint(name: str, token: str) -> bool:
    folded = token.casefold()
    if "*" in folded or "?" in folded:
        return _wildcard_match(name, folded)
    if folded.isascii():
        return bool(re.search(rf"(?<![a-z]){re.escape(folded)}(?![a-z])", name))
    return folded in name


def _hint_mapping(
    hints: FilenameHintsConfig | Mapping[str, Sequence[str]] | None,
) -> Mapping[str, Sequence[str]]:
    if hints is None:
        return default_filename_hints()
    if isinstance(hints, FilenameHintsConfig):
        return hints.as_dict()
    return hints


def hint_page_kind(
    filename: str,
    index: int,
    hints: FilenameHintsConfig | Mapping[str, Sequence[str]] | None = None,
) -> tuple[str, str]:
    """Return a filename-based page kind using the configured filter words.

    ``hints`` is normally ``AppConfig.filename_hints``.  ``None`` uses the
    built-in defaults so existing callers keep the historical behaviour.
    """

    lowered = Path(filename).stem.casefold()
    mapping = _hint_mapping(hints)
    for kind in FILENAME_HINT_KINDS:
        for raw_token in mapping.get(kind, ()) or ():
            token = str(raw_token).strip()
            if token and _contains_hint(lowered, token):
                return kind, f"filename suggests {kind} ({token})"
    if index == 1:
        return "cover", "first page fallback"
    return "unknown", "awaiting OCR"


def ocr_signature(config: AppConfig) -> dict[str, Any]:
    return {
        "backend": "ndlocr48",
        "algorithm": NDLOCR48_ALGORITHM_VERSION,
    }


def quality_signature(config: AppConfig) -> dict[str, Any]:
    return {
        "algorithm": QUALITY_ALGORITHM_VERSION,
        "confidence_threshold": round(config.ocr.confidence_threshold, 4),
        "text_ratio_threshold": round(config.ocr.text_ratio_threshold, 4),
        "min_reference_chars": config.ocr.min_reference_chars,
    }


def _new_page(image: BookImage, hint_kind: str, hint_reason: str) -> dict[str, Any]:
    ocr_status = "skipped" if hint_kind in HINT_SKIP_KINDS else "pending"
    export_status = (
        "included"
        if hint_kind in IMAGE_KINDS
        else "omitted"
        if hint_kind in SKIP_OUTPUT_KINDS
        else "pending"
    )
    error = str(getattr(image, "error", "") or "").strip()
    return {
        "index": image.index,
        "filename": image.filename,
        "hint_kind": hint_kind,
        "kind": hint_kind,
        "kind_reason": hint_reason,
        "width": image.width,
        "height": image.height,
        "sha256": image.sha256,
        "ink_ratio": image.ink_ratio,
        "color_ratio": image.color_ratio,
        "ocr_status": "error" if error else ocr_status,
        "ocr_error": error,
        "writing_mode": "",
        "ruby_count": 0,
        "raw_box_count": 0,
        "box_count": 0,
        "char_count": 0,
        "mean_confidence": None,
        "text_density": None,
        "text_plausibility": None,
        "line_min_confidence": None,
        "low_confidence_line_count": 0,
        "decoration_line_count": 0,
        "suspicious_lines": [],
        "ocr_retry_status": "",
        "retry_reasons": [],
        "retry_blocking_reasons": [],
        "retry_variant": "",
        "review_accepted": False,
        "export_status": "failed" if error else export_status,
        "failure_stage": "preflight" if error else "",
        "failure_reason": error,
    }


def create_manifest(input_dir: Path, images: list[BookImage], config: AppConfig) -> dict[str, Any]:
    pages = []
    for image in images:
        hint_kind, hint_reason = hint_page_kind(
            image.filename, image.index, config.filename_hints
        )
        pages.append(_new_page(image, hint_kind, hint_reason))
    now = utc_now()
    return {
        "version": MANIFEST_VERSION,
        "input_dir": str(Path(input_dir).resolve()),
        "page_count": len(pages),
        "created_at": now,
        "updated_at": now,
        "ocr_signature": ocr_signature(config),
        "quality_signature": quality_signature(config),
        "pages": pages,
    }


def _reset_ocr_page(page: dict[str, Any]) -> None:
    hint_kind = page.get("hint_kind", "unknown")
    page["kind"] = hint_kind
    page["kind_reason"] = page.get("kind_reason", "") if hint_kind not in {"unknown"} else "awaiting OCR"
    page["ocr_status"] = "skipped" if hint_kind in HINT_SKIP_KINDS else "pending"
    page["ocr_error"] = ""
    page["writing_mode"] = ""
    page["ruby_count"] = 0
    page["raw_box_count"] = 0
    page["box_count"] = 0
    page["char_count"] = 0
    page["mean_confidence"] = None
    page["text_density"] = None
    page["text_plausibility"] = None
    page["line_min_confidence"] = None
    page["low_confidence_line_count"] = 0
    page["decoration_line_count"] = 0
    page["suspicious_lines"] = []
    _reset_quality_page(page)
    page["failure_stage"] = ""
    page["failure_reason"] = ""
    page["export_status"] = (
        "included"
        if hint_kind in IMAGE_KINDS
        else "omitted"
        if hint_kind in SKIP_OUTPUT_KINDS
        else "pending"
    )


def _reset_quality_page(page: dict[str, Any]) -> None:
    page["ocr_retry_status"] = ""
    page["retry_reasons"] = []
    page["retry_blocking_reasons"] = []
    page["retry_variant"] = ""
    page["review_accepted"] = False


def mark_page_failed(page: dict[str, Any], stage: str, reason: str) -> None:
    """Record a page failure visibly; callers decide whether to continue."""

    page["failure_stage"] = str(stage or "unknown")
    page["failure_reason"] = str(reason or "未知错误")
    page["export_status"] = "failed"
    if stage in {"ocr", "preflight"}:
        page["ocr_status"] = "error"
        page["ocr_error"] = str(reason or "未知错误")


def clear_page_failure(page: dict[str, Any]) -> None:
    page["failure_stage"] = ""
    page["failure_reason"] = ""
    page["ocr_error"] = ""
    page["export_status"] = (
        "included"
        if page.get("kind") in IMAGE_KINDS
        else "omitted"
        if page.get("kind") in SKIP_OUTPUT_KINDS
        else "pending"
    )


def _upgrade_page_v2(page: dict[str, Any]) -> None:
    kind = str(page.get("kind", "unknown"))
    page.setdefault(
        "export_status",
        "included"
        if kind in IMAGE_KINDS
        else "omitted"
        if kind in SKIP_OUTPUT_KINDS
        else "pending",
    )
    page.setdefault("failure_stage", "")
    page.setdefault("failure_reason", "")


def migrate_manifest(manifest: dict[str, Any]) -> bool:
    """Upgrade a v2 manifest in place; return True when fields were added."""

    changed = False
    version = manifest.get("version")
    if version == 2:
        for page in manifest.get("pages", []):
            if isinstance(page, dict):
                _upgrade_page_v2(page)
                changed = True
        manifest["version"] = MANIFEST_VERSION
        manifest["migrated_from"] = 2
    elif version == MANIFEST_VERSION:
        for page in manifest.get("pages", []):
            if isinstance(page, dict):
                before = len(page)
                _upgrade_page_v2(page)
                changed = changed or len(page) != before
    return changed


def validate_cached_ocr(manifest: dict[str, Any], raw_dir: Path) -> int:
    """Invalidate missing/failed cache pages and impossible OCR coordinates."""

    invalidated = 0
    for page in manifest.get("pages", []):
        # Unreadable source files stay visibly failed until the file is fixed;
        # they must not be retried as if a readable page had a transient OCR
        # error. Other error pages are reset and retried on the next run.
        if page.get("failure_stage") == "preflight":
            continue
        if page.get("failure_stage") == "retry" and page.get("ocr_status") == "done":
            raw_path = Path(raw_dir) / f"page_{int(page['index']):04d}.json"
            if raw_path.exists():
                clear_page_failure(page)
                _reset_quality_page(page)
                invalidated += 1
                continue
        if page.get("ocr_status") == "error":
            _reset_ocr_page(page)
            invalidated += 1
            continue
        if page.get("ocr_status") != "done":
            continue
        raw_path = Path(raw_dir) / f"page_{int(page['index']):04d}.json"
        if not raw_path.exists():
            _reset_ocr_page(page)
            invalidated += 1
            continue
        if _raw_coordinates_out_of_bounds(raw_path, page):
            _reset_ocr_page(page)
            invalidated += 1
    return invalidated


def _raw_coordinates_out_of_bounds(
    raw_path: Path,
    page: dict[str, Any],
) -> bool:
    """Detect OCR polygons that cannot belong to the original page size.

    Older retry runs stored coordinates from 2x enhanced images directly in
    ``ocr_raw``.  Those caches must not be reused as if they were original
    page coordinates, because margin stripping would delete body text.
    """

    try:
        width = float(page.get("width"))
        height = float(page.get("height"))
    except (TypeError, ValueError):
        return False
    if width <= 0 or height <= 0:
        return False
    data = read_json(raw_path, default=None)
    if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
        return False
    max_x = width * OCR_COORDINATE_TOLERANCE
    max_y = height * OCR_COORDINATE_TOLERANCE
    for line in data["lines"]:
        if not isinstance(line, dict) or not isinstance(line.get("points"), list):
            continue
        for point in line["points"]:
            if not isinstance(point, (list, tuple)) or len(point) < 2:
                continue
            try:
                x = float(point[0])
                y = float(point[1])
            except (TypeError, ValueError):
                continue
            if x < -max_x * 0.02 or y < -max_y * 0.02 or x > max_x or y > max_y:
                return True
    return False


def reuse_compatibility_error(
    manifest: object,
    images: list[BookImage],
    config: AppConfig,
    *,
    raw_dir: Path | None = None,
) -> str:
    """Explain why cached OCR cannot be reused without any mutation."""

    if not isinstance(manifest, dict) or manifest.get("version") not in {2, MANIFEST_VERSION}:
        return "没有可复用的 OCR 清单（需先正常运行一次 OCR）"
    pages = manifest.get("pages")
    if not isinstance(pages, list) or len(pages) != len(images):
        return "图片数量与已有 OCR 清单不一致"
    for page, image in zip(pages, images):
        if (
            not isinstance(page, dict)
            or page.get("index") != image.index
            or page.get("filename") != image.filename
            or page.get("sha256") != image.sha256
        ):
            return "图片列表或图片内容与已有 OCR 清单不一致"
    if manifest.get("ocr_signature") != ocr_signature(config):
        return "OCR 相关配置已变化，已有 OCR 缓存不再兼容"
    if manifest.get("quality_signature") != quality_signature(config):
        return "OCR 质量复核配置已变化，需重新评估后才能复用"
    for page, image in zip(pages, images):
        hint_kind, _reason = hint_page_kind(
            image.filename, image.index, config.filename_hints
        )
        if page.get("hint_kind") != hint_kind:
            return "文件名过滤词库已变化，页面分类需要先正常运行一次刷新"
    for page in pages:
        if (
            page.get("ocr_status") == "done"
            and page.get("export_status") != "failed"
            and not str(page.get("ocr_retry_status", "")).strip()
        ):
            return "OCR 已完成但质量复核流程尚未结束（上次可能在重试阶段被中断），请先正常重跑一次"
    if raw_dir is not None:
        for page in pages:
            if page.get("ocr_status") != "done" or page.get("export_status") == "failed":
                continue
            raw_path = Path(raw_dir) / f"page_{int(page['index']):04d}.json"
            if not raw_path.exists():
                return f"第 {int(page['index'])} 页缺少 OCR 缓存"
            if _raw_coordinates_out_of_bounds(raw_path, page):
                return (
                    f"第 {int(page['index'])} 页的 OCR 缓存坐标超出原图范围，"
                    "疑似旧版 OCR 坐标未还原；请先正常运行一次重新识别该页"
                )
    return ""


def prepare_manifest(
    path: Path,
    input_dir: Path,
    images: list[BookImage],
    config: AppConfig,
    *,
    force_ocr: bool = False,
) -> dict[str, Any]:
    """Load a compatible manifest or rebuild/invalidate as needed."""

    existing = read_json(path, default=None)
    current_ocr_sig = ocr_signature(config)
    current_quality_sig = quality_signature(config)
    if (
        not isinstance(existing, dict)
        or existing.get("version") not in {2, MANIFEST_VERSION}
        or not isinstance(existing.get("pages"), list)
        or len(existing["pages"]) != len(images)
        or any(
            not isinstance(page, dict)
            or page.get("index") != image.index
            or page.get("filename") != image.filename
            for page, image in zip(existing["pages"], images)
        )
    ):
        manifest = create_manifest(input_dir, images, config)
        save_manifest(path, manifest)
        return manifest

    manifest = existing
    migrate_manifest(manifest)
    # Reconcile page by page: replacing one bad/changed image must not throw
    # away OCR caches for every other page. Added/removed files still rebuild.
    for position, (page, image) in enumerate(zip(manifest["pages"], images)):
        hint_kind, hint_reason = hint_page_kind(
            image.filename, image.index, config.filename_hints
        )
        if page.get("sha256") != image.sha256:
            manifest["pages"][position] = _new_page(image, hint_kind, hint_reason)
        elif page.get("hint_kind") != hint_kind:
            # Filename classification rules can be improved across versions
            # (for example, new ``fmatter`` image pages). Reclassify only the
            # affected page so old books pick up the change without losing
            # other pages' OCR caches.
            manifest["pages"][position] = _new_page(image, hint_kind, hint_reason)
        elif getattr(image, "error", ""):
            mark_page_failed(manifest["pages"][position], "preflight", image.error)
    manifest["input_dir"] = str(Path(input_dir).resolve())
    manifest["page_count"] = len(manifest["pages"])
    old_ocr_sig = manifest.get("ocr_signature")
    old_quality_sig = manifest.get("quality_signature")
    ocr_changed = old_ocr_sig != current_ocr_sig
    quality_changed = old_quality_sig != current_quality_sig

    if force_ocr or ocr_changed:
        for page, image in zip(manifest["pages"], images):
            _reset_ocr_page(page)
            if getattr(image, "error", ""):
                mark_page_failed(page, "preflight", image.error)
    elif quality_changed:
        for page in manifest["pages"]:
            if page.get("export_status") == "failed":
                continue
            if page.get("hint_kind") not in HINT_SKIP_KINDS or page.get("ocr_status") == "done":
                _reset_quality_page(page)

    manifest["ocr_signature"] = current_ocr_sig
    manifest["quality_signature"] = current_quality_sig
    if manifest.get("migrated_from") == 2:
        manifest.pop("migrated_from", None)
    save_manifest(path, manifest)
    return manifest


def load_manifest(path: Path) -> dict[str, Any] | None:
    data = read_json(path, default=None)
    if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
        return None
    return data


def save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = utc_now()
    atomic_write_json(path, manifest)
