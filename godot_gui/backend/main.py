"""Japanese Novel Translator - Godot GUI backend.

The Godot frontend and this process talk JSON over a local WebSocket.  This
process owns config.json (including the DPAPI-encrypted API key), queues book
folders and overlaps books at the OCR/cleanup boundary.  At most one worker
subprocess at a time may be in OCR or text cleanup; once that worker emits
``ocr_organized``, the next queued worker may start OCR while the previous one
continues with glossary generation, translation, merge and export.  Workers
are isolated Python processes so Stop can terminate the whole process tree and
release OCR/model resources cleanly.

Run manually for protocol debugging:
    python godot_gui/backend/main.py --port 8765

Godot normally starts this process automatically; see project.godot [backend].
"""

from __future__ import annotations

import os
import sys

# ---------------------------------------------------------------- 1. stdio self-redirect
# Godot's OS.create_process() may supply invalid stdio handles.  Redirect the
# standard descriptors to the log file before importing anything that touches
# sockets/ssl.  Only os/sys are used here on purpose.


def _flag_value(name: str) -> str:
    argv = sys.argv[1:]
    for index, arg in enumerate(argv):
        if arg.startswith(name + "="):
            return arg[len(name) + 1 :]
        if arg == name and index + 1 < len(argv):
            return argv[index + 1]
    return ""


def _fd_alive(fd: int) -> bool:
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


def _stdio_seems_usable() -> bool:
    if sys.stdout is None or sys.stderr is None:
        return False
    if not _fd_alive(1) or not _fd_alive(2):
        return False
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        return True
    except (OSError, ValueError):
        return False


def _redirect_stdio_early(log_path: str) -> bool:
    if not log_path or _stdio_seems_usable():
        return False
    try:
        parent = os.path.dirname(os.path.abspath(log_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        sys.stdin = open(0, "r", encoding="utf-8", errors="replace")
        sys.stdout = open(1, "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stderr = open(2, "w", encoding="utf-8", errors="replace", buffering=1)
        return True
    except OSError:
        return False


_LOG_PATH = _flag_value("--log-file")
_STDIO_TAKEN_OVER = _redirect_stdio_early(_LOG_PATH)

# ---------------------------------------------------------------- 2. imports

import argparse  # noqa: E402
import asyncio  # noqa: E402
import collections  # noqa: E402
import copy  # noqa: E402
import functools  # noqa: E402
import hashlib  # noqa: E402
import hmac  # noqa: E402
import importlib.metadata  # noqa: E402
import json  # noqa: E402
import platform  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
from urllib.parse import urlparse  # noqa: E402

import websockets  # noqa: E402
from websockets.exceptions import ConnectionClosed  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from novel_translator.api_client import list_api_models, test_api_connection  # noqa: E402
from novel_translator.api_providers import (  # noqa: E402
    DEFAULT_MAX_TOTAL_CONCURRENCY,
    ENABLED_PROVIDER_IDS,
    PROVIDERS,
    get_provider,
    model_max_total_concurrency,
    provider_env_vars,
    provider_payload,
    provider_requires_api_key,
    protocol_payload,
)
from novel_translator.config import (  # noqa: E402
    API_KEY_OVERRIDE_ENV,
    MERGE_API_KEY_ENV,
    AppConfig,
    ConfigError,
    backup_broken_config,
    clear_stored_api_key,
    default_filename_hints,
    environment_api_key,
    load_config,
    override_api_key,
    resolve_api_key,
    resolve_config_path,
    resolve_paragraph_merge_api_key,
    save_config,
    set_stored_api_key,
    stored_api_key,
    stored_api_key_status,
)
from novel_translator.concurrency import ConcurrencyCoordinator  # noqa: E402
from novel_translator.errors import ApiError, ModelPreparationError  # noqa: E402
from novel_translator.godot_events import (  # noqa: E402
    EVENT_OCR_ORGANIZED,
    EVENT_PREFIX,
)
from novel_translator.ndlocr48_setup import (  # noqa: E402
    ocr48_status,
    prepare_ndlocr48,
)
from novel_translator.paragraph_merge import (  # noqa: E402
    ParagraphMergeError,
    merge_api_settings,
)
from novel_translator.reasoning import reasoning_mode_payload  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SERVER_NAME = "novel-translator-backend"
BACKEND_VERSION = "1.0"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_LINGER_SEC = 5.0
DEFAULT_NO_CLIENT_TIMEOUT_SEC = 60.0
MAX_LOG_BYTES = 2 * 1024 * 1024
CONFIG_PATH = resolve_config_path()
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

_log_handle = None
_had_client = False
_exit_with_last_client = False
_linger_sec = DEFAULT_LINGER_SEC
_no_client_timeout = DEFAULT_NO_CLIENT_TIMEOUT_SEC
_linger_task: "asyncio.Task | None" = None
_shutdown: "asyncio.Event | None" = None
_hub: "Hub | None" = None
_auth_token = ""
_auth_required = True
_auth_token_file = ""
_model_prepare_task: "asyncio.Task | None" = None
LOCAL_ORIGIN_HOSTS = {"127.0.0.1", "localhost", "::1"}


# ---------------------------------------------------------------- logging

def log(message: str = "") -> None:
    try:
        print(message, flush=True)
    except (OSError, ValueError, AttributeError):
        pass
    if _log_handle is not None:
        try:
            _log_handle.write(message + "\n")
            _log_handle.flush()
        except OSError:
            pass


def open_log_file(path: str) -> None:
    global _log_handle
    if not path or _STDIO_TAKEN_OVER:
        return
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.isfile(path) and os.path.getsize(path) > MAX_LOG_BYTES:
            os.replace(path, path + ".old")
        _log_handle = open(path, "a", encoding="utf-8", buffering=1)
    except OSError as exc:
        print(f"[backend] 无法写入日志文件 {path}: {exc}", file=sys.stderr)


def close_log_file() -> None:
    global _log_handle
    if _log_handle is not None:
        try:
            _log_handle.close()
        except OSError:
            pass
        _log_handle = None


def _load_auth_token(path: str) -> str:
    """Read the per-run token from a restricted file (never from argv/env)."""

    try:
        token = Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(f"无法读取认证令牌文件 {path}：{exc}") from exc
    if not token or len(token) < 32:
        raise RuntimeError("认证令牌文件为空或长度不足（至少 32 个字符）")
    return token


def _origin_allowed(origin: str | None) -> bool:
    """Accept no Origin (native clients) and loopback browser origins only."""

    if not origin:
        return True
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https", "ws", "wss"}
        and (parsed.hostname or "").lower() in LOCAL_ORIGIN_HOSTS
    )


def _nonce_ok(candidate: object) -> bool:
    return (
        isinstance(candidate, str)
        and 32 <= len(candidate) <= 256
        and len(candidate) % 2 == 0
        and re.fullmatch(r"[0-9a-fA-F]+", candidate) is not None
    )


def _auth_mac(kind: str, client_nonce: str, server_nonce: str) -> str:
    return hmac.new(
        _auth_token.encode("utf-8"),
        f"{kind}|{server_nonce}|{client_nonce}".encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _publish_auth_token() -> None:
    """After binding, make the shared runtime token match the live backend.

    Two frontends can race on cold start.  Only the backend that actually
    acquired the port republishes its token; the loser's frontend reloads this
    file after an authentication failure and reconnects.
    """

    if not _auth_required or not _auth_token or not _auth_token_file:
        return
    target = Path(_auth_token_file)
    temp_path = ""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            prefix=target.name + ".", suffix=".tmp", dir=str(target.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(_auth_token)
        os.replace(temp_path, target)
    except OSError as exc:
        log(f"[backend] 无法发布运行时认证令牌文件：{exc}")
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def read_version() -> str:
    try:
        return (PROJECT_ROOT / "version").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


# ---------------------------------------------------------------- config

# Only these fields may be edited through the frontend. API key has its own
# commands so that it is never part of a normal config payload.
_CONFIG_SCHEMA: dict[str, tuple[str, str, type]] = {
    "api.provider": ("api", "provider", str),
    "api.protocol": ("api", "protocol", str),
    "api.base_url": ("api", "base_url", str),
    "api.model": ("api", "model", str),
    "api.temperature": ("api", "temperature", float),
    "api.max_output_tokens": ("api", "max_output_tokens", int),
    "api.max_concurrency": ("api", "max_concurrency", int),
    "api.timeout_seconds": ("api", "timeout_seconds", int),
    "api.retries": ("api", "retries", int),
    "api.max_retry_wait_seconds": ("api", "max_retry_wait_seconds", int),
    "api.reasoning_mode": ("api", "reasoning_mode", str),
    "api.reasoning_budget_tokens": ("api", "reasoning_budget_tokens", int),
    "ocr.backend": ("ocr", "backend", str),
    "ocr.ndlocr48_python": ("ocr", "ndlocr48_python", str),
    "ocr.ndlocr48_device": ("ocr", "ndlocr48_device", str),
    "ocr.lanes": ("ocr", "lanes", int),
    "ocr.confidence_threshold": ("ocr", "confidence_threshold", float),
    "ocr.text_ratio_threshold": ("ocr", "text_ratio_threshold", float),
    "ocr.min_reference_chars": ("ocr", "min_reference_chars", int),
    "ocr.strip_ruby": ("ocr", "strip_ruby", bool),
    "ocr.ruby_width_ratio": ("ocr", "ruby_width_ratio", float),
    "ocr.strict_gate": ("ocr", "strict_gate", bool),
    "filename_hints.cover": ("filename_hints", "cover", list),
    "filename_hints.illustration": ("filename_hints", "illustration", list),
    "filename_hints.toc": ("filename_hints", "toc", list),
    "filename_hints.copyright": ("filename_hints", "copyright", list),
    "filename_hints.blank": ("filename_hints", "blank", list),
    "translation.max_source_chars": ("translation", "max_source_chars", int),
    "translation.max_blocks": ("translation", "max_blocks", int),
    "translation.concurrency": ("translation", "concurrency", int),
    "translation.glossary_path": ("translation", "glossary_path", str),
    "translation.context_paragraphs": ("translation", "context_paragraphs", int),
    "translation.series_glossary_path": ("translation", "series_glossary_path", str),
    "translation.prompt_path": ("translation", "prompt_path", str),
    "translation.style_notes_path": ("translation", "style_notes_path", str),
    "translation.extract_glossary": ("translation", "extract_glossary", bool),
    "glossary_generation.enabled": ("glossary_generation", "enabled", bool),
    "paragraph_merge.enabled": ("paragraph_merge", "enabled", bool),
    "paragraph_merge.api_source": ("paragraph_merge", "api_source", str),
    "paragraph_merge.provider": ("paragraph_merge", "provider", str),
    "paragraph_merge.protocol": ("paragraph_merge", "protocol", str),
    "paragraph_merge.base_url": ("paragraph_merge", "base_url", str),
    "paragraph_merge.model": ("paragraph_merge", "model", str),
    "paragraph_merge.reasoning_mode": ("paragraph_merge", "reasoning_mode", str),
    "paragraph_merge.reasoning_budget_tokens": (
        "paragraph_merge",
        "reasoning_budget_tokens",
        int,
    ),
    "paragraph_merge.batch_blocks": ("paragraph_merge", "batch_blocks", int),
    "paragraph_merge.concurrency": ("paragraph_merge", "concurrency", int),
    "runtime.log_keep": ("runtime", "log_keep", int),
}


def coerce(kind: type, value):
    if kind is list:
        if isinstance(value, str):
            items = (
                value.replace("，", ",").replace("\r", ",").replace("\n", ",").split(",")
            )
        elif isinstance(value, (list, tuple)):
            items = list(value)
        else:
            raise ValueError("需要字符串数组")
        result: list[str] = []
        for item in items:
            if not isinstance(item, str):
                raise ValueError("每个词条必须是字符串")
            result.append(item)
        return result
    if kind is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("true", "1", "yes", "on")
        return bool(value)
    if kind is int:
        return int(value)
    if kind is float:
        return float(value)
    return "" if value is None else str(value)


def _job_options_error(opts: object) -> str:
    """Reject conflicting stage/OCR flags before a worker is spawned.

    The work page now exposes one mode dropdown and one OCR dropdown, so this
    is a safety net for older clients and direct protocol callers.
    """

    if not isinstance(opts, dict):
        return "任务选项格式错误"
    parse_only = bool(opts.get("parse_only", False))
    force_ocr = bool(opts.get("force_ocr", False))
    reuse_ocr = bool(opts.get("reuse_ocr", False))
    translate_only = bool(opts.get("translate_only", False))
    export_only = bool(opts.get("export_only", False))
    if parse_only and translate_only:
        return "运行模式互斥：“只解析”和“仅翻译”不能同时选择。"
    if parse_only and export_only:
        return "运行模式互斥：“只解析”和“仅导出”不能同时选择。"
    if translate_only and export_only:
        return "运行模式互斥：“仅翻译”和“仅导出”不能同时选择。"
    if force_ocr and reuse_ocr:
        return "OCR 方式互斥：“重新 OCR”和“只复用已有 OCR”不能同时选择。"
    if force_ocr and (translate_only or export_only):
        return "OCR 方式互斥：“重新 OCR”不能与“仅翻译”/“仅导出”同时选择。"
    return ""


def key_status(config: AppConfig, provider: str | None = None) -> tuple[bool, bool, str]:
    """Return (has_stored_key, decrypt_ok, decrypt_error)."""

    return stored_api_key_status(config, provider)


def config_payload(config: AppConfig) -> dict:
    data: dict[str, dict] = {}
    for key, (section, field, _kind) in _CONFIG_SCHEMA.items():
        data.setdefault(section, {})[field] = getattr(getattr(config, section), field)
    provider = config.api.provider
    has_key, ok, msg = key_status(config, provider)
    env_vars = list(provider_env_vars(provider))
    env_key = any(bool((os.environ.get(name) or "").strip()) for name in env_vars)
    stored_key_states: dict[str, dict] = {}
    env_key_providers: list[str] = []
    for spec in PROVIDERS:
        if spec.id not in ENABLED_PROVIDER_IDS:
            continue
        stored, decrypt_ok, error = stored_api_key_status(config, spec.id)
        if stored:
            stored_key_states[spec.id] = {"ok": decrypt_ok, "error": error}
        if any(bool((os.environ.get(name) or "").strip()) for name in spec.env_vars):
            env_key_providers.append(spec.id)
    return {
        "config": data,
        "has_key": has_key,
        "key_ok": ok,
        "key_msg": msg,
        "env_key": env_key,
        "env_var": env_vars[0] if env_vars else "",
        "env_vars": env_vars,
        "stored_key_states": stored_key_states,
        "env_key_providers": env_key_providers,
        "providers": provider_payload(),
        "protocols": protocol_payload(),
        "reasoning_modes": reasoning_mode_payload(),
        "filename_hint_defaults": default_filename_hints(),
        "config_path": str(CONFIG_PATH),
        "version": read_version(),
    }


def _config_error_payload(exc: ConfigError) -> dict:
    return {
        "message": str(exc),
        "path": exc.path or str(CONFIG_PATH),
        "reason": exc.reason,
        "backup_path": exc.backup_path,
        "can_recover": True,
    }


def _load_config_checked() -> AppConfig:
    try:
        return load_config(CONFIG_PATH)
    except ConfigError as exc:
        raise CommandError(str(exc), kind="config_invalid") from exc


def _effective_api_key(config: AppConfig) -> str:
    # The GUI-saved key takes precedence over an inherited environment key.
    return (
        stored_api_key(config)
        or override_api_key()
        or environment_api_key(config.api.provider)
    )


def _job_config_snapshot_payload(config: AppConfig) -> dict:
    """Frozen per-job config; secrets stay in memory/env, never in the file."""

    payload = copy.deepcopy(config.to_dict())
    api = payload.get("api")
    if isinstance(api, dict):
        api["api_key_encrypted"] = ""
        api["api_keys_encrypted"] = {}
    return payload


def _write_job_config_snapshot(config: AppConfig) -> str:
    payload = _job_config_snapshot_payload(config)
    fd, path = tempfile.mkstemp(prefix="jnt_job_config_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _remove_job_config_snapshot(job: "Job") -> None:
    path = job.config_snapshot_path
    if not path:
        return
    job.config_snapshot_path = ""
    try:
        os.unlink(path)
    except OSError:
        pass


# ---------------------------------------------------------------- jobs

def _folder_has_images(folder: Path) -> bool:
    try:
        for entry in folder.iterdir():
            if (
                entry.is_file()
                and entry.suffix.lower() in IMAGE_SUFFIXES
                and not entry.name.startswith("._")
            ):
                return True
    except OSError:
        return False
    return False


def _output_dir_for(folder: Path) -> Path:
    return folder.parent / f"{folder.name}_output"


def _phase_percent(phase: str, current: int, total: int) -> float:
    fraction = 0.0
    if total > 0:
        fraction = max(0.0, min(1.0, float(current) / float(total)))
    if phase == "prepare":
        return 1.0
    if phase == "ocr":
        return 2.0 + 53.0 * fraction
    if phase == "retry":
        return 55.0 + 7.0 * fraction
    if phase == "clean":
        return 62.0 + 4.0 * fraction
    if phase == "glossary":
        return 66.0 + 6.0 * fraction
    if phase == "translate":
        return 72.0 + 22.0 * fraction
    # Paragraph merge runs after translation has already moved the total to
    # 94%; keep the list's overall percentage unchanged while its own stage
    # progress is reported separately through phase_percent.
    if phase == "merge":
        return 94.0
    if phase == "export":
        return 94.0 + 5.0 * fraction
    if phase == "done":
        return 100.0
    return 0.0


class Job:
    def __init__(
        self,
        path: str,
        input_dir: Path,
        output_dir: Path,
        opts: dict,
        *,
        config_snapshot_path: str = "",
        api_key: str = "",
        merge_api_key: str = "",
        max_concurrency: int = DEFAULT_MAX_TOTAL_CONCURRENCY,
    ) -> None:
        self.path = path
        self.input_dir = input_dir
        self.output_dir = output_dir
        self.opts = opts
        self.active = True
        self.lifecycle = "queued"       # queued / starting / running / done / error / cancelled
        self.row_status = "queued"
        self.stage = ""
        self.percent = 0.0
        self.cancelled = False
        self.ocr_handoff_done = False
        self.proc: asyncio.subprocess.Process | None = None
        self.pid = 0
        self.error = ""
        self.config_snapshot_path = config_snapshot_path
        self.api_key = api_key
        self.merge_api_key = merge_api_key
        self.max_concurrency = max(1, int(max_concurrency))
        self.api_limited = False


class Hub:
    def __init__(self) -> None:
        self._clients: set = set()

    def add(self, ws) -> None:
        self._clients.add(ws)

    def remove(self, ws) -> None:
        self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)

    async def broadcast(self, payload: dict) -> None:
        if not self._clients:
            return
        text = json.dumps(payload, ensure_ascii=False)
        dead = []
        for ws in list(self._clients):
            try:
                await ws.send(text)
            except Exception:  # noqa: BLE001 - one dead client must not break broadcasting
                dead.append(ws)
        for ws in dead:
            self.remove(ws)


class JobManager:
    """OCR-gated queue.

    Only one book may be in OCR/text cleanup.  After its worker emits
    ``ocr_organized``, the next queued book starts OCR while the previous book
    keeps running its later stages.  Completed post-OCR workers release no
    gate; their OCR slot was already handed off.  A failing or cancelled book
    that never reaches the handoff still releases the OCR slot for the next.
    """

    def __init__(
        self, hub: Hub, request_limiter: ConcurrencyCoordinator | None = None
    ) -> None:
        self._hub = hub
        self._request_limiter = request_limiter
        self._jobs: dict[str, Job] = {}
        self._queue: list[str] = []
        self._tasks: set[asyncio.Task] = set()
        self._current: Job | None = None  # holder of the single OCR slot
        self._closed = False

    # ---------- status / logging helpers

    def has_active_jobs(self) -> bool:
        return any(job.active for job in self._jobs.values())

    async def _set_row_status(self, job: Job, status: str, force: bool = False) -> None:
        if not force and job.row_status == status:
            return
        job.row_status = status
        await self._hub.broadcast({"type": "job_status", "path": job.path, "status": status})

    async def _log(self, job: Job, level: str, line: str) -> None:
        # Routine DEBUG diagnostics stay out of the GUI.  Pipeline detail
        # messages are written by the worker to run_detail.log directly.
        if str(level).upper() == "DEBUG":
            return
        await self._hub.broadcast(
            {"type": "log", "path": job.path, "level": level, "line": line}
        )

    # ---------- queue

    def _start_next_job(self) -> None:
        """Start the first waiting book if the OCR slot is free."""

        if self._closed or self._current is not None:
            return
        while self._queue:
            queued_path = self._queue.pop(0)
            candidate = self._jobs.get(queued_path)
            if (
                candidate is None
                or not candidate.active
                or candidate.lifecycle != "queued"
            ):
                continue
            candidate.lifecycle = "starting"
            candidate.ocr_handoff_done = False
            self._current = candidate
            task = asyncio.create_task(self._run_job_task(candidate))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return

    def _release_ocr(self, job: Job) -> None:
        """Hand the single OCR slot to the next queued book, once."""

        if job.ocr_handoff_done:
            return
        job.ocr_handoff_done = True
        if self._current is job:
            self._current = None
            self._start_next_job()

    def _activate_api_job(self, job: Job) -> None:
        if job.api_limited:
            return
        if job.opts.get("parse_only") or job.opts.get("export_only"):
            return
        job.api_limited = True
        self._refresh_request_limit()

    def _refresh_request_limit(self) -> None:
        if self._request_limiter is None:
            return
        limits = [
            job.max_concurrency
            for job in self._jobs.values()
            if job.active and job.api_limited
        ]
        if limits:
            self._request_limiter.set_limit(min(limits))

    async def start(self, path: str, opts: dict) -> tuple[str, bool]:
        """Queue a folder. Returns (error_message, is_duplicate)."""

        if self._closed:
            return "后端正在退出", False
        if not path:
            return "缺少输入文件夹", False
        folder = Path(path).expanduser()
        if not folder.exists() or not folder.is_dir():
            return f"文件夹不存在：{path}", False
        try:
            folder = folder.resolve()
        except OSError:
            pass
        if not _folder_has_images(folder):
            return (
                "文件夹第一层没有可识别的图片（jpg/jpeg/png/webp/bmp/tif/tiff）",
                False,
            )
        existing = self._jobs.get(path)
        if existing is not None and existing.active:
            return "该文件夹已在队列中或正在处理", True

        option_error = _job_options_error(opts)
        if option_error:
            return option_error, False
        parse_only = bool(opts.get("parse_only", False))
        export_only = bool(opts.get("export_only", False))
        if not export_only and _model_prepare_in_progress():
            return "OCR 模型正在准备，请等待完成后再开始任务", False
        try:
            config = load_config(CONFIG_PATH)
        except ConfigError as exc:
            return str(exc), False
        main_key = _effective_api_key(config)
        merge_key = ""
        if not parse_only and not export_only:
            if provider_requires_api_key(config.api.provider) and not main_key:
                spec = get_provider(config.api.provider)
                env_names = " / ".join(spec.env_vars)
                return (
                    f"未配置 {spec.label} API Key。请到「配置」页填写并保存，"
                    f"或在环境中设置 {env_names}；只解析时请勾选「仅解析」。",
                    False,
                )
            if config.paragraph_merge.enabled:
                try:
                    merge_settings = merge_api_settings(config)
                except ParagraphMergeError as exc:
                    return str(exc), False
                if (
                    provider_requires_api_key(merge_settings.provider)
                    and not resolve_paragraph_merge_api_key(config)
                ):
                    merge_spec = get_provider(merge_settings.provider)
                    env_names = " / ".join(merge_spec.env_vars)
                    env_hint = f"，或在环境中设置 {env_names}" if env_names else ""
                    return (
                        "已启用段落合并，但第二模型 "
                        f"（{merge_spec.label} / {merge_settings.model}）未配置 API Key。"
                        f"请在「配置」页为 {merge_spec.label} 保存密钥{env_hint}，"
                        "或把段落合并模型改回“与主翻译 API 相同”。",
                        False,
                    )
            if config.paragraph_merge.enabled:
                merge_key = resolve_paragraph_merge_api_key(
                    config, main_explicit_key=main_key
                )
        try:
            snapshot_path = _write_job_config_snapshot(config)
        except OSError as exc:
            return f"无法创建任务配置快照：{exc}", False
        job = Job(
            path,
            folder,
            _output_dir_for(folder),
            {
                "parse_only": parse_only,
                "force_ocr": bool(opts.get("force_ocr", False)),
                "continue_on_page_error": bool(
                    opts.get("continue_on_page_error", True)
                ),
                "reuse_ocr": bool(opts.get("reuse_ocr", False)),
                "translate_only": bool(opts.get("translate_only", False)),
                "export_only": bool(opts.get("export_only", False)),
            },
            config_snapshot_path=snapshot_path,
            api_key=main_key,
            merge_api_key=merge_key,
            max_concurrency=int(config.api.max_concurrency),
        )
        self._jobs[path] = job
        self._queue.append(path)
        job.row_status = "queued"
        await self._hub.broadcast({"type": "job_status", "path": path, "status": "queued"})
        await self._log(job, "INFO", f"已加入队列：{folder.name}")
        self._start_next_job()
        return "", False

    async def _run_job_task(self, job: Job) -> None:
        try:
            await self._run_job(job)
        except Exception as exc:  # noqa: BLE001 - one job must not kill the queue
            message = f"任务调度失败：{type(exc).__name__}: {exc}"
            log(f"[backend] {job.input_dir.name} {message}")
            proc = job.proc
            if proc is not None:
                try:
                    if proc.returncode is None:
                        await _kill_tree(job.pid)
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    pass
                job.proc = None
            await self._finish_job(job, "error", False, -1, error=message)
        finally:
            self._release_ocr(job)

    def _worker_env(self, job: Job | None = None) -> dict[str, str]:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(PROJECT_ROOT) + (os.pathsep + existing if existing else "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["JNT_PARENT_GUARD"] = "1"
        if self._request_limiter is not None:
            env.update(self._request_limiter.client_env())
        if job is not None and job.config_snapshot_path:
            # Frozen at enqueue time: config edits made while this job waits
            # must affect later jobs only.  Secrets travel via env, not the
            # snapshot file.
            if job.api_key:
                env[API_KEY_OVERRIDE_ENV] = job.api_key
            if job.merge_api_key:
                env[MERGE_API_KEY_ENV] = job.merge_api_key
            return env
        config = load_config(CONFIG_PATH)
        key = stored_api_key(config)
        if key:
            # Keep the saved GUI key authoritative over an inherited env key.
            env[API_KEY_OVERRIDE_ENV] = key
        return env

    async def _run_job(self, job: Job) -> None:
        command = [
            sys.executable,
            "-m",
            "novel_translator.godot_worker",
            "--config",
            job.config_snapshot_path or str(CONFIG_PATH),
            "--input",
            str(job.input_dir),
            "--output",
            str(job.output_dir),
        ]
        if job.opts.get("parse_only"):
            command.append("--parse-only")
        if job.opts.get("force_ocr"):
            command.append("--force-ocr")
        if job.opts.get("continue_on_page_error"):
            command.append("--continue-on-page-error")
        if job.opts.get("reuse_ocr"):
            command.append("--reuse-ocr")
        if job.opts.get("translate_only"):
            command.append("--translate-only")
        if job.opts.get("export_only"):
            command.append("--export-only")
        try:
            env = self._worker_env(job)
        except ConfigError as exc:
            await self._finish_job(
                job, "error", False, -1, error=f"读取配置失败：{exc}"
            )
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(PROJECT_ROOT),
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            await self._finish_job(job, "error", False, -1, error=f"无法启动处理进程：{exc}")
            return

        job.proc = proc
        job.pid = proc.pid or 0
        job.lifecycle = "running"
        stderr_tail: collections.deque[str] = collections.deque(maxlen=24)
        stdout_task = asyncio.create_task(self._read_stdout(job, proc))
        stderr_task = asyncio.create_task(self._read_stderr(proc, stderr_tail))
        if job.cancelled:
            await _kill_tree(job.pid)
        await self._log(job, "INFO", f"开始处理：{job.input_dir.name}")
        try:
            await asyncio.gather(stdout_task, stderr_task)
            code = await proc.wait()
        except Exception as exc:  # noqa: BLE001
            log(f"[backend] 读取 worker 输出失败：{type(exc).__name__}: {exc}")
            await _kill_tree(job.pid)
            code = proc.returncode if proc.returncode is not None else -1
        job.proc = None
        if job.cancelled:
            status, ok = "cancelled", False
        elif code == 0:
            status, ok = "done", True
        else:
            status, ok = "error", False
        fallback_error = ""
        if status == "error":
            tail = [line for line in list(stderr_tail) if line.strip()]
            if not job.error:
                fallback_error = tail[-1] if tail else f"处理进程异常退出（退出码 {code}）"
            if tail:
                for line in tail[-8:]:
                    await self._log(job, "DEBUG", line)
        if status == "cancelled":
            log(f"[backend] {job.input_dir.name} 已取消")
        else:
            log(f"[backend] {job.input_dir.name} 结束：status={status} code={code}")
        await self._finish_job(
            job,
            status,
            ok,
            code,
            error=fallback_error,
            cancelled=job.cancelled,
        )

    async def _read_stdout(self, job: Job, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                continue
            if line.startswith(EVENT_PREFIX):
                await self._handle_event(job, line[len(EVENT_PREFIX):])
            else:
                # Keep unexpected library stdout visible but visually quiet.
                await self._log(job, "DEBUG", line)

    async def _read_stderr(
        self,
        proc: asyncio.subprocess.Process,
        tail: collections.deque[str],
    ) -> None:
        assert proc.stderr is not None
        while True:
            raw = await proc.stderr.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line:
                tail.append(line)

    async def _handle_event(self, job: Job, payload_text: str) -> None:
        try:
            payload = json.loads(payload_text)
        except ValueError:
            await self._log(job, "DEBUG", f"无法解析 worker 事件：{payload_text[:200]}")
            return
        if not isinstance(payload, dict):
            return
        kind = str(payload.get("kind", ""))
        if kind == "log":
            await self._log(
                job,
                str(payload.get("level", "INFO")).upper(),
                str(payload.get("message", "")),
            )
        elif kind == "error":
            message = str(payload.get("message", "处理失败"))
            if message:
                job.error = message
                await self._log(job, "ERROR", message)
        elif kind == "progress":
            phase = str(payload.get("phase", ""))
            try:
                current = int(payload.get("current", 0))
                total = int(payload.get("total", 0))
            except (TypeError, ValueError):
                current, total = 0, 0
            message = str(payload.get("message", ""))
            percent = _phase_percent(phase, current, total)
            phase_fraction = 0.0
            if total > 0:
                phase_fraction = max(0.0, min(1.0, float(current) / float(total)))
            phase_percent = round(phase_fraction * 100.0, 2)
            job.percent = max(job.percent, percent)
            job.stage = phase
            if phase in {
                "prepare",
                "ocr",
                "retry",
                "clean",
                "glossary",
                "translate",
                "export",
            }:
                await self._set_row_status(job, phase)
            await self._hub.broadcast(
                {
                    "type": "job_progress",
                    "path": job.path,
                    "phase": phase,
                    "percent": round(job.percent, 2),
                    "phase_percent": phase_percent,
                    "message": message,
                }
            )
        elif kind == "result":
            # Process exit code is the authoritative success signal; the result
            # event is currently only informational.
            pass
        elif kind == EVENT_OCR_ORGANIZED:
            # The worker keeps running the glossary/translation/merge/export
            # stages; meanwhile the next book may start its OCR.
            if job.active:
                self._activate_api_job(job)
                self._release_ocr(job)

    async def _finish_job(
        self,
        job: Job,
        status: str,
        ok: bool,
        code: int,
        *,
        error: str = "",
        cancelled: bool = False,
    ) -> None:
        if not job.active:
            return
        _remove_job_config_snapshot(job)
        job.active = False
        job.lifecycle = status
        if status == "error" and error and not job.error:
            job.error = error
            await self._log(job, "ERROR", error)
        await self._set_row_status(job, status, force=True)
        if status == "done":
            await self._log(job, "INFO", "处理完成")
        elif status == "cancelled":
            await self._log(job, "INFO", "已取消")
        await self._hub.broadcast(
            {
                "type": "job_finished",
                "path": job.path,
                "ok": ok,
                "code": code,
                "cancelled": cancelled,
                "output_dir": str(job.output_dir),
            }
        )
        # A job that failed, was cancelled, or finished before emitting the
        # handoff must still let the next queued book proceed.  The release is
        # idempotent when the handoff already happened.
        if job.api_limited:
            job.api_limited = False
            self._refresh_request_limit()
        self._release_ocr(job)

    # ---------- stop

    async def stop(self, path: str) -> bool:
        job = self._jobs.get(path)
        if job is None or not job.active:
            return False
        if job.lifecycle == "queued":
            if path in self._queue:
                self._queue.remove(path)
            job.cancelled = True
            await self._finish_job(job, "cancelled", False, 0, cancelled=True)
            log(f"[backend] 取消排队中的 {job.input_dir.name}")
            return True
        job.cancelled = True
        if job.pid:
            log(f"[backend] 停止 {job.input_dir.name}（pid={job.pid}）")
            await _kill_tree(job.pid)
        return True

    async def stop_all(self) -> int:
        jobs = [job for job in self._jobs.values() if job.active]
        # Cancel waiting jobs first so an OCR slot released by a dying worker
        # cannot start another book in the middle of "stop all".
        jobs.sort(key=lambda job: job.lifecycle != "queued")
        stopped = 0
        for job in jobs:
            if await self.stop(job.path):
                stopped += 1
        return stopped

    async def shutdown(self) -> None:
        self._closed = True
        await self.stop_all()
        tasks = list(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def _kill_tree(pid: int) -> None:
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            proc = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW,
            )
            _, err = await proc.communicate()
            if proc.returncode != 0:
                detail = (err or b"").decode("utf-8", "replace").strip()
                log(f"[backend] taskkill pid={pid} 返回 {proc.returncode}：{detail}")
        else:
            os.kill(pid, 15)
    except OSError as exc:
        log(f"[backend] 终止进程 {pid} 失败：{exc}")


# ---------------------------------------------------------------- commands

class CommandError(Exception):
    def __init__(self, message: str, kind: str = "") -> None:
        super().__init__(message)
        self.kind = kind


async def _run_blocking(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, functools.partial(fn, *args))


def _model_prepare_in_progress() -> bool:
    return _model_prepare_task is not None and not _model_prepare_task.done()


def _ocr_model_status(config: AppConfig) -> dict:
    return ocr48_status(config)


async def _prepare_models_shared(config: AppConfig) -> dict:
    """Single-flight OCR model preparation; concurrent callers share the task."""

    global _model_prepare_task
    task = _model_prepare_task
    if task is None or task.done():
        task = asyncio.create_task(_run_blocking(prepare_ndlocr48, config))
        _model_prepare_task = task
    return await asyncio.shield(task)


async def _probe_env() -> dict:
    def _run() -> dict:
        info = {
            "python": sys.executable,
            "python_version": platform.python_version(),
            "project_root": str(PROJECT_ROOT),
            "config_path": str(CONFIG_PATH),
            "version": read_version(),
            "backend_version": BACKEND_VERSION,
            "model_cache": "",
            "model_cache_exists": False,
            "httpx": "未安装",
            "websockets": "未安装",
            "gpu_name": "",
            "gpu_memory": "",
        }
        for module_name in ("httpx", "websockets"):
            try:
                info[module_name] = importlib.metadata.version(module_name)
            except importlib.metadata.PackageNotFoundError:
                info[module_name] = "未安装"
        try:
            probe = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total",
                    "--format=csv,noheader",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            first = (probe.stdout or "").strip().splitlines()
            if probe.returncode == 0 and first:
                name, _, memory = first[0].partition(",")
                info["gpu_name"] = name.strip()
                info["gpu_memory"] = memory.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            probe_config = load_config(CONFIG_PATH)
        except Exception:  # noqa: BLE001 - env probe must stay available
            probe_config = AppConfig()
        status = _ocr_model_status(probe_config)
        info["ocr_backend"] = "ndlocr48"
        info["ndlocr48_python"] = str(status.get("python") or "")
        info["ndlocr48_version"] = str(status.get("version") or "")
        info["model_status"] = status
        info["model_cache"] = status.get("cache_root", info["model_cache"])
        info["model_cache_exists"] = bool(status.get("ready"))
        return info

    return await _run_blocking(_run)


def _command_provider(args: dict, default: str) -> str:
    provider = str(args.get("provider") or default or "").strip().lower()
    if provider not in ENABLED_PROVIDER_IDS:
        raise CommandError(
            f"当前版本仅支持 DeepSeek，已暂停对其它供应商的支持：{provider or '(空)'}"
        )
    return provider


def _api_draft_config(saved: AppConfig, incoming: object) -> AppConfig:
    """Apply only API form overrides to an in-memory copy; never saves."""

    draft = copy.deepcopy(saved)
    if incoming is None:
        return draft.normalize()
    if not isinstance(incoming, dict):
        raise CommandError("API 配置数据格式错误")
    allowed: dict[str, type] = {
        "provider": str,
        "protocol": str,
        "base_url": str,
        "model": str,
        "temperature": float,
        "max_output_tokens": int,
        "timeout_seconds": int,
        "retries": int,
        "max_retry_wait_seconds": int,
        "reasoning_mode": str,
        "reasoning_budget_tokens": int,
    }
    for field, kind in allowed.items():
        if field not in incoming:
            continue
        try:
            value = coerce(kind, incoming[field])
        except (TypeError, ValueError) as exc:
            raise CommandError(f"API 配置字段 {field} 的值无效：{exc}") from exc
        setattr(draft.api, field, value)
    # API test/model-list commands do not run jobs and may carry an unsaved
    # model switch that is lower than the saved total ceiling.  Normalize the
    # draft's total limit to that model's ceiling so the unrelated job-level
    # total setting does not block a connection check.
    draft.api.max_concurrency = model_max_total_concurrency(draft.api.model)
    return draft.normalize()


class Session:
    def __init__(self, ws, hub: Hub, jobs: JobManager) -> None:
        self.ws = ws
        self.hub = hub
        self.jobs = jobs
        self.authenticated = False
        self.auth_challenge = ""

    async def send(self, payload: dict) -> None:
        await self.ws.send(json.dumps(payload, ensure_ascii=False))

    async def send_error(
        self, message: str, *, request_id: object = None, cmd: str = ""
    ) -> None:
        payload: dict = {"type": "error", "message": message}
        if request_id is not None:
            payload["id"] = request_id
        if cmd:
            payload["cmd"] = cmd
        await self.send(payload)

    async def _register_authenticated(self) -> None:
        global _had_client
        if self.authenticated:
            return
        self.authenticated = True
        self.hub.add(self.ws)
        _had_client = True
        _cancel_linger()
        await self.hub.broadcast({"type": "clients", "count": self.hub.count})

    async def handle(self, msg: dict) -> bool:
        """Handle one message; return False when the connection must close."""

        kind = msg.get("type")
        if kind == "hello":
            nonce = msg.get("nonce")
            if not self.authenticated:
                if _auth_required:
                    proof_value = msg.get("proof")
                    expected = (
                        _auth_mac("client", str(nonce), self.auth_challenge)
                        if _nonce_ok(nonce) and self.auth_challenge
                        else ""
                    )
                    if (
                        not expected
                        or not isinstance(proof_value, str)
                        or not hmac.compare_digest(proof_value.lower(), expected)
                    ):
                        log("[backend] 客户端认证失败")
                        # If a losing cold-start frontend overwrote the shared
                        # token file, restore the live backend's token before
                        # the client reloads it and retries.
                        _publish_auth_token()
                        await self.send_error("认证失败：无效或缺失的认证证明")
                        return False
                await self._register_authenticated()
            log("[backend] 已认证客户端 hello")
            proof = (
                _auth_mac("server", str(nonce), self.auth_challenge)
                if _auth_required and _nonce_ok(nonce) and self.auth_challenge
                else ""
            )
            await self.send(
                {
                    "type": "hello_ack",
                    "server": SERVER_NAME,
                    "version": read_version(),
                    "backend_version": BACKEND_VERSION,
                    "clients": self.hub.count,
                    "nonce": str(nonce) if isinstance(nonce, str) else "",
                    "server_nonce": self.auth_challenge,
                    "proof": proof,
                }
            )
            return True
        if not self.authenticated:
            log("[backend] 未认证客户端在 hello 之前发送了消息")
            await self.send_error("请先完成 hello 认证")
            return False
        if kind != "command":
            return True
        cmd = str(msg.get("cmd", ""))
        args = msg.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        ok, error = True, ""
        error_kind = ""
        result = None
        try:
            result = await self._dispatch(cmd, args, msg.get("id"))
        except CommandError as exc:
            ok, error = False, str(exc)
            error_kind = exc.kind
            log(f"[backend] 命令 {cmd} 未完成：{error}")
            await self.send_error(error, request_id=msg.get("id"), cmd=cmd)
        except Exception as exc:  # noqa: BLE001
            ok, error = False, f"{type(exc).__name__}: {exc}"
            log(f"[backend] 命令 {cmd} 出错：{error}")
            await self.send_error(error, request_id=msg.get("id"), cmd=cmd)
        ack = {
            "type": "ack",
            "id": msg.get("id"),
            "cmd": cmd,
            "ok": ok,
            "error": error,
            "error_kind": error_kind,
        }
        if isinstance(result, dict):
            ack["result"] = result
        await self.send(ack)
        return True

    async def _send_config(self) -> None:
        await self.hub.broadcast(
            {"type": "config_data", **config_payload(_load_config_checked())}
        )

    async def _dispatch(self, cmd: str, args: dict, request_id: object = None):
        if cmd == "config_get":
            try:
                config = load_config(CONFIG_PATH)
            except ConfigError as exc:
                await self.send({"type": "config_error", **_config_error_payload(exc)})
                raise CommandError(str(exc), kind="config_invalid") from exc
            await self.send({"type": "config_data", **config_payload(config)})

        elif cmd == "config_set":
            config = _load_config_checked()
            incoming = args.get("config") or {}
            if not isinstance(incoming, dict):
                raise CommandError("配置数据格式错误")
            for key, (section, field, kind) in _CONFIG_SCHEMA.items():
                section_data = incoming.get(section)
                if not isinstance(section_data, dict) or field not in section_data:
                    continue
                try:
                    value = coerce(kind, section_data[field])
                except (TypeError, ValueError) as exc:
                    raise CommandError(f"配置字段 {key} 的值无效：{exc}") from exc
                setattr(getattr(config, section), field, value)
            included_key = str(args.get("api_key", "")).strip()
            if included_key:
                set_stored_api_key(config, included_key)
            try:
                config.normalize()
            except (TypeError, ValueError, ConfigError) as exc:
                raise CommandError(f"配置校验失败：{exc}") from exc
            save_config(config, CONFIG_PATH)
            log("[backend] 配置已保存" + ("（含 API Key）" if included_key else ""))
            await self._send_config()

        elif cmd == "config_set_api_key":
            key = str(args.get("key", "")).strip()
            if not key:
                raise CommandError("API Key 不能为空")
            config = _load_config_checked()
            provider = _command_provider(args, config.api.provider)
            set_stored_api_key(config, key, provider=provider)
            save_config(config, CONFIG_PATH)
            log(f"[backend] {provider} API Key 已更新（DPAPI 加密）")
            await self._send_config()

        elif cmd == "config_clear_api_key":
            config = _load_config_checked()
            provider = _command_provider(args, config.api.provider)
            clear_stored_api_key(config, provider=provider)
            save_config(config, CONFIG_PATH)
            log(f"[backend] {provider} API Key 已清除")
            await self._send_config()

        elif cmd == "config_restore":
            old = _load_config_checked()
            fresh = AppConfig()
            fresh.api.api_keys_encrypted = dict(old.api.api_keys_encrypted)
            fresh.runtime = old.runtime
            save_config(fresh, CONFIG_PATH)
            log("[backend] 配置已恢复默认（保留各 API Key 与界面状态）")
            await self._send_config()

        elif cmd == "config_recover":
            # Only an explicit user action may replace an unreadable config.
            try:
                load_config(CONFIG_PATH)
            except ConfigError as exc:
                backup_path = exc.backup_path
                if CONFIG_PATH.exists() and not backup_path:
                    try:
                        backup = backup_broken_config(CONFIG_PATH)
                        backup_path = str(backup or "")
                    except OSError as backup_exc:
                        raise CommandError(
                            f"恢复默认前备份失败，未修改配置文件：{backup_exc}",
                            kind="config_invalid",
                        ) from backup_exc
                save_config(AppConfig().normalize(), CONFIG_PATH)
                log(
                    "[backend] 已按用户请求恢复默认配置"
                    + (f"（损坏文件备份：{backup_path}）" if backup_path else "")
                )
                await self._send_config()
                return {"recovered": True, "backup_path": backup_path}
            raise CommandError(
                "当前配置可读取，无需修复；如需重置请使用“恢复默认”。"
            )

        elif cmd in ("api_test_connection", "api_list_models"):
            saved = _load_config_checked()
            draft = _api_draft_config(saved, args.get("api"))
            explicit_key = str(args.get("key", "") or "").strip()
            key = resolve_api_key(draft, explicit=explicit_key or None)
            if not key and provider_requires_api_key(draft.api.provider):
                spec = get_provider(draft.api.provider)
                env_names = " / ".join(spec.env_vars)
                raise CommandError(
                    f"未配置 {spec.label} API Key：请在「配置」页填写并保存，"
                    f"或设置环境变量 {env_names}。",
                    kind="auth",
                )
            try:
                if cmd == "api_test_connection":
                    result = await _run_blocking(test_api_connection, draft, key or None)
                    log(
                        "[backend] API 连接测试成功："
                        f"provider={result.get('provider')} protocol={result.get('protocol')} "
                        f"model={result.get('model')} latency_ms={result.get('latency_ms')}"
                    )
                else:
                    result = await _run_blocking(list_api_models, draft, key or None)
                    log(
                        "[backend] 模型列表获取成功："
                        f"provider={result.get('provider')} "
                        f"models={len(result.get('models') or [])}"
                    )
            except ApiError as exc:
                log(f"[backend] {cmd} 失败：{exc.kind}")
                raise CommandError(str(exc), kind=exc.kind) from exc
            return result

        elif cmd == "job_start":
            path = str(args.get("path", ""))
            error, duplicate = await self.jobs.start(path, args)
            if error:
                if not duplicate:
                    await self.hub.broadcast(
                        {"type": "job_status", "path": path, "status": "error"}
                    )
                    await self.hub.broadcast(
                        {
                            "type": "job_finished",
                            "path": path,
                            "ok": False,
                            "code": -1,
                            "cancelled": False,
                        }
                    )
                raise CommandError(error)

        elif cmd == "job_stop":
            await self.jobs.stop(str(args.get("path", "")))

        elif cmd == "job_stop_all":
            n = await self.jobs.stop_all()
            log(f"[backend] 已请求停止全部任务（{n} 个）")

        elif cmd == "env_probe":
            await self.send(
                {"type": "env_info", "id": request_id, **await _probe_env()}
            )

        elif cmd in ("model_status", "model_prepare"):
            if cmd == "model_prepare" and self.jobs.has_active_jobs():
                raise CommandError(
                    "有任务正在运行，请等待完成或先停止后再准备 OCR 环境与模型。",
                    kind="busy",
                )
            config = _load_config_checked()
            try:
                if cmd == "model_prepare":
                    result = await _prepare_models_shared(config)
                else:
                    result = await _run_blocking(_ocr_model_status, config)
            except ModelPreparationError as exc:
                log(f"[backend] {cmd} 失败：{exc}")
                raise CommandError(str(exc), kind="model") from exc
            log(
                f"[backend] {cmd}：ready={result.get('ready')} "
                f"models={len(result.get('models') or [])}"
            )
            return result

        else:
            raise CommandError(f"未知命令：{cmd}")


# ---------------------------------------------------------------- lifecycle

def _schedule_linger_exit() -> None:
    global _linger_task
    if not _exit_with_last_client:
        return
    if _linger_task is not None and not _linger_task.done():
        return
    _linger_task = asyncio.create_task(_linger_then_exit())


async def _linger_then_exit() -> None:
    log(f"[backend] 最后一个客户端已断开，{_linger_sec:g} 秒内无人连接则退出")
    try:
        await asyncio.sleep(_linger_sec)
    except asyncio.CancelledError:
        return
    if _hub is not None and _hub.count > 0:
        return
    log("[backend] 空闲超时，后端退出")
    if _shutdown is not None:
        _shutdown.set()


def _cancel_linger() -> None:
    global _linger_task
    if _linger_task is not None and not _linger_task.done():
        _linger_task.cancel()
    _linger_task = None


async def _watch_for_first_client() -> None:
    try:
        await asyncio.sleep(_no_client_timeout)
    except asyncio.CancelledError:
        return
    if _had_client or (_hub is not None and _hub.count > 0):
        return
    log(f"[backend] 启动后 {_no_client_timeout:g} 秒内没有客户端连接，退出")
    if _shutdown is not None:
        _shutdown.set()


async def handler(ws, hub: Hub, jobs: JobManager) -> None:
    log(f"[backend] 客户端接入 {getattr(ws, 'remote_address', '?')}")
    try:
        request = getattr(ws, "request", None)
        headers = getattr(request, "headers", None)
        origin = headers.get("Origin") if headers is not None else None
    except Exception:  # noqa: BLE001 - compatibility with minimal fake sockets
        origin = None
    if not _origin_allowed(origin):
        log("[backend] 拒绝非本机 Origin 的 WebSocket 连接")
        try:
            await ws.send(
                json.dumps(
                    {"type": "error", "message": "拒绝非本机来源的连接"},
                    ensure_ascii=False,
                )
            )
            await ws.close(code=1008, reason="origin not allowed")
        except Exception:  # noqa: BLE001
            pass
        return
    session = Session(ws, hub, jobs)
    try:
        if _auth_required:
            # Challenge-first mutual authentication: the client never sends
            # the bearer token itself, only an HMAC over this per-connection
            # server challenge and its own fresh nonce.
            session.auth_challenge = secrets.token_hex(32)
            await ws.send(
                json.dumps(
                    {"type": "auth_challenge", "nonce": session.auth_challenge},
                    ensure_ascii=False,
                )
            )
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                # Never dump the frame: it could accidentally contain a token.
                log(f"[backend] 收到非 JSON 消息（{len(raw)} 字节）")
                continue
            if isinstance(msg, dict):
                keep_open = await session.handle(msg)
                if not keep_open:
                    await ws.close(code=1008, reason="authentication required")
                    break
    except ConnectionClosed:
        log("[backend] 客户端断开")
    finally:
        if session.authenticated:
            hub.remove(ws)
            await hub.broadcast({"type": "clients", "count": hub.count})
            if hub.count == 0:
                _schedule_linger_exit()


async def serve(host: str, port: int) -> None:
    global _hub, _shutdown
    hub = Hub()
    _hub = hub
    _shutdown = asyncio.Event()
    limiter = ConcurrencyCoordinator(DEFAULT_MAX_TOTAL_CONCURRENCY)
    await limiter.start()
    jobs = JobManager(hub, request_limiter=limiter)
    try:
        async with websockets.serve(
            lambda ws: handler(ws, hub, jobs), host, port
        ):
            _publish_auth_token()
            log(
                f"[backend] 监听 ws://{host}:{port}（Ctrl+C 停止）"
                + ("，最后一个客户端断开后自动退出" if _exit_with_last_client else "")
            )
            if _exit_with_last_client:
                asyncio.create_task(_watch_for_first_client())
            await _shutdown.wait()
    except OSError as exc:
        log(f"[backend] 启动失败：无法监听 ws://{host}:{port}")
        log(f"        原始错误：{exc}")
        raise SystemExit(1) from exc
    finally:
        await jobs.shutdown()
        await limiter.close()
    log("[backend] 已停止")


def main() -> None:
    global _exit_with_last_client, _linger_sec, _no_client_timeout
    global _auth_token, _auth_required, _auth_token_file
    parser = argparse.ArgumentParser(description="日文轻小说翻译器 Godot 后端（WebSocket）")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--log-file", default="")
    parser.add_argument("--exit-with-last-client", action="store_true")
    parser.add_argument("--linger-sec", type=float, default=DEFAULT_LINGER_SEC)
    parser.add_argument("--no-client-timeout", type=float, default=DEFAULT_NO_CLIENT_TIMEOUT_SEC)
    parser.add_argument(
        "--auth-token-file",
        default="",
        help="包含本次运行随机令牌的受限文件路径（令牌本身不进命令行或日志）",
    )
    parser.add_argument(
        "--dev-no-auth",
        action="store_true",
        help="仅本机开发调试：显式关闭控制通道认证（不自动回退）",
    )
    args = parser.parse_args()
    _exit_with_last_client = bool(args.exit_with_last_client)
    _linger_sec = max(0.0, args.linger_sec)
    _no_client_timeout = max(0.0, args.no_client_timeout)
    open_log_file(args.log_file)
    if args.dev_no_auth and args.auth_token_file:
        log("[backend] --dev-no-auth 不能与 --auth-token-file 同时使用")
        close_log_file()
        raise SystemExit(2)
    if args.dev_no_auth:
        _auth_required = False
        _auth_token = ""
        _auth_token_file = ""
        log("[backend] 警告：已显式启用 --dev-no-auth；本机控制通道不做令牌认证")
    else:
        if not args.auth_token_file:
            log(
                "[backend] 拒绝启动：缺少 --auth-token-file；"
                "需要由启动器生成随机令牌，或显式使用 --dev-no-auth 调试"
            )
            close_log_file()
            raise SystemExit(2)
        try:
            _auth_token = _load_auth_token(args.auth_token_file)
        except RuntimeError as exc:
            log(f"[backend] 拒绝启动：{exc}")
            close_log_file()
            raise SystemExit(2) from exc
        _auth_required = True
        _auth_token_file = args.auth_token_file
    log(f"[backend] 启动 Python={sys.executable} config={CONFIG_PATH}")
    try:
        asyncio.run(serve(args.host, args.port))
    except KeyboardInterrupt:
        log("[backend] 收到 Ctrl+C，退出")
    finally:
        close_log_file()


if __name__ == "__main__":
    main()
