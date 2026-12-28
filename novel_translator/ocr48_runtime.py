"""48px line-recognition runtime used inside the isolated local OCR venv.

The network definitions come from the pinned upstream
``manga-image-translator`` checkout downloaded by
``scripts/install_ndlocr48.py``.  This module intentionally keeps PyTorch and
OpenCV imports inside functions so the main application environment (which
does not install PyTorch) can still import configuration/status helpers.
"""

from __future__ import annotations

import hashlib
import importlib.util
import math
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple, Union

import numpy as np

UPSTREAM_REPOSITORY = "https://github.com/zyddnys/manga-image-translator"
UPSTREAM_COMMIT = "35bb0de1effe55e795188c072655808dad1b14c7"
UPSTREAM_FILES: tuple[tuple[str, str], ...] = (
    (
        "xpos_relative_position.py",
        "27420e6068ab687a084878a4be6c59a245290927fd51057dc9f65838e24e694f",
    ),
    (
        "model_48px.py",
        "6f5a8aee4af67223f2b11a9421dd873a18ce78d2deebd6a75be81b5db18ae453",
    ),
)
MODEL_FILES: tuple[tuple[str, str, int], ...] = (
    (
        "ocr_ar_48px.ckpt",
        "29daa46d080818bb4ab239a518a88338cbccff8f901bef8c9db191a7cb97671d",
        204290192,
    ),
    (
        "alphabet-all-v7.txt",
        "f5722368146aa0fbcc9f4726866e4efc3203318ebb66c811d8cbbe915576538a",
        186651,
    ),
)
MODEL_INPUT_HEIGHT = 48


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path: Path, expected_hash: str, expected_size: int | None = None) -> bool:
    try:
        if expected_size is not None and Path(path).stat().st_size != expected_size:
            return False
        return sha256_file(path) == expected_hash.lower()
    except OSError:
        return False


def _load_xpos(upstream_dir: Path):
    source = Path(upstream_dir) / "xpos_relative_position.py"
    spec = importlib.util.spec_from_file_location("_ocr48_xpos", source)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 48px OCR 的 XPOS 定义：{source}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.XPOS


def _load_ocr_class(upstream_dir: Path):
    source_path = Path(upstream_dir) / "model_48px.py"
    source = source_path.read_text(encoding="utf-8")
    # The upstream file also contains the manga-translator page wrapper, which
    # pulls in detection/config/bubble-filter modules we do not need.  Execute
    # only the reviewed network/inference section, pinned by file hash in the
    # installer.  This keeps NDLOCR-Lite's detector/layout pipeline as the page
    # front-end while replacing only line recognition.
    start = source.index("class ConvNeXtBlock")
    end_marker = "\ndef test_LocalViT_FeatureExtractor"
    end = source.find(end_marker, start)
    if end < 0:
        end = len(source)
    namespace = {
        "__name__": "_ocr48_model_defs",
        "math": math,
        "defaultdict": defaultdict,
        "Callable": Callable,
        "List": List,
        "Optional": Optional,
        "Tuple": Tuple,
        "Union": Union,
        "np": np,
        "XPOS": _load_xpos(upstream_dir),
    }
    # Keep third-party imports entirely inside the isolated OCR venv.
    import einops  # type: ignore
    import torch  # type: ignore

    namespace.update(
        {
            "einops": einops,
            "torch": torch,
            "nn": torch.nn,
            "F": torch.nn.functional,
        }
    )
    exec(compile(source[start:end], str(source_path), "exec"), namespace)
    return namespace["OCR"]


def resolve_device(requested: str = "auto") -> str:
    import torch  # type: ignore

    value = str(requested or "auto").strip().lower()
    if value == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if value == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("指定了 CUDA，但当前 PyTorch 环境无法使用 CUDA")
        return "cuda"
    if value != "cpu":
        raise ValueError(f"未知 OCR48 设备：{requested!r}")
    return "cpu"


def load_model(model_dir: Path, upstream_dir: Path, device: str = "cpu"):
    import torch  # type: ignore

    model_dir = Path(model_dir)
    for filename, expected_hash, expected_size in MODEL_FILES:
        path = model_dir / filename
        if not verify_file(path, expected_hash, expected_size):
            raise RuntimeError(
                f"48px OCR 模型文件缺失或校验失败：{path}；"
                "请运行 python scripts/install_ndlocr48.py"
            )
    for filename, expected_hash in UPSTREAM_FILES:
        path = Path(upstream_dir) / filename
        if not verify_file(path, expected_hash):
            raise RuntimeError(
                f"48px OCR 上游代码缺失或校验失败：{path}；"
                "请重新运行 python scripts/install_ndlocr48.py"
            )

    dictionary_path = model_dir / "alphabet-all-v7.txt"
    dictionary = [
        line[:-1]
        for line in dictionary_path.read_text(encoding="utf-8").splitlines(
            keepends=True
        )
        if line
    ]
    model = _load_ocr_class(upstream_dir)(dictionary, 768)
    state = torch.load(
        model_dir / "ocr_ar_48px.ckpt",
        map_location="cpu",
        weights_only=True,
    )
    if isinstance(state, dict) and "state_dict" in state:
        state = state["state_dict"]
    cleaned = {
        (key[6:] if key.startswith("model.") else key): value
        for key, value in state.items()
    }
    model.load_state_dict(cleaned)
    model.eval()
    selected = resolve_device(device)
    if selected != "cpu":
        model = model.to(selected)
    return model


def crop_line_image(region: np.ndarray, pad: int = 2) -> np.ndarray:
    """Pad a tight NDLOCR line box slightly and orient vertical text."""
    import cv2  # type: ignore

    image = np.asarray(region)
    if image.ndim != 3 or image.shape[2] < 3:
        raise ValueError(f"48px OCR 需要 RGB/三通道文本行图像，实际形状：{image.shape}")
    image = image[:, :, :3]
    if pad > 0:
        image = np.pad(
            image,
            ((pad, pad), (pad, pad), (0, 0)),
            mode="constant",
            constant_values=255,
        )
    if image.shape[0] > image.shape[1]:
        image = cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


def crop_line_from_page(
    image: np.ndarray, points: list[list[float]], pad: int = 2
) -> np.ndarray:
    """Crop an axis-aligned box from the full page, keeping scan pixels in the
    small border (matching the benchmark protocol), then orient vertical text."""
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    height, width = image.shape[:2]
    x0 = max(0, int(np.floor(min(xs))) - pad)
    y0 = max(0, int(np.floor(min(ys))) - pad)
    x1 = min(width, int(np.ceil(max(xs))) + pad)
    y1 = min(height, int(np.ceil(max(ys))) + pad)
    region = image[y0:y1, x0:x1]
    return crop_line_image(region, pad=0)


def prepare_batch(regions: list[np.ndarray]) -> tuple[Any, list[int]]:
    import cv2  # type: ignore
    import torch  # type: ignore

    images: list[np.ndarray] = []
    widths: list[int] = []
    for region in regions:
        height, width = region.shape[:2]
        new_width = max(4, int(round(width * float(MODEL_INPUT_HEIGHT) / max(height, 1))))
        resized = cv2.resize(
            region,
            (new_width, MODEL_INPUT_HEIGHT),
            interpolation=cv2.INTER_AREA if new_width < width else cv2.INTER_CUBIC,
        )
        normalized = (resized.astype(np.float32) - 127.5) / 127.5
        widths.append(new_width)
        images.append(normalized)
    canvas_width = ((max(widths) + 15) // 16) * 16
    batch = np.full(
        (len(images), MODEL_INPUT_HEIGHT, canvas_width, 3), -1.0, dtype=np.float32
    )
    for index, (image, width) in enumerate(zip(images, widths)):
        batch[index, :, :width, :] = image
    tensor = torch.from_numpy(batch).permute(0, 3, 1, 2).contiguous()
    return tensor, widths


def decode_tokens(model: Any, token_ids: Any, score: float) -> tuple[str, float]:
    chars: list[str] = []
    for raw_id in token_ids.tolist():
        token = model.dictionary[int(raw_id)]
        if token == "<S>":
            continue
        if token == "</S>":
            break
        chars.append(" " if token == "<SP>" else token)
    return "".join(chars).strip(), float(score)


def _recognize_prepared(
    model: Any,
    prepared: list[np.ndarray],
    chunk_size: int = 16,
) -> list[tuple[str, float]]:
    if not prepared:
        return []
    import torch  # type: ignore

    device = next(model.parameters()).device
    results: list[tuple[str, float]] = []
    with torch.inference_mode():
        for offset in range(0, len(prepared), chunk_size):
            chunk = prepared[offset : offset + chunk_size]
            tensor, widths = prepare_batch(chunk)
            decoded = model.infer_beam_batch_tensor(
                tensor.to(device),
                widths,
                beams_k=5,
                max_seq_length=255,
            )
            results.extend(decode_tokens(model, item[0], item[1]) for item in decoded)
    return results


def recognize_page_lines(
    model: Any,
    image: np.ndarray,
    points_list: list[list[list[float]]],
    chunk_size: int = 16,
    pad: int = 2,
) -> list[tuple[str, float]]:
    prepared = [crop_line_from_page(image, points, pad=pad) for points in points_list]
    return _recognize_prepared(model, prepared, chunk_size=chunk_size)
