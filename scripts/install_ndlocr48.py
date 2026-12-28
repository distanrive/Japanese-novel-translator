"""Install the managed NDLOCR-Lite detector + 48px recognizer environment.

This creates a separate venv (default ``.cache/ndlocr48-venv``), installs
NDLOCR-Lite plus a pinned PyTorch build, and downloads:

* 48px OCR weights/dictionary from manga-image-translator (model code is
  GPL-3.0, weights are the upstream Modified MIT model license);
* the two pinned upstream source files needed by the isolated runtime;
* the NDLOCR-Lite detector ONNX weight (through NDLOCR-Lite's cache).

The managed OCR venv is always created from a persistent base Python (the
project ``.venv`` is itself a venv, so its base interpreter is used instead of
``sys.executable``).  The main application environment is never modified.

Usage::

    python scripts/install_ndlocr48.py
    python scripts/install_ndlocr48.py --device cpu
    python scripts/install_ndlocr48.py --device cuda
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from novel_translator.ocr48_runtime import (  # noqa: E402
    MODEL_FILES,
    UPSTREAM_COMMIT,
    UPSTREAM_FILES,
    UPSTREAM_REPOSITORY,
    verify_file,
)

DEFAULT_VENV = ROOT / ".cache" / "ndlocr48-venv"
DEFAULT_MODEL_DIR = ROOT / ".cache" / "ocr48-models"
DEFAULT_UPSTREAM_DIR = ROOT / ".cache" / "ocr48-upstream"
NDLOCR_VERSION = "2.0.0"
TORCH_VERSION = "2.14.1"
MODEL_RELEASE_URL = (
    "https://github.com/zyddnys/manga-image-translator/releases/download/beta-0.3/"
)
UPSTREAM_RAW_URL = (
    f"https://raw.githubusercontent.com/zyddnys/manga-image-translator/"
    f"{UPSTREAM_COMMIT}/"
)
UPSTREAM_PATHS = {
    "model_48px.py": "manga_translator/ocr/model_48px.py",
    "xpos_relative_position.py": "manga_translator/ocr/xpos_relative_position.py",
}


def _venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _persistent_base_python() -> Path:
    """Return the base interpreter used to create the isolated OCR venv.

    When the installer runs from the project ``.venv``, ``sys.executable``
    points into that disposable venv.  Always create the OCR venv from the
    persistent interpreter underneath it so deleting/recreating the main venv
    can never break the OCR environment's ``pyvenv.cfg`` home.
    """

    base_executable = str(getattr(sys, "_base_executable", "") or "").strip()
    if base_executable and Path(base_executable).is_file():
        return Path(base_executable).resolve()
    base_prefix = Path(sys.base_prefix)
    candidates = (
        base_prefix / "python.exe",
        base_prefix / "bin" / "python",
        base_prefix / "Scripts" / "python.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise RuntimeError(
        "无法确定持久 base Python（sys._base_executable 与 sys.base_prefix 均不可用）；"
        "请使用 Anaconda/Miniconda base 或独立的 Python 3.12 安装运行安装器。"
    )


def _driver_cuda_version() -> tuple[int, int] | None:
    try:
        result = subprocess.run(
            ["nvidia-smi"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", result.stdout or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _choose_device(requested: str) -> str:
    if requested != "auto":
        return requested
    version = _driver_cuda_version()
    if version is not None and version >= (12, 6):
        return "cuda"
    return "cpu"


def _download(url: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, suffix=".part", delete=False
        ) as output:
            temporary = Path(output.name)
            request = Request(url, headers={"User-Agent": "Japanese-Novel-Translator"})
            with urlopen(request, timeout=120) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _ensure_model_file(
    destination: Path,
    url: str,
    expected_hash: str,
    expected_size: int | None,
) -> None:
    if verify_file(destination, expected_hash, expected_size):
        print(f"已存在并通过校验：{destination}")
        return
    print(f"下载：{url}")
    _download(url, destination)
    if not verify_file(destination, expected_hash, expected_size):
        destination.unlink(missing_ok=True)
        raise RuntimeError(f"下载文件校验失败：{destination}")
    print(f"校验通过：{destination}")


def _run(command: list[str]) -> None:
    print("运行：" + " ".join(command))
    subprocess.run(command, check=True, cwd=str(ROOT))


def _install_python(venv: Path, python: Path, device: str, mirror: str) -> None:
    if not python.is_file():
        base_python = _persistent_base_python()
        print(f"创建独立虚拟环境：{venv}")
        print(f"创建 venv 使用的持久 base Python：{base_python}")
        _run([str(base_python), "-m", "venv", str(venv)])
    _run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip"])
    torch_suffix = "cu126" if device == "cuda" else "cpu"
    torch_index = (
        "https://download.pytorch.org/whl/cu126"
        if device == "cuda"
        else "https://download.pytorch.org/whl/cpu"
    )
    print(f"安装 PyTorch {TORCH_VERSION}+{torch_suffix}（独立环境，不改动主环境）...")
    _run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--index-url",
            torch_index,
            f"torch=={TORCH_VERSION}+{torch_suffix}",
        ]
    )
    packages = [
        f"ndlocr-lite=={NDLOCR_VERSION}",
        "einops>=0.8",
        "Pillow>=10",
        "numpy>=1.26",
    ]
    command = [
        str(python),
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
    ]
    if mirror:
        command.extend(["-i", mirror])
    command.extend(packages)
    _run(command)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="安装 NDLOCR-Lite 检测 + 48px 识别的独立本地环境"
    )
    parser.add_argument(
        "--venv",
        default=str(DEFAULT_VENV),
        help=f"虚拟环境目录（默认：{DEFAULT_VENV}）",
    )
    parser.add_argument(
        "--device",
        choices=["auto", "cpu", "cuda"],
        default="auto",
        help="PyTorch 构建：auto 在驱动 CUDA>=12.6 时用 cu126，否则 CPU",
    )
    parser.add_argument(
        "--mirror",
        default="",
        help="可选：传给非 PyTorch 依赖 pip -i 的镜像地址",
    )
    parser.add_argument(
        "--model-dir",
        default=str(DEFAULT_MODEL_DIR),
        help=f"48px 模型缓存目录（默认：{DEFAULT_MODEL_DIR}）",
    )
    parser.add_argument(
        "--upstream-dir",
        default=str(DEFAULT_UPSTREAM_DIR),
        help=f"固定提交的上游源码目录（默认：{DEFAULT_UPSTREAM_DIR}）",
    )
    args = parser.parse_args(argv)
    venv = Path(args.venv).expanduser().resolve()
    python = _venv_python(venv)
    model_dir = Path(args.model_dir).expanduser().resolve()
    upstream_dir = Path(args.upstream_dir).expanduser().resolve()
    device = _choose_device(args.device)
    if args.device == "auto":
        print(f"未指定设备；检测结果选择 PyTorch 构建：{device}")
    try:
        _install_python(venv, python, device, args.mirror)
        for filename, expected_hash, expected_size in MODEL_FILES:
            _ensure_model_file(
                model_dir / filename,
                MODEL_RELEASE_URL + filename,
                expected_hash,
                expected_size,
            )
        for filename, expected_hash in UPSTREAM_FILES:
            upstream_path = upstream_dir / filename
            _ensure_model_file(
                upstream_path,
                UPSTREAM_RAW_URL + UPSTREAM_PATHS[filename],
                expected_hash,
                None,
            )
        license_path = upstream_dir / "LICENSE"
        if not license_path.is_file():
            try:
                _download(UPSTREAM_RAW_URL + "LICENSE", license_path)
            except Exception as exc:  # noqa: BLE001 - notice download is best-effort
                print(f"无法下载上游 LICENSE（不影响运行）：{exc}")
        (upstream_dir / "UPSTREAM_SOURCE.txt").write_text(
            "Source repository: "
            + UPSTREAM_REPOSITORY
            + "\nCommit: "
            + UPSTREAM_COMMIT
            + "\nFiles: "
            + ", ".join(sorted(UPSTREAM_PATHS))
            + "\nModel license: upstream Modified MIT model license.\n"
            + "Code license: GPL-3.0 (see LICENSE).\n",
            encoding="utf-8",
        )
        _run(
            [
                str(python),
                "-c",
                "import torch, ocr, einops; "
                "from novel_translator import ocr48_runtime; "
                "print('torch', torch.__version__, 'cuda_available', torch.cuda.is_available())",
            ]
        )
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        print(f"安装失败：{exc}", file=sys.stderr)
        return 1
    print("NDLOCR-Lite 检测 + 48px 识别 安装完成。")
    print(f"虚拟环境：{venv}")
    print(f"48px 模型：{model_dir}")
    print(f"固定上游代码：{upstream_dir}")
    print(f"PyTorch 构建：{device}（若驱动不兼容，auto 模式会在运行时回退 CPU）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
