"""Local engine: NDLOCR-Lite page detection/layout + 48px line recognition.

This is the only supported local OCR engine.  The managed ``ndlocr48``
environment contains NDLOCR-Lite's detector plus PyTorch for the 48px AR
recognizer.  Detection stays on ONNX Runtime CPU; recognition uses CUDA when
the isolated PyTorch build can see a compatible GPU, otherwise it falls back
to CPU.  See ``scripts/install_ndlocr48.py``.

The parent process only talks to a small worker process over JSON lines; no
NDLOCR or manga-image-translator code is copied into this repository.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT
from .errors import PipelineCancelled
from .ocr_engine import OcrEngineError, OcrLine

NDLOCR48_ALGORITHM_VERSION = (
    "ndlocr-lite/2.0.0/deim-261124"
    "+manga-image-translator/35bb0de/ocr48-ar-29daa46"
)
NDLOCR48_RECOGNITION_VERSION = "manga-image-translator-35bb0de/ocr48-ar"
LogCallback = Callable[[str], None]


class NDLOCR48EngineError(OcrEngineError):
    pass


class NDLOCR48WorkerError(NDLOCR48EngineError):
    """Engine-level failure (crash, timeout, unusable process).

    Page-local recognition failures stay plain ``NDLOCR48EngineError`` and may
    be skipped with ``continue_on_page_error``.  A dead or timed-out worker is
    different: continuing to feed it would only repeat the same failure, so the
    pipeline stops the OCR pass and closes every sibling worker.
    """

    engine_fatal = True


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def default_ndlocr48_venv() -> Path:
    return PROJECT_ROOT / ".cache" / "ndlocr48-venv"


def default_ocr48_model_dir() -> Path:
    override = os.environ.get("NOVEL_TRANSLATOR_OCR48_MODEL_DIR", "").strip()
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    return PROJECT_ROOT / ".cache" / "ocr48-models"


def default_ocr48_upstream_dir() -> Path:
    override = os.environ.get("NOVEL_TRANSLATOR_OCR48_UPSTREAM_DIR", "").strip()
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override)))
    return PROJECT_ROOT / ".cache" / "ocr48-upstream"


def resolve_ndlocr48_python(explicit: str = "") -> Path | None:
    """Resolve the managed/overridden combined NDLOCR+48px venv Python."""

    candidates: list[Path] = []
    overrides = False
    if str(explicit or "").strip():
        overrides = True
        raw = Path(os.path.expandvars(os.path.expanduser(str(explicit).strip())))
        candidates.append(raw)
        if raw.is_dir():
            candidates.append(_venv_python(raw))
    env_path = os.environ.get("NOVEL_TRANSLATOR_NDLOCR48_PYTHON", "").strip()
    if env_path:
        overrides = True
        raw = Path(os.path.expandvars(os.path.expanduser(env_path)))
        candidates.append(raw)
        if raw.is_dir():
            candidates.append(_venv_python(raw))
    if not overrides:
        candidates.append(_venv_python(default_ndlocr48_venv()))
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def normalize_ocr48_device(value: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in {"auto", "cpu", "cuda"}:
        return "auto"
    return normalized


def lines_from_ndlocr_json(payload: Any) -> list[OcrLine]:
    """Convert the worker/CLI JSON line objects into OcrLine values."""

    if not isinstance(payload, list):
        return []
    lines: list[OcrLine] = []
    for source_index, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        if "isTextline" in item and str(item.get("isTextline")).lower() != "true":
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        points: list[tuple[float, float]] = []
        raw_box = item.get("boundingBox") or []
        if isinstance(raw_box, list):
            for point in raw_box:
                if isinstance(point, (list, tuple)) and len(point) >= 2:
                    try:
                        points.append((float(point[0]), float(point[1])))
                    except (TypeError, ValueError):
                        points = []
                        break
        score: float | None = None
        raw_score = item.get("confidence")
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
            score = float(raw_score)
        # NDLOCR labels most page numbers as folio blocks and omits them, but
        # a few slip through as same-page "line" detections.  They are short
        # standalone digits with low recognition confidence; dropping only
        # that narrow case avoids turning page numbers into Markdown headings.
        if text.isdigit() and len(text) <= 3 and (score is None or score < 0.82):
            continue
        # Keep the layout backend's own order: NDLOCR-Lite already applies
        # reading-order analysis to these line objects, so the UI must not
        # re-sort them globally by geometry.
        lines.append(
            OcrLine(
                text=text,
                score=score,
                points=points,
                source_index=source_index,
            )
        )
    return lines


class NDLOCR48OcrEngine:
    """Thread-safe engine for one persistent shared-model OCR worker.

    The worker always loads exactly one detector and one 48px model.  Several
    page lanes may call :meth:`recognize` concurrently; requests are correlated
    by id and each caller waits on its own response queue.  Inside the worker,
    detection/layout runs in one thread and 48px recognition in another, so lane
    2 overlaps CPU detection of one page with GPU recognition of another.
    """

    def __init__(
        self,
        *,
        python_executable: Path,
        device: str = "auto",
        timeout_seconds: int = 300,
        ready_timeout_seconds: int = 900,
        stop_event: Any | None = None,
        on_log: LogCallback | None = None,
        worker_path: Path | None = None,
    ) -> None:
        self.python_executable = Path(python_executable)
        self.device = normalize_ocr48_device(device)
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.ready_timeout_seconds = max(1, int(ready_timeout_seconds))
        self.stop_event = stop_event
        self.on_log = on_log
        self.display_name = "NDLOCR-Lite 检测 + 48px 识别"
        self.install_hint = "scripts/install_ndlocr48.py"
        self.worker_path = Path(
            worker_path or Path(__file__).with_name("ndlocr48_worker.py")
        )
        if not self.python_executable.is_file():
            raise NDLOCR48EngineError(
                f"未找到 {self.display_name} 运行环境：{self.python_executable}"
            )
        if not self.worker_path.is_file():
            raise NDLOCR48EngineError(f"缺少 {self.display_name} 桥接脚本：{self.worker_path}")
        self._pending: dict[int, queue.Queue[Any]] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._closed_lock = threading.Lock()
        self._reader_dead = False
        self._ready_queue: queue.Queue[Any] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=30)
        self._next_id = 0
        self._closed = False
        self.actual_device = ""
        self._proc = self._start_worker()
        self._reader_thread = threading.Thread(
            target=self._read_responses, name="ndlocr48-reader", daemon=True
        )
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._read_stderr, name="ndlocr48-stderr", daemon=True
        )
        self._stderr_thread.start()
        try:
            self._wait_ready()
        except BaseException:
            self.close()
            raise

    def _start_worker(self) -> subprocess.Popen[str]:
        command = [
            str(self.python_executable),
            "-u",
            str(self.worker_path),
            "--device",
            self.device,
        ]
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # The JSON-lines channel is UTF-8 on both ends.  On non-UTF-8 Windows
        # locales a child Python otherwise writes its pipe in the ANSI code
        # page (e.g. cp936), which corrupts Japanese text in test doubles or
        # any worker that does not reconfigure its own streams.
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            return subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                env=env,
            )
        except OSError as exc:
            raise NDLOCR48EngineError(f"无法启动 {self.display_name}：{exc}") from exc

    def _read_responses(self) -> None:
        process = self._proc
        if process.stdout is None:
            self._fail_pending()
            return
        try:
            for raw in process.stdout:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    message = json.loads(raw)
                except ValueError:
                    message = {"ready": False, "error": f"worker 返回非法输出：{raw[:200]}"}
                if not isinstance(message, dict):
                    continue
                if "ready" in message:
                    self._ready_queue.put(message)
                    continue
                with self._pending_lock:
                    target = self._pending.get(message.get("id"))
                if target is not None:
                    target.put(message)
        finally:
            self._fail_pending()
            self._ready_queue.put(None)

    def _fail_pending(self) -> None:
        with self._pending_lock:
            self._reader_dead = True
            targets = list(self._pending.values())
        for target in targets:
            target.put(None)

    def _read_stderr(self) -> None:
        process = self._proc
        if process.stderr is None:
            return
        try:
            for raw in process.stderr:
                line = raw.strip()
                if line:
                    self._stderr_tail.append(line[:500])
        except (OSError, ValueError):
            pass

    def _stderr_hint(self) -> str:
        if not self._stderr_tail:
            return ""
        return "；stderr：" + " | ".join(list(self._stderr_tail)[-3:])

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + self.ready_timeout_seconds
        while True:
            if self.stop_event is not None and self.stop_event.is_set():
                raise PipelineCancelled("任务已停止")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NDLOCR48WorkerError(
                    f"{self.display_name} 初始化超时（{self.ready_timeout_seconds:.0f} 秒）"
                )
            try:
                message = self._ready_queue.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if message is None:
                code = self._proc.poll()
                raise NDLOCR48WorkerError(
                    f"{self.display_name} 工作进程已退出"
                    + (f"（退出码 {code}）" if code is not None else "")
                    + self._stderr_hint()
                )
            self.actual_device = str(message.get("device") or "")
            if not message.get("ready"):
                raise NDLOCR48EngineError(
                    f"{self.display_name} 初始化失败："
                    + str(message.get("error") or "未知错误")
                    + self._stderr_hint()
                    + f"。请确认已运行 {self.install_hint}，并检查模型下载缓存/网络。"
                )
            return

    def _wait_for(self, target: queue.Queue[Any], message_id: int) -> dict[str, Any]:
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            if self.stop_event is not None and self.stop_event.is_set():
                raise PipelineCancelled("任务已停止")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise NDLOCR48WorkerError(
                    f"{self.display_name} 响应超时（{self.timeout_seconds:.0f} 秒）"
                )
            try:
                message = target.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if message is None:
                code = self._proc.poll()
                raise NDLOCR48WorkerError(
                    f"{self.display_name} 工作进程已退出"
                    + (f"（退出码 {code}）" if code is not None else "")
                    + self._stderr_hint()
                )
            if not isinstance(message, dict):
                continue
            if message.get("id") != message_id:
                continue
            return message

    def recognize(self, image_path: Path) -> list[OcrLine]:
        if self._closed or self._proc.poll() is not None:
            raise NDLOCR48WorkerError(f"{self.display_name} 工作进程已关闭")
        target: queue.Queue[Any] = queue.Queue()
        with self._pending_lock:
            if self._closed or self._reader_dead:
                raise NDLOCR48WorkerError(f"{self.display_name} 工作进程已关闭")
            self._next_id += 1
            request_id = self._next_id
            self._pending[request_id] = target
        path = str(Path(image_path).resolve())
        request = {"id": request_id, "cmd": "ocr", "path": path}
        try:
            with self._write_lock:
                assert self._proc.stdin is not None
                self._proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                self._proc.stdin.flush()
            response = self._wait_for(target, request_id)
        except (OSError, ValueError) as exc:
            raise NDLOCR48WorkerError(
                f"无法向 {self.display_name} 发送请求：{exc}"
            ) from exc
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
        if not response.get("ok"):
            raise NDLOCR48EngineError(
                f"{self.display_name} 识别失败："
                + str(response.get("error") or "未知错误")
            )
        return lines_from_ndlocr_json(response.get("lines"))

    def close(self) -> None:
        with self._closed_lock:
            if self._closed:
                return
            self._closed = True
        process = self._proc
        try:
            if process.poll() is None and process.stdin is not None:
                process.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                process.stdin.flush()
        except (OSError, ValueError):
            pass
        # Wake callers immediately; the worker may be mid-page and is not
        # allowed to keep a cancelled/failed pipeline waiting for it.
        self._fail_pending()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass
