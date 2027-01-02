"""Status and one-click preparation for the NDLOCR+48px local OCR engine."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, AppConfig
from .errors import ModelPreparationError
from .ndlocr48_engine import (
    NDLOCR48OcrEngine,
    default_ndlocr48_venv,
    default_ocr48_model_dir,
    default_ocr48_upstream_dir,
    normalize_ocr48_device,
    resolve_ndlocr48_python,
)
from .ocr48_runtime import MODEL_FILES, UPSTREAM_FILES, verify_file

NDLOCR48_LABEL = "NDLOCR-Lite 检测 + 48px 识别"
NDLOCR48_VERSION = "NDLOCR-Lite 2.0.0 / 48px AR"
DETECTOR_FILENAME = "deim-s-1024x1024-261124.onnx"
DETECTOR_EXPECTED_SIZE = 40280965


def ndlocr_model_cache_dir() -> Path:
    """Mirror the cache location chosen by ndlocr-lite's model_download.py."""

    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Caches"
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return root / "ndlocr-lite" / "models" / "v2"


def _file_status(
    model_id: str,
    path: Path,
    *,
    expected_size: int | None = None,
    expected_hash: str | None = None,
) -> dict[str, Any]:
    state = "missing"
    errors: list[str] = []
    if path.is_file():
        if expected_hash:
            if verify_file(path, expected_hash, expected_size):
                state = "ready"
            else:
                state = "corrupt"
                errors.append(f"文件校验失败：{path.name}")
        elif expected_size is not None and path.stat().st_size != expected_size:
            state = "corrupt"
            errors.append(
                f"文件大小不符：{path.stat().st_size}，期望 {expected_size}"
            )
        else:
            state = "ready"
    return {
        "id": model_id,
        "title": path.name,
        "state": state,
        "target_dir": str(path),
        "errors": errors,
    }


def ocr48_status(config: AppConfig | None = None) -> dict[str, Any]:
    """Return a GUI-friendly, network-free status document."""

    cfg = config or AppConfig()
    python = resolve_ndlocr48_python(cfg.ocr.ndlocr48_python)
    model_dir = default_ocr48_model_dir()
    upstream_dir = default_ocr48_upstream_dir()
    detector_path = ndlocr_model_cache_dir() / DETECTOR_FILENAME
    models: list[dict[str, Any]] = []
    for filename, expected_hash, expected_size in MODEL_FILES:
        models.append(
            _file_status(
                f"ocr48/{filename}",
                model_dir / filename,
                expected_size=expected_size,
                expected_hash=expected_hash,
            )
        )
    for filename, expected_hash in UPSTREAM_FILES:
        models.append(
            _file_status(
                f"ocr48-source/{filename}",
                upstream_dir / filename,
                expected_hash=expected_hash,
            )
        )
    models.append(
        _file_status(
            "ndlocr-detector/" + DETECTOR_FILENAME,
            detector_path,
            expected_size=DETECTOR_EXPECTED_SIZE,
        )
    )
    models_ready = bool(models) and all(item["state"] == "ready" for item in models)
    env_ready = python is not None and python.is_file()
    messages: list[str] = []
    if not env_ready:
        messages.append(
            "未找到 NDLOCR+48px 运行环境；请在配置页点击“准备 OCR 环境与模型”或运行 "
            "python scripts/install_ndlocr48.py"
        )
    if env_ready and not models_ready:
        messages.append("NDLOCR+48px 模型或上游代码尚未下载完整；请在配置页点击“准备 OCR 环境与模型”。")
    if normalize_ocr48_device(cfg.ocr.ndlocr48_device) == "cuda" and not env_ready:
        messages.append("已指定 CUDA，但尚未创建包含 PyTorch 的独立运行环境。")
    return {
        "backend": "ndlocr48",
        "label": NDLOCR48_LABEL,
        "version": NDLOCR48_VERSION,
        "ready": env_ready and models_ready,
        "venv_ready": env_ready,
        "python": str(python or ""),
        "venv_dir": str(default_ndlocr48_venv()),
        "official_models_dir": str(model_dir),
        "source_dir": str(upstream_dir),
        "cache_root": str(model_dir),
        "device": normalize_ocr48_device(cfg.ocr.ndlocr48_device),
        "models": models,
        "messages": messages,
    }


def prepare_ndlocr48(config: AppConfig | None = None) -> dict[str, Any]:
    """Install the managed environment/models if needed and prove they load."""

    cfg = config or AppConfig()
    python = resolve_ndlocr48_python(cfg.ocr.ndlocr48_python)
    status = ocr48_status(cfg)
    ocr48_files_ready = all(
        item["state"] == "ready"
        for item in status["models"]
        if str(item["id"]).startswith("ocr48")
    )
    if python is None or not python.is_file() or not ocr48_files_ready:
        installer = PROJECT_ROOT / "scripts" / "install_ndlocr48.py"
        if not installer.is_file():
            raise ModelPreparationError(f"缺少 NDLOCR+48px 安装脚本：{installer}")
        command = [
            sys.executable,
            str(installer),
            "--device",
            normalize_ocr48_device(cfg.ocr.ndlocr48_device),
        ]
        if cfg.ocr.ndlocr48_python:
            override = Path(
                os.path.expandvars(os.path.expanduser(cfg.ocr.ndlocr48_python))
            )
            if override.is_file():
                override = override.parent.parent
            command.extend(["--venv", str(override)])
        try:
            result = subprocess.run(
                command,
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3600,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ModelPreparationError(f"安装 NDLOCR+48px 失败：{exc}") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[-1000:]
            raise ModelPreparationError(
                "安装 NDLOCR+48px 失败："
                + (detail or f"退出码 {result.returncode}")
            )
        python = resolve_ndlocr48_python(cfg.ocr.ndlocr48_python)
        if python is None:
            raise ModelPreparationError("按配置未找到 NDLOCR+48px 运行环境 Python")
    engine = None
    try:
        engine = NDLOCR48OcrEngine(
            python_executable=python,
            device=cfg.ocr.ndlocr48_device,
            timeout_seconds=120,
            ready_timeout_seconds=900,
        )
    except Exception as exc:  # noqa: BLE001 - readable preparation error
        raise ModelPreparationError(f"准备 NDLOCR+48px 模型失败：{exc}") from exc
    finally:
        if engine is not None:
            engine.close()
    return ocr48_status(cfg)
