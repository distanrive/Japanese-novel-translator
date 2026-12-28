"""Image-folder discovery, natural sorting and page visual features."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .utils import natural_key

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")


class ImageFolderError(ValueError):
    pass


@dataclass
class BookImage:
    index: int
    path: Path
    filename: str
    sha256: str
    width: int
    height: int
    ink_ratio: float
    color_ratio: float
    error: str = ""


def scan_image_paths(input_dir: Path) -> list[Path]:
    input_dir = Path(input_dir)
    if not input_dir.exists():
        raise ImageFolderError(f"输入文件夹不存在：{input_dir}")
    if not input_dir.is_dir():
        raise ImageFolderError(f"输入路径不是文件夹：{input_dir}")
    paths = [
        child
        for child in input_dir.iterdir()
        if child.is_file()
        and child.suffix.lower() in IMAGE_SUFFIXES
        and not child.name.startswith("._")
    ]
    paths.sort(key=lambda p: (natural_key(p.name), p.name))
    if not paths:
        raise ImageFolderError(
            "输入文件夹第一层没有可识别的图片（支持 jpg/jpeg/png/webp/bmp/tif/tiff）。"
        )
    return paths


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_image(path: Path, index: int) -> BookImage:
    path = Path(path)
    digest = file_sha256(path)
    try:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened)
            width, height = image.size
            rgb = image.convert("RGB")
            rgb.thumbnail((160, 160), Image.Resampling.LANCZOS)
            pixels = np.asarray(rgb, dtype=np.float32)
    except Exception as exc:  # noqa: BLE001 - report which file failed
        raise ImageFolderError(f"无法读取图片：{path.name}（{exc}）") from exc
    gray = pixels @ np.asarray([0.299, 0.587, 0.114], dtype=np.float32)
    ink_ratio = float(np.mean(gray < 225.0))
    color_spread = pixels.max(axis=2) - pixels.min(axis=2)
    color_ratio = float(np.mean(color_spread > 28.0))
    return BookImage(
        index=index,
        path=path.resolve(),
        filename=path.name,
        sha256=digest,
        width=int(width),
        height=int(height),
        ink_ratio=round(ink_ratio, 6),
        color_ratio=round(color_ratio, 6),
    )


def _invalid_book_image(path: Path, index: int, error: str) -> BookImage:
    try:
        digest = file_sha256(path)
    except OSError:
        digest = ""
    return BookImage(
        index=index,
        path=path.resolve(),
        filename=path.name,
        sha256=digest,
        width=0,
        height=0,
        ink_ratio=0.0,
        color_ratio=0.0,
        error=error,
    )


def inspect_images(input_dir: Path, *, allow_invalid: bool = False) -> list[BookImage]:
    """Inspect every image; optionally keep unreadable pages as failed entries.

    Without ``allow_invalid`` all failures are collected first, so the user sees
    every bad file in one error instead of fixing them one at a time.
    """

    paths = scan_image_paths(Path(input_dir))
    images: list[BookImage] = []
    errors: list[str] = []
    for index, path in enumerate(paths, start=1):
        try:
            images.append(inspect_image(path, index))
        except Exception as exc:  # noqa: BLE001 - aggregate all unreadable pages
            detail = str(exc) if isinstance(exc, ImageFolderError) else f"无法读取图片：{path.name}（{exc}）"
            if path.exists() and path.stat().st_size == 0:
                detail = f"图片文件为空（0 字节）：{path.name}"
            if allow_invalid:
                images.append(_invalid_book_image(path, index, detail))
            else:
                errors.append(detail)
    if errors:
        raise ImageFolderError(
            "以下图片无法读取，未开始 OCR；请替换/删除这些文件，"
            "或在明确接受失败页报告时勾选“失败页跳过并继续”：\n- "
            + "\n- ".join(errors)
        )
    return images
