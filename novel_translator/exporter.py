"""Markdown export with illustrations copied into a portable assets folder."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .document import Document, render_markdown
from .utils import atomic_write_text


class ExportError(RuntimeError):
    pass


@dataclass
class ExportResult:
    jp_markdown: Path
    zh_markdown: Path | None
    assets_dir: Path | None
    asset_count: int
    stale_translation: Path | None = None


def _copy_or_convert_image(source: Path, destination_stem: Path) -> Path:
    suffix = source.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        destination = destination_stem.with_suffix(".jpg")
        shutil.copyfile(source, destination)
        return destination
    if suffix in {".png", ".webp"}:
        destination = destination_stem.with_suffix(suffix)
        shutil.copyfile(source, destination)
        return destination
    # BMP/TIFF are not reliably rendered by Markdown viewers; normalise to PNG.
    destination = destination_stem.with_suffix(".png")
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened)
        if image.mode in {"RGBA", "LA", "P"}:
            image = image.convert("RGBA")
        else:
            image = image.convert("RGB")
        image.save(destination, format="PNG")
    return destination


def _reset_assets_dir(assets_dir: Path) -> None:
    if not assets_dir.exists():
        return
    if assets_dir.is_symlink() or assets_dir.is_file():
        assets_dir.unlink()
        return
    shutil.rmtree(assets_dir)


def export_book(
    document: Document,
    output_dir: Path,
    stem: str,
    *,
    include_translation: bool,
) -> ExportResult:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    if not document.items:
        raise ExportError("没有可导出的正文或插图")
    if include_translation:
        missing = [block.block_id for block in document.text_blocks() if block.translated is None]
        if missing:
            raise ExportError(f"仍有 {len(missing)} 个文本块未翻译，不能导出中文 Markdown")

    assets_dirname = f"{stem}_assets"
    assets_dir = output_dir / assets_dirname
    _reset_assets_dir(assets_dir)
    image_blocks = document.image_blocks()
    image_links: dict[int, str] = {}
    if image_blocks:
        assets_dir.mkdir(parents=True, exist_ok=True)
        for item in image_blocks:
            destination_stem = assets_dir / f"page_{item.page_index:04d}_{item.kind}"
            try:
                destination = _copy_or_convert_image(item.source_path, destination_stem)
            except Exception as exc:  # noqa: BLE001
                raise ExportError(f"复制插图失败（第 {item.page_index} 页：{item.filename}）：{exc}") from exc
            image_links[item.page_index] = f"{assets_dirname}/{destination.name}"

    jp_text = render_markdown(document, translated=False, image_links=image_links)
    if not jp_text.strip():
        raise ExportError("没有可导出的正文或插图")
    jp_path = output_dir / f"{stem}_jp.md"
    atomic_write_text(jp_path, jp_text)

    zh_path: Path | None = None
    stale_translation: Path | None = None
    if include_translation:
        zh_text = render_markdown(document, translated=True, image_links=image_links)
        zh_path = output_dir / f"{stem}_zh.md"
        atomic_write_text(zh_path, zh_text)
    else:
        previous_zh = output_dir / f"{stem}_zh.md"
        if previous_zh.exists():
            stale_translation = output_dir / f"{stem}_zh.stale.md"
            previous_zh.replace(stale_translation)
    return ExportResult(
        jp_markdown=jp_path,
        zh_markdown=zh_path,
        assets_dir=assets_dir if image_blocks else None,
        asset_count=len(image_blocks),
        stale_translation=stale_translation,
    )
