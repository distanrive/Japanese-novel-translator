"""End-to-end book pipeline: scans -> OCR -> cleanup -> translation -> Markdown."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .api_client import ApiClient
from .api_providers import get_provider, provider_requires_api_key
from .config import (
    PROJECT_ROOT,
    AppConfig,
    resolve_api_key,
    resolve_paragraph_merge_api_key,
)
from .document import DocumentBuildError, build_document
from .errors import MissingApiKeyError, PipelineCancelled, StageError
from .exporter import export_book
from .glossary import GlossaryEntry, load_glossary, save_glossary
from .glossary import merge_glossaries
from .glossary_candidates import (
    extract_glossary_candidates,
    load_glossary_candidates,
    merge_candidates,
    write_glossary_candidates,
)
from .glossary_generation import (
    GeneratedGlossary,
    generate_glossary,
    merge_generated_glossary,
    render_generation_review,
)
from .images import inspect_images
from .manifest import (
    IMAGE_KINDS,
    load_manifest,
    mark_page_failed,
    prepare_manifest,
    reuse_compatibility_error,
    save_manifest,
    validate_cached_ocr,
)
from .ndlocr48_engine import NDLOCR48OcrEngine, resolve_ndlocr48_python
from .ocr_engine import (
    OcrEngineError,
    compact_lines,
    extract_lines,
)
from .quality import (
    ACCEPT_DECISIONS,
    QualityGateError,
    evaluate_lines,
    page_retry_reasons,
    status_for_retry,
)
from .prompting import default_prompt_bundle, load_prompt_bundle, load_style_notes
from .paragraph_merge import (
    ParagraphMergeSummary,
    load_saved_layout,
    merge_api_settings,
    merge_paragraphs,
)
from .translation_units import (
    build_translation_units,
    document_sources,
    load_translation_units,
    validate_translation_units,
    write_translation_units,
)
from .reports import (
    CORRECTION_FIELDS,
    FAILED_PAGE_FIELDS,
    MARGIN_FIELDS,
    NOISE_FIELDS,
    RETRY_FIELDS,
    RUBY_FIELDS,
    read_csv_rows,
    write_csv,
    write_ocr_quality_report,
    write_run_summary,
    write_translation_reports,
)
from .translator import (
    TranslationService,
    TranslationSummary,
    build_chunks,
)
from .utils import atomic_write_json, atomic_write_text, read_json, safe_stem, utc_now

ProgressCallback = Callable[[str, int, int, str], None]
LogCallback = Callable[[str, str], None]
OcrEngineFactory = Callable[[Any], Any]
_ACTIVE_LOG_DIRS: set[Path] = set()
_ACTIVE_LOG_LOCK = threading.Lock()


def _mark_active_log_dir(logs_dir: Path) -> None:
    with _ACTIVE_LOG_LOCK:
        try:
            _ACTIVE_LOG_DIRS.add(logs_dir.resolve())
        except OSError:
            _ACTIVE_LOG_DIRS.add(logs_dir)


@dataclass
class PipelineResult:
    input_dir: Path
    output_dir: Path
    jp_markdown: Path
    zh_markdown: Path | None
    assets_dir: Path | None
    reports_dir: Path
    page_count: int
    text_blocks: int
    translated_blocks: int
    image_count: int
    chunks: int
    parse_only: bool
    warnings: list[str] = field(default_factory=list)
    quality_blocked_pages: list[int] = field(default_factory=list)
    failed_pages: list[int] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    api_calls: int = 0
    model: str = ""
    provider: str = ""
    protocol: str = ""
    paragraph_merge: dict[str, Any] = field(default_factory=dict)
    glossary_entries_used: int = 0
    glossary_generation: dict[str, Any] = field(default_factory=dict)
    elapsed_seconds: float = 0.0


class Reporter:
    def __init__(
        self,
        log_path: Path,
        log_callback: LogCallback | None,
        progress_callback: ProgressCallback | None,
        *,
        keep: int = 20,
    ) -> None:
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        _mark_active_log_dir(self.log_path.parent)
        # ``run.log`` is the concise user-facing log.  ``run_detail.log`` keeps
        # every message (including per-page/per-batch routine diagnostics) for
        # local troubleshooting.  The detailed file also receives the normal
        # lines so it is a complete record of the run.
        self.detail_log_path = self.log_path.with_name("run_detail.log")
        self.archived_log = archive_run_log(self.log_path, keep)
        self.archived_detail_log = archive_run_log(
            self.detail_log_path, keep, prefix="run_detail"
        )
        for path in (self.log_path, self.detail_log_path):
            try:
                path.write_text("", encoding="utf-8")
            except OSError:
                pass
        self._log_callback = log_callback
        self._progress_callback = progress_callback
        # Translation chunks and merge batches can call the shared client's
        # logger from worker threads.  Serialize file writes and UI callbacks
        # so one-line GUI events cannot interleave.
        self._lock = threading.RLock()

    @staticmethod
    def _normalize_level(level: str) -> str:
        normalized = str(level or "INFO").strip().upper()
        if normalized in {"WARN", "WARNING"}:
            return "WARN"
        if normalized in {"ERROR", "CRITICAL"}:
            return "ERROR"
        if normalized == "DEBUG":
            return "DEBUG"
        return "INFO"

    def log(self, message: str, level: str = "INFO", detail: bool = False) -> None:
        """Write one log line.

        ``detail=True`` and DEBUG lines go only to ``run_detail.log``; normal
        WARN/ERROR lines go to both files and to the GUI/CLI callback.  The
        callback receives ``(message, level)`` so the GUI can colour real
        warnings/errors instead of guessing from text prefixes.
        """

        normalized = self._normalize_level(level)
        with self._lock:
            stamp = datetime.now().strftime("%H:%M:%S")
            line = f"[{stamp}] {normalized} {message}\n"
            self._append_line(self.detail_log_path, line)
            if detail or normalized == "DEBUG":
                return
            self._append_line(self.log_path, line)
            if self._log_callback:
                self._log_callback(message, normalized)

    @staticmethod
    def _append_line(path: Path, line: str) -> None:
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass

    def detail(self, message: str, level: str = "INFO") -> None:
        self.log(message, level, detail=True)

    def warn(self, message: str) -> None:
        self.log(message, "WARN")

    def error(self, message: str) -> None:
        self.log(message, "ERROR")

    def display_path(self, path: str | Path, *, base: str | Path | None = None) -> str:
        """Return a path suitable for the concise log (relative when possible)."""

        candidate = Path(path)
        roots = [Path(base)] if base is not None else []
        roots.append(self.log_path.parent.parent.parent)
        resolved = None
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        for root in roots:
            try:
                return resolved.relative_to(Path(root).resolve()).as_posix()
            except (OSError, ValueError):
                continue
        return candidate.name

    def progress(self, phase: str, current: int, total: int, message: str) -> None:
        with self._lock:
            if self._progress_callback:
                self._progress_callback(phase, current, total, message)


def format_elapsed_duration(seconds: float) -> str:
    """Human-readable duration for stage timing log lines."""

    rounded = round(max(0.0, float(seconds)), 1)
    if rounded < 60.0:
        return f"{rounded:.1f} 秒"
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分 {secs} 秒"
    return f"{minutes} 分 {secs} 秒"


class StageTimer:
    """Log start/end wall-clock times and elapsed duration for a major stage.

    Messages go through the regular Reporter.log path, so they appear in both
    ``work/logs/run.log`` and the GUI/CLI log stream.
    """

    def __init__(self, reporter: Reporter, name: str) -> None:
        self.reporter = reporter
        self.name = name
        self._started_at: datetime | None = None
        self._started_monotonic = 0.0

    def start(self) -> "StageTimer":
        self._started_at = datetime.now()
        self._started_monotonic = time.monotonic()
        # The file/UI timestamp is added by Reporter; do not repeat the clock
        # time inside the message.
        self.reporter.log(f"阶段开始：{self.name}")
        return self

    def finish(self) -> float:
        elapsed = time.monotonic() - self._started_monotonic
        self.reporter.log(
            f"阶段结束：{self.name}，用时 {format_elapsed_duration(elapsed)}"
        )
        return elapsed


def archive_run_log(log_path: Path, keep: int, *, prefix: str = "run") -> Path | None:
    """Rotate the previous run log and keep at most ``keep - 1`` archives."""

    log_path = Path(log_path)
    logs_dir = log_path.parent
    # Timestamped archives look like ``run_20270102T...Z.log``.  Matching the
    # leading digit keeps the normal and detailed archive families separate.
    archives = sorted(logs_dir.glob(f"{prefix}_[0-9]*.log"))
    archived: Path | None = None
    keep = max(0, int(keep))
    try:
        has_content = log_path.exists() and log_path.stat().st_size > 0
    except OSError:
        has_content = False
    if keep >= 2 and has_content:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        candidate = logs_dir / f"{prefix}_{stamp}.log"
        serial = 1
        while candidate.exists():
            candidate = logs_dir / f"{prefix}_{stamp}-{serial}.log"
            serial += 1
        try:
            log_path.replace(candidate)
            archived = candidate
            archives.append(candidate)
        except OSError:
            archived = None
    archives = sorted(logs_dir.glob(f"{prefix}_[0-9]*.log"))
    allowed = max(0, keep - 1) if keep >= 2 else 0
    for old in archives[:-allowed] if allowed else archives:
        try:
            old.unlink()
        except OSError:
            pass
    return archived


def _close_ocr_engine(engine: Any) -> None:
    close = getattr(engine, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - cleanup must not mask the real error
            pass


_ABSOLUTE_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\)[^\s'\"<>|]+")


def _sanitize_error_text(
    error: BaseException | str, roots: tuple[str | Path, ...] = ()
) -> str:
    """Remove local absolute paths from a message intended for the concise log.

    The full exception (and manifest/failed_pages.csv) still records the exact
    reason for local diagnosis; only the default log/GUI copy is sanitized.
    """

    text = str(error)
    for root in roots:
        raw = str(root)
        if not raw:
            continue
        for variant in (raw, raw.replace("\\", "/"), raw.replace("/", "\\")):
            if variant:
                text = text.replace(variant, "<本地路径>")
    return _ABSOLUTE_PATH_RE.sub("<本地路径>", text)


sanitize_error_text = _sanitize_error_text


def append_fatal_error_log(
    output_dir: str | Path,
    error: BaseException,
    *,
    input_dir: str | Path | None = None,
) -> None:
    """Record an uncaught pipeline error in the worker's existing log files."""

    logs_dir = Path(output_dir) / "work" / "logs"
    if not logs_dir.is_dir():
        return
    try:
        resolved_logs_dir = logs_dir.resolve()
    except OSError:
        resolved_logs_dir = logs_dir
    with _ACTIVE_LOG_LOCK:
        if resolved_logs_dir not in _ACTIVE_LOG_DIRS:
            # Never append a failure to logs left behind by an unrelated run
            # (for example an input/API-key error before Reporter starts).
            return
    roots: tuple[str | Path, ...] = (output_dir,)
    if input_dir is not None:
        roots = (input_dir, output_dir)
    stamp = datetime.now().strftime("%H:%M:%S")
    safe = _sanitize_error_text(error, roots)
    normal = f"[{stamp}] ERROR 运行失败：{type(error).__name__}: {safe}\n"
    detail = f"[{stamp}] ERROR 运行失败：{type(error).__name__}: {error}\n"
    for name, line in (("run.log", normal), ("run_detail.log", detail)):
        try:
            with (logs_dir / name).open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass


def _start_ocr_engines(factory: Callable[[], Any], count: int) -> list[Any]:
    """Create ``count`` independent engines, then return them or close all.

    Worker model loading is the slow part of OCR startup.  Starting the
    persistent workers in parallel shortens that wall time; each engine is
    still a separate process and is only ever called by one lane thread.
    If any worker fails to start, every successfully started sibling is closed
    and the first initialization error is raised.  A cancellation during
    startup is propagated as ``PipelineCancelled``.
    """

    engines: list[Any] = []
    errors: list[BaseException] = []
    workers = max(1, int(count))
    with ThreadPoolExecutor(
        max_workers=workers, thread_name_prefix="jnt-ocr-init"
    ) as executor:
        futures = [executor.submit(factory) for _ in range(workers)]
        for future in futures:
            try:
                engines.append(future.result())
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                errors.append(exc)
    if errors:
        for engine in engines:
            _close_ocr_engine(engine)
        for exc in errors:
            if isinstance(exc, PipelineCancelled):
                raise exc
        for exc in errors:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise exc
        first = errors[0]
        if isinstance(first, OcrEngineError):
            raise first
        raise OcrEngineError(str(first)) from first
    return engines


def _check_cancelled(stop_event: threading.Event | None) -> None:
    if stop_event is not None and stop_event.is_set():
        raise PipelineCancelled("任务已停止")


def _page_stem(index: int) -> str:
    return f"page_{int(index):04d}"


def _raw_path(raw_dir: Path, index: int) -> Path:
    return raw_dir / f"{_page_stem(index)}.json"


def _load_raw_lines(path: Path):
    data = read_json(path, default=None)
    if not isinstance(data, dict):
        raise DocumentBuildError(f"OCR 缓存文件损坏或不存在：{path}")
    return extract_lines(data)


def _resolve_glossary_path(raw: str, input_dir: Path) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    candidates = [Path.cwd() / path, PROJECT_ROOT / path, input_dir / path]
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return (PROJECT_ROOT / path).resolve()


def _page_metrics_from_evaluation(evaluation: Any) -> dict[str, Any]:
    return {
        "kind": evaluation.kind,
        "kind_reason": evaluation.reason,
        "writing_mode": evaluation.writing_mode,
        "ruby_count": len(evaluation.ruby_rows),
        "raw_box_count": evaluation.raw_box_count,
        "box_count": evaluation.box_count,
        "char_count": evaluation.char_count,
        "mean_confidence": evaluation.mean_confidence,
        "text_density": evaluation.text_density,
        "text_plausibility": evaluation.text_plausibility,
        "line_min_confidence": evaluation.line_min_confidence,
        "low_confidence_line_count": evaluation.low_confidence_line_count,
        "decoration_line_count": evaluation.decoration_line_count,
        "suspicious_lines": list(evaluation.suspicious_lines),
    }


def run_pipeline(
    input_dir: str | Path,
    output_dir: str | Path,
    config: AppConfig,
    *,
    parse_only: bool = False,
    force_ocr: bool = False,
    continue_on_page_error: bool = False,
    reuse_ocr: bool = False,
    translate_only: bool = False,
    export_only: bool = False,
    progress_callback: ProgressCallback | None = None,
    log_callback: LogCallback | None = None,
    stop_event: threading.Event | None = None,
    api_key: str | None = None,
    client: Any | None = None,
    paragraph_merge_client: Any | None = None,
    glossary_client: Any | None = None,
    ocr_engine_factory: OcrEngineFactory | None = None,
) -> PipelineResult:
    started = time.monotonic()
    run_started_at = datetime.now()
    input_dir = Path(input_dir).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    config.normalize()
    if translate_only and export_only:
        raise StageError("--translate-only 与 --export-only 不能同时使用")
    if export_only and parse_only:
        raise StageError("--export-only 不能与 --parse-only 同时使用")
    reuse_ocr = bool(reuse_ocr or translate_only or export_only)
    if force_ocr and reuse_ocr:
        raise StageError("--force-ocr 与复用 OCR 缓存/仅导出阶段不能同时使用")
    api_provider = get_provider(config.api.provider)
    api_label = api_provider.label
    if not input_dir.exists():
        raise FileNotFoundError(f"输入文件夹不存在：{input_dir}")
    if not input_dir.is_dir():
        raise NotADirectoryError(f"输入路径不是文件夹：{input_dir}")

    prompt_bundle = default_prompt_bundle()
    style_notes = ""
    if not parse_only and not export_only:
        prompt_bundle = load_prompt_bundle(config.translation.prompt_path or None)
        style_notes = load_style_notes(
            config.translation.style_notes_path or None, input_dir=input_dir
        )

    resolved_key = ""
    if not parse_only and not export_only and client is None:
        resolved_key = resolve_api_key(config, explicit=api_key)
        if not resolved_key and provider_requires_api_key(config.api.provider):
            env_names = " / ".join(api_provider.env_vars)
            env_hint = f"，或设置环境变量 {env_names}" if env_names else ""
            raise MissingApiKeyError(
                f"未配置 {api_label} API Key。请在 GUI 中填写并保存{env_hint}；"
                "只解析图片可勾选“仅解析”。"
            )
    merge_settings = None
    merge_key = ""
    if config.paragraph_merge.enabled and not parse_only and not export_only:
        merge_settings = merge_api_settings(config)
        # A caller-supplied primary client can also serve the optional pass when
        # it uses the primary API; otherwise resolve credentials only for the
        # selected provider.  The main provider's worker override is never
        # reused for a different secondary provider.
        if paragraph_merge_client is None and not (
            client is not None and merge_settings.source == "translation"
        ):
            merge_key = resolve_paragraph_merge_api_key(
                config, main_explicit_key=resolved_key
            )
            if (
                provider_requires_api_key(merge_settings.provider)
                and not merge_key
            ):
                merge_provider = get_provider(merge_settings.provider)
                env_hint = (
                    "或设置环境变量 " + " / ".join(merge_provider.env_vars)
                    if merge_provider.env_vars
                    else ""
                )
                raise MissingApiKeyError(
                    "已启用段落合并，但第二模型 "
                    f"（{merge_provider.label} / {merge_settings.model}）"
                    f"未配置 API Key：请在「配置」页为对应供应商保存密钥，{env_hint}；"
                    "或把段落合并模型改为“与主翻译 API 相同”。"
                )
    _check_cancelled(stop_event)

    images = inspect_images(input_dir, allow_invalid=continue_on_page_error)
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir = output_dir / "work"
    raw_dir = work_dir / "ocr_raw"
    text_dir = work_dir / "ocr_text"
    reports_dir = work_dir / "reports"
    logs_dir = work_dir / "logs"
    manifest_path = work_dir / "manifest.json"
    retry_csv_path = reports_dir / "ocr_retry.csv"
    quality_report_path = reports_dir / "ocr_quality.md"
    cache_path = work_dir / "translation_cache.sqlite3"
    translation_units_path = work_dir / "translation_units.jsonl"
    candidates_path = work_dir / "glossary_candidates.jsonl"
    generated_glossary_path = work_dir / "generated_glossary.json"
    glossary_generation_meta_path = reports_dir / "glossary_generation.json"
    glossary_generation_review_path = reports_dir / "glossary_generation.md"
    paragraph_layout_path = work_dir / "paragraph_layout.json"
    paragraph_cache_path = work_dir / "paragraph_layout_cache.json"
    for directory in (work_dir, raw_dir, text_dir, reports_dir, logs_dir):
        directory.mkdir(parents=True, exist_ok=True)

    reporter = Reporter(
        logs_dir / "run.log",
        log_callback,
        progress_callback,
        keep=config.runtime.log_keep,
    )
    reporter.progress("prepare", 0, 1, "扫描图片并准备页面清单")
    reporter.log(
        f"运行开始：{run_started_at.strftime('%Y-%m-%d %H:%M:%S')}"
        f"（版本 {__version__}）"
    )
    # The concise log keeps only folder names; full paths are in run_detail.log.
    reporter.log(f"输入：{input_dir.name}")
    reporter.log(f"输出：{output_dir.name}")
    reporter.detail(f"输入文件夹：{input_dir}")
    reporter.detail(f"输出文件夹：{output_dir}")
    reporter.log(f"发现图片 {len(images)} 张")
    if reporter.archived_log is not None:
        reporter.log(f"上次运行日志已归档：{reporter.archived_log.name}")
    if reporter.archived_detail_log is not None:
        reporter.detail(f"上次明细日志已归档：{reporter.archived_detail_log}")
    if parse_only:
        reporter.log("当前为仅解析模式：只生成 OCR 文本和日文 Markdown，不调用翻译")

    glossary_entries: list[GlossaryEntry] = []
    manual_glossary_entries: list[GlossaryEntry] = []
    if not parse_only and not export_only:
        series_entries: list[GlossaryEntry] = []
        if config.translation.series_glossary_path:
            series_path = _resolve_glossary_path(
                config.translation.series_glossary_path, input_dir
            )
            if not series_path.exists() or not series_path.is_file():
                raise FileNotFoundError(f"系列术语表文件不存在：{series_path}")
            series_entries = load_glossary(series_path)
            reporter.log(
                f"系列术语表：{series_path.name}（{len(series_entries)} 条）"
            )
            reporter.detail(f"系列术语表路径：{series_path}")
        book_entries: list[GlossaryEntry] = []
        if config.translation.glossary_path:
            glossary_path = _resolve_glossary_path(
                config.translation.glossary_path, input_dir
            )
            if not glossary_path.exists() or not glossary_path.is_file():
                raise FileNotFoundError(f"术语表文件不存在：{glossary_path}")
            book_entries = load_glossary(glossary_path)
            reporter.log(
                f"术语表：{glossary_path.name}（{len(book_entries)} 条）"
                if book_entries
                else f"术语表为空：{glossary_path.name}"
            )
            reporter.detail(f"术语表路径：{glossary_path}")
        manual_glossary_entries = merge_glossaries(series_entries, book_entries)
        glossary_entries = list(manual_glossary_entries)

    ocr_stage = StageTimer(reporter, "OCR 与质量检查").start()
    if reuse_ocr:
        # Validate compatibility without writing anything. A failed reuse call
        # must never invalidate a previously compatible OCR cache/signatures.
        reuse_error = reuse_compatibility_error(
            load_manifest(manifest_path), images, config, raw_dir=raw_dir
        )
        if reuse_error:
            raise StageError(
                "无法复用 OCR：" + reuse_error
                + "。请先不带 --reuse-ocr / --translate-only / --export-only 正常运行一次。"
            )

    manifest = prepare_manifest(
        manifest_path,
        input_dir,
        images,
        config,
        force_ocr=force_ocr,
    )
    pages = manifest["pages"]
    if reuse_ocr:
        missing_pages = []
        for page in pages:
            if page.get("export_status") == "failed":
                continue
            status = page.get("ocr_status")
            if status == "done":
                if not _raw_path(raw_dir, int(page["index"])).exists():
                    missing_pages.append(int(page["index"]))
            elif status != "skipped":
                missing_pages.append(int(page["index"]))
        if missing_pages:
            raise StageError(
                "当前配置/缓存无法复用 OCR：缺少兼容的 OCR 结果页 "
                + "、".join(str(index) for index in missing_pages)
                + "。请先不带 --reuse-ocr/--translate-only/--export-only 正常运行一次 OCR。"
            )
        invalidated = 0
        reporter.log("复用已有 OCR 缓存：不加载 OCR 引擎、不重新识别页面")
    else:
        invalidated = validate_cached_ocr(manifest, raw_dir)
        if invalidated:
            reporter.log(f"有 {invalidated} 页的 OCR 缓存缺失或上次失败，将重新识别")
    preflight_failed = [
        int(page["index"])
        for page in pages
        if page.get("failure_stage") == "preflight"
    ]
    if preflight_failed:
        reporter.warn(
            "图片预检失败页："
            + "、".join(str(index) for index in preflight_failed)
            + "（继续模式：输出中不包含这些页，详见 work/reports/failed_pages.csv）"
        )
    image_page_count = sum(page.get("kind") in IMAGE_KINDS for page in pages)
    skipped_page_count = sum(
        page.get("ocr_status") == "skipped" and page.get("kind") not in IMAGE_KINDS
        for page in pages
    )
    pending_page_count = sum(page.get("ocr_status") == "pending" for page in pages)
    reporter.log(
        f"页面清单：共 {len(pages)} 页，"
        f"文件名指定封面/插图页 {image_page_count}，"
        f"跳过页 {skipped_page_count}，待 OCR 分类 {pending_page_count}"
    )

    # ------------------------------------------------------------- OCR pass
    _check_cancelled(stop_event)
    ocr_total = sum(
        page.get("ocr_status") in {"pending", "done"} for page in manifest["pages"]
    )
    ocr_done = sum(page.get("ocr_status") == "done" for page in manifest["pages"])
    reporter.progress("ocr", ocr_done, ocr_total, f"OCR 识别 {ocr_done} / {ocr_total} 页")
    pending = (
        []
        if reuse_ocr
        else [page for page in manifest["pages"] if page.get("ocr_status") == "pending"]
    )
    ocr_workers_used = 0
    ocr_devices: list[str] = []
    if not pending:
        reporter.log("所有页面的 OCR 结果均已缓存")
    else:
        _check_cancelled(stop_event)
        # One task, K persistent full OCR workers.  The calling thread is the
        # only writer of manifest/raw/logs; each engine is used by exactly one
        # lane thread and pages are handed out dynamically from one queue.
        # K=1 keeps the historical serial path (still one worker process).
        worker_count = max(1, min(int(config.ocr.concurrency), len(pending)))
        engine_factory = ocr_engine_factory
        if engine_factory is None:
            ndlocr48_python = resolve_ndlocr48_python(config.ocr.ndlocr48_python)
            if ndlocr48_python is None:
                raise OcrEngineError(
                    "未找到 NDLOCR-Lite 检测 + 48px 识别的本地运行环境。"
                    "请先运行 `python scripts/install_ndlocr48.py` 安装"
                    "（仅首次需要联网，包含 NDLOCR 检测模型、48px 权重与 "
                    "PyTorch 独立环境）。"
                )
            reporter.log(
                f"启动 {worker_count} 个本地 OCR 进程"
                f"（设备 {config.ocr.ndlocr48_device}）"
            )
            reporter.detail(f"OCR 运行环境：{ndlocr48_python}")
            ndlocr48_timeout = max(600, int(config.api.timeout_seconds))
            engine_factory = lambda _cfg: NDLOCR48OcrEngine(
                python_executable=ndlocr48_python,
                device=config.ocr.ndlocr48_device,
                timeout_seconds=ndlocr48_timeout,
                stop_event=stop_event,
                on_log=reporter.log,
            )
        else:
            reporter.log(f"启动 {worker_count} 个本地 OCR 进程")

        def create_engine() -> Any:
            try:
                return engine_factory(config.ocr)
            except PipelineCancelled:
                raise
            except OcrEngineError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise OcrEngineError(str(exc)) from exc

        engines = _start_ocr_engines(create_engine, worker_count)
        pending_indices = [int(page["index"]) for page in pending]
        page_by_index = {int(page["index"]): page for page in pending}
        next_position = 0
        position_lock = threading.Lock()
        abort_dispatch = threading.Event()
        results: queue.Queue[tuple[str, Any, Any, int]] = queue.Queue()
        threads: list[threading.Thread] = []
        error_records: list[tuple[int | None, BaseException]] = []
        cancelled: PipelineCancelled | None = None

        def take_next_page() -> int | None:
            nonlocal next_position
            if stop_event is not None and stop_event.is_set():
                return None
            if abort_dispatch.is_set():
                return None
            with position_lock:
                if next_position >= len(pending_indices):
                    return None
                value = pending_indices[next_position]
                next_position += 1
                return value

        def start_lane(worker_index: int) -> None:
            engine = engines[worker_index]

            def lane() -> None:
                try:
                    while True:
                        if stop_event is not None and stop_event.is_set():
                            return
                        if abort_dispatch.is_set():
                            return
                        page_index = take_next_page()
                        if page_index is None:
                            return
                        try:
                            raw_lines = engine.recognize(
                                input_dir / page_by_index[page_index]["filename"]
                            )
                        except PipelineCancelled:
                            return
                        except BaseException as exc:  # noqa: BLE001
                            # Stop this lane after any page error.  The main
                            # thread decides: continue mode starts a fresh lane
                            # on the same engine, default mode aborts dispatch.
                            # K=1 therefore keeps strict serial stop-on-error
                            # semantics without racing ahead to the next page.
                            results.put(("error", page_index, exc, worker_index))
                            return
                        results.put(("ok", page_index, raw_lines, worker_index))
                finally:
                    results.put(("lane_done", None, None, worker_index))

            thread = threading.Thread(
                target=lane,
                name=f"jnt-ocr-lane-{worker_index + 1}",
                daemon=True,
            )
            threads.append(thread)
            thread.start()

        def record_error(page_index: int | None, exc: BaseException) -> None:
            error_records.append((page_index, exc))

        try:
            devices = sorted(
                {
                    str(getattr(engine, "actual_device", "") or "")
                    for engine in engines
                    if str(getattr(engine, "actual_device", "") or "")
                }
            )
            if len(devices) > 1:
                reporter.warn(
                    "OCR 进程设备不一致：" + "、".join(devices)
                    + "；页面耗时可能不均匀"
                )
            if worker_count > 1 and devices == ["cpu"]:
                reporter.warn(
                    "OCR 并发运行在 CPU 模式，可能因 CPU 争用而收益有限"
                )
            if worker_count > 1 and "cuda" in devices:
                reporter.warn(
                    "OCR 并发大于 1 为实验性设置：多个 worker 共用同一 GPU 时"
                    "可能因争用而变慢；仅在本机实测更快时保留"
                )
            if devices:
                reporter.log(
                    f"OCR 进程就绪：{worker_count} 个（实际设备 "
                    + "、".join(devices)
                    + "）"
                )
            ocr_workers_used = worker_count
            ocr_devices = list(devices)
            for worker_index in range(len(engines)):
                start_lane(worker_index)
            lanes_remaining = len(engines)
            while lanes_remaining > 0:
                if stop_event is not None and stop_event.is_set():
                    abort_dispatch.set()
                    if cancelled is None:
                        cancelled = PipelineCancelled("任务已停止")
                try:
                    kind, page_index, payload, worker_index = results.get(
                        timeout=0.25
                    )
                except queue.Empty:
                    if stop_event is not None and stop_event.is_set():
                        abort_dispatch.set()
                        if cancelled is None:
                            cancelled = PipelineCancelled("任务已停止")
                    continue
                if kind == "lane_done":
                    lanes_remaining -= 1
                    continue
                page = (
                    page_by_index.get(int(page_index))
                    if page_index is not None
                    else None
                )
                if kind == "ok":
                    if page is None:
                        continue
                    index = int(page_index)
                    try:
                        evaluation = evaluate_lines(payload, page, config.ocr)
                        atomic_write_json(
                            _raw_path(raw_dir, index), compact_lines(payload)
                        )
                        page.update(_page_metrics_from_evaluation(evaluation))
                        page.update(
                            {
                                "ocr_status": "done",
                                "ocr_error": "",
                                "ocr_retry_status": "",
                                "retry_reasons": [],
                                "retry_blocking_reasons": [],
                                "retry_variant": "",
                                "review_accepted": False,
                                "export_status": "pending",
                                "failure_stage": "",
                                "failure_reason": "",
                            }
                        )
                        save_manifest(manifest_path, manifest)
                    except PipelineCancelled:
                        abort_dispatch.set()
                        if cancelled is None:
                            cancelled = PipelineCancelled("任务已停止")
                        continue
                    except Exception as exc:  # noqa: BLE001
                        if not continue_on_page_error:
                            abort_dispatch.set()
                        try:
                            mark_page_failed(page, "ocr", str(exc))
                            save_manifest(manifest_path, manifest)
                        except Exception:
                            abort_dispatch.set()
                            record_error(index, exc)
                            continue
                        reporter.detail(
                            f"OCR 失败原始错误（第 {index} 页）："
                            f"{type(exc).__name__}: {exc}",
                            "ERROR",
                        )
                        if (
                            continue_on_page_error
                            and not error_records
                            and cancelled is None
                        ):
                            reporter.warn(
                                f"第 {index} 页 OCR 失败，已记录到失败页报告并继续："
                                + f"{type(exc).__name__}: "
                                + _sanitize_error_text(exc, (input_dir, output_dir))
                            )
                            continue
                        record_error(index, exc)
                        abort_dispatch.set()
                        continue
                    ocr_done += 1
                    reporter.progress(
                        "ocr",
                        ocr_done,
                        ocr_total,
                        f"OCR 识别 {ocr_done} / {ocr_total} 页",
                    )
                    reporter.detail(
                        f"OCR 第 {index:04d} 页 {page['filename']}：{page['kind']}，"
                        f"字符 {page['char_count']}，置信度 {page['mean_confidence']}"
                        f"（累计完成 {ocr_done}/{ocr_total}）"
                    )
                    continue
                if kind != "error":
                    continue
                exc = payload
                if isinstance(exc, PipelineCancelled):
                    abort_dispatch.set()
                    if cancelled is None:
                        cancelled = PipelineCancelled("任务已停止")
                    continue
                if cancelled is not None:
                    abort_dispatch.set()
                    continue
                if page_index is not None:
                    reporter.detail(
                        f"OCR 失败原始错误（第 {int(page_index)} 页）："
                        f"{type(exc).__name__}: {exc}",
                        "ERROR",
                    )
                if not continue_on_page_error:
                    # Stop handing out pages before persisting the failure so
                    # no other idle lane can start another page meanwhile.
                    abort_dispatch.set()
                fatal = bool(getattr(exc, "engine_fatal", False))
                if page is not None and not fatal:
                    try:
                        mark_page_failed(page, "ocr", str(exc))
                        save_manifest(manifest_path, manifest)
                    except Exception as save_exc:
                        fatal = True
                        exc = save_exc
                if fatal or page is None:
                    abort_dispatch.set()
                    record_error(
                        int(page_index) if page_index is not None else None, exc
                    )
                    continue
                index = int(page_index)
                if (
                    continue_on_page_error
                    and not error_records
                ):
                    reporter.warn(
                        f"第 {index} 页 OCR 失败，已记录到失败页报告并继续："
                        + f"{type(exc).__name__}: "
                        + _sanitize_error_text(exc, (input_dir, output_dir))
                    )
                    # The lane exits after reporting any error.  Restart it on
                    # the same still-healthy engine so the remaining pages keep
                    # the configured worker count.
                    start_lane(worker_index)
                    lanes_remaining += 1
                    continue
                record_error(index, exc)
                abort_dispatch.set()
            if stop_event is not None and stop_event.is_set():
                if cancelled is None:
                    cancelled = PipelineCancelled("任务已停止")
        finally:
            abort_dispatch.set()
            # Closing the engines first unblocks any lane still waiting in a
            # worker response; joining then guarantees no lane outlives OCR.
            for engine in engines:
                _close_ocr_engine(engine)
            for thread in threads:
                thread.join(timeout=10.0)

        if cancelled is not None:
            raise cancelled
        if error_records:
            # Prefer a fatal worker/environment error; otherwise raise the
            # lowest failed page index so the reported error is deterministic
            # even when two in-flight pages fail in different orders.
            fatal_records = [
                item
                for item in error_records
                if getattr(item[1], "engine_fatal", False)
            ]
            if fatal_records:
                failed_index, error = fatal_records[0]
            else:
                failed_index, error = min(
                    error_records,
                    key=lambda item: (
                        item[0] is None,
                        item[0] if item[0] is not None else 0,
                    ),
                )
            for other_index, other_error in error_records:
                if other_error is error:
                    continue
                reporter.detail(
                    f"OCR 失败补充记录（第 {other_index} 页）："
                    f"{type(other_error).__name__}: {other_error}",
                    "ERROR",
                )
            safe_error = _sanitize_error_text(error, (input_dir, output_dir))
            if getattr(error, "engine_fatal", False):
                raise OcrEngineError(
                    f"OCR 进程故障，已停止全部 OCR 进程：{safe_error}"
                ) from error
            raise OcrEngineError(
                f"第 {failed_index} 页 OCR 失败：{safe_error}"
            ) from error
        ocr_done = sum(
            page.get("ocr_status") == "done" for page in manifest["pages"]
        )
        reporter.progress(
            "ocr",
            ocr_done,
            ocr_total,
            f"OCR 完成：成功 {ocr_done} / {ocr_total} 页",
        )
    reporter.log(
        f"页面分类：正文页 {sum(page.get('kind') == 'body' for page in manifest['pages'])}，"
        f"封面/插图页 {sum(page.get('kind') in IMAGE_KINDS for page in manifest['pages'])}，"
        f"跳过页 {sum(page.get('kind') in {'toc', 'copyright', 'blank'} for page in manifest['pages'])}"
    )

    # ---------------------------------------------------------- quality pass
    _check_cancelled(stop_event)
    prior_rows_list = read_csv_rows(retry_csv_path)
    prior_rows: dict[str, dict[str, str]] = {}
    for row in prior_rows_list:
        key = str(row.get("page", "")).strip().zfill(4)
        if key.strip("0"):
            prior_rows[key] = dict(row)

    new_retry_rows: dict[str, dict[str, Any]] = {}
    if not reuse_ocr:
        # Manifests written by quality-v2 (or older) already have valid OCR
        # raw caches but lack the new line-level metrics. Re-evaluate those
        # pages from their cached lines without reloading the OCR engine.
        for page in manifest["pages"]:
            if (
                page.get("ocr_status") != "done"
                or page.get("export_status") == "failed"
            ):
                continue
            if "text_plausibility" in page and "line_min_confidence" in page:
                continue
            index = int(page["index"])
            raw_lines = _load_raw_lines(_raw_path(raw_dir, index))
            evaluation = evaluate_lines(
                raw_lines, page, config.ocr, lock_kind=True
            )
            page.update(_page_metrics_from_evaluation(evaluation))
        for position, page in enumerate(manifest["pages"]):
            if (
                page.get("ocr_status") != "done"
                or page.get("export_status") == "failed"
            ):
                continue
            index = int(page["index"])
            page_key = f"{index:04d}"
            reasons, reference = page_retry_reasons(
                manifest["pages"], position, config.ocr
            )
            prior = prior_rows.get(page_key, {})
            prior_decision = str(prior.get("decision", "")).strip()
            if not reasons:
                page.update(
                    {
                        "ocr_retry_status": "not_needed",
                        "retry_reasons": [],
                        "retry_blocking_reasons": [],
                        "retry_variant": "",
                        "review_accepted": False,
                    }
                )
                continue
            had_low_confidence = any(
                reason.startswith("confidence<") for reason in reasons
            )
            status = status_for_retry(
                had_low_confidence=had_low_confidence,
                remaining_reasons=reasons,
                accepted=False,
            )
            if (
                prior_decision.lower() in ACCEPT_DECISIONS
                and status in {"blocking_review", "length_review", "short_page"}
            ):
                status = "accepted"
            page.update(
                {
                    "ocr_retry_status": status,
                    "retry_reasons": list(reasons),
                    "retry_blocking_reasons": list(reasons),
                    "retry_variant": "original",
                    "review_accepted": status == "accepted",
                }
            )
            new_retry_rows[page_key] = {
                "page": page_key,
                "file": page.get("filename", ""),
                "reasons": "; ".join(reasons),
                "reference_chars": "" if reference is None else reference,
                "baseline_confidence": page.get("mean_confidence"),
                "baseline_chars": page.get("char_count"),
                "chosen_variant": "original",
                "final_confidence": page.get("mean_confidence"),
                "final_chars": page.get("char_count"),
                "char_gain": 0,
                "status": status,
                "decision": prior_decision,
                "review_note": prior.get("review_note", ""),
                "attempts": json.dumps(
                    [
                        {
                            "variant": "original",
                            "confidence": page.get("mean_confidence"),
                            "chars": page.get("char_count"),
                        }
                    ],
                    ensure_ascii=False,
                ),
            }
        if new_retry_rows:
            blocking_count = sum(
                row.get("status") == "blocking_review"
                for row in new_retry_rows.values()
            )
            other_count = len(new_retry_rows) - blocking_count
            reporter.log(
                f"OCR 质量检查：{len(new_retry_rows)} 页有待复核/提示"
                f"（需复核 {blocking_count} 页，其他提示 {other_count} 页）；"
                f"详见 {reporter.display_path(retry_csv_path)} 与 "
                f"{reporter.display_path(quality_report_path)}",
                "WARN" if blocking_count else "INFO",
            )
        else:
            reporter.log("OCR 质量检查：没有需要人工复核的低质量页")
    elif reuse_ocr:
        reporter.log("复用 OCR 缓存：跳过质量标记刷新")

    merged_rows = {key: dict(row) for key, row in prior_rows.items()}
    merged_rows.update(new_retry_rows)
    pages_by_key = {f"{int(page['index']):04d}": page for page in manifest["pages"]}
    for key, row in list(merged_rows.items()):
        page = pages_by_key.get(key)
        if page is None:
            merged_rows.pop(key, None)
            continue
        status = str(page.get("ocr_retry_status", ""))
        if status in {"", "not_needed"}:
            merged_rows.pop(key, None)
            continue
        decision = str(row.get("decision", "")).strip().lower()
        if decision in ACCEPT_DECISIONS and status in {
            "blocking_review",
            "length_review",
            "short_page",
        }:
            page["ocr_retry_status"] = "accepted"
            page["review_accepted"] = True
            row["status"] = "accepted"
        else:
            row["status"] = status
            if status == "accepted":
                page["review_accepted"] = True
    sorted_rows = sorted(
        merged_rows.values(), key=lambda row: str(row.get("page", "")).zfill(4)
    )
    write_csv(retry_csv_path, RETRY_FIELDS, sorted_rows)
    save_manifest(manifest_path, manifest)
    write_ocr_quality_report(quality_report_path, manifest, config)

    failed_pages = sorted(
        int(page["index"])
        for page in manifest["pages"]
        if page.get("export_status") == "failed"
    )
    failed_report_path = reports_dir / "failed_pages.csv"
    failed_rows = [
        {
            "page": f"{int(page['index']):04d}",
            "filename": page.get("filename", ""),
            "stage": page.get("failure_stage", "unknown"),
            "reason": page.get("failure_reason", ""),
            "retryable": "yes" if page.get("failure_stage") != "preflight" else "after-fixing-file",
        }
        for page in manifest["pages"]
        if page.get("export_status") == "failed"
    ]
    write_csv(failed_report_path, FAILED_PAGE_FIELDS, failed_rows)
    if failed_pages:
        reporter.warn(
            f"失败页共 {len(failed_pages)} 页（未包含在导出中）："
            + "、".join(str(index) for index in failed_pages)
            + f"；详见 {reporter.display_path(failed_report_path)}"
        )

    blocking_pages = [
        int(page["index"])
        for page in manifest["pages"]
        if page.get("ocr_retry_status") == "blocking_review"
    ]
    if blocking_pages:
        reporter.warn(
            f"OCR 质量提示：有 {len(blocking_pages)} 页需要人工复核，"
            f"详见 {reporter.display_path(retry_csv_path)}"
        )
    if config.ocr.strict_gate and blocking_pages:
        raise QualityGateError(blocking_pages, retry_csv_path)

    ocr_stage.finish()

    # ------------------------------------------------------- build document
    parse_stage = StageTimer(reporter, "文本清理与段落重建").start()
    _check_cancelled(stop_event)
    reporter.progress("clean", 0, 1, "清理 OCR 文本并重建段落")
    raw_by_page = {}
    for page in manifest["pages"]:
        if page.get("kind") != "body":
            continue
        raw_path = _raw_path(raw_dir, int(page["index"]))
        if not raw_path.exists():
            raise DocumentBuildError(
                f"第 {int(page['index'])} 页缺少 OCR 缓存：{raw_path}"
            )
        raw_by_page[int(page["index"])] = _load_raw_lines(raw_path)
    build = build_document(manifest, raw_by_page, config)
    document = build.document
    for index, text in build.page_texts.items():
        atomic_write_text(text_dir / f"{_page_stem(index)}.txt", text)
    atomic_write_json(work_dir / "document.json", document.to_dict())
    write_csv(reports_dir / "ruby_candidates.csv", RUBY_FIELDS, build.ruby_rows)
    write_csv(
        reports_dir / "ocr_corrections.csv",
        CORRECTION_FIELDS,
        build.correction_rows,
    )
    write_csv(reports_dir / "margin_lines.csv", MARGIN_FIELDS, build.margin_rows)
    write_csv(reports_dir / "ocr_noise.csv", NOISE_FIELDS, build.noise_rows)
    if not document.items:
        raise DocumentBuildError(
            "未能从输入图片生成任何正文或插图。请检查页面类型识别结果与 OCR 质量报告。"
        )
    reporter.log(
        f"文本整理完成：{len(document.text_blocks())} 个文本块，"
        f"{len(document.image_blocks())} 张插图"
    )
    reporter.progress("clean", 1, 1, "文本整理完成")
    parse_stage.finish()

    # ---------------------------------------------- machine snapshot for reuse
    # Normal and translate-only runs never read a prior snapshot: it is a
    # machine-only export aid, not an editable review artifact.  Only
    # export-only loads and validates it so it can re-render without API calls.
    prior_units: list[dict[str, Any]] = []
    if export_only:
        if not translation_units_path.exists():
            raise StageError(
                "--export-only 需要已有的 work/translation_units.jsonl；"
                "请先完成一次翻译。"
            )
        prior_units = load_translation_units(translation_units_path)

    # ------------------------------------------- parse-stage glossary (1.6.0)
    # Runs after the parsed Japanese document exists and before translation.
    # Only Document TextBlocks are sent as local input; web queries are
    # restricted to Japanese/Chinese Wikipedia by the generator.
    generated_glossary_entries: list[GlossaryEntry] = []
    generated_entries_used = 0
    glossary_generation_metadata: dict[str, Any] = {}
    glossary_generation_performed = False
    translate_document = (
        not parse_only and not export_only and document.has_text()
    )
    if translate_document and config.glossary_generation.enabled:
        glossary_stage = StageTimer(reporter, "自动术语表生成").start()
        _check_cancelled(stop_event)
        reporter.progress("glossary", 0, 1, "解析后、翻译前：生成术语表")
        reporter.log(
            "术语表生成：仅依据解析后的日文正文与日文/中文维基百科"
            "（DeepSeek Search 返回网页正文；其它网站结果会被丢弃）"
        )
        generation_client = glossary_client
        owned_generation_client = False
        if generation_client is None and client is not None:
            # Caller-injected clients are used by tests/embedding; in normal
            # runs a dedicated client keeps glossary usage separate from the
            # translation summary below.
            generation_client = client
        if generation_client is None:
            generation_client = ApiClient.from_config(
                config,
                resolved_key,
                stop_event=stop_event,
                on_log=lambda message: reporter.log(message, "WARN"),
            )
            owned_generation_client = True
        try:
            generated: GeneratedGlossary = generate_glossary(
                document.text_blocks(),
                book_hint=input_dir.name,
                client=generation_client,
                config=config,
                on_log=reporter.log,
                on_progress=lambda current, total, message: reporter.progress(
                    "glossary", current, total, message
                ),
                stop_event=stop_event,
            )
        finally:
            if owned_generation_client and hasattr(generation_client, "close"):
                generation_client.close()
        generated_glossary_entries = list(generated.entries)
        glossary_generation_metadata = dict(generated.metadata)
        glossary_generation_performed = True
        save_glossary(generated_glossary_path, generated_glossary_entries)
        atomic_write_json(
            glossary_generation_meta_path, glossary_generation_metadata
        )
        atomic_write_text(
            glossary_generation_review_path,
            render_generation_review(glossary_generation_metadata),
        )
        glossary_entries, generated_entries_used = merge_generated_glossary(
            manual_glossary_entries, generated_glossary_entries
        )
        reporter.log(
            f"自动术语表已写入 {reporter.display_path(generated_glossary_path)}："
            f"{len(generated_glossary_entries)} 条，采用 {generated_entries_used} 条；"
            f"手工术语表 {len(manual_glossary_entries)} 条优先"
        )
        glossary_warnings = list(glossary_generation_metadata.get("warnings", []) or [])
        if glossary_warnings:
            reporter.warn(
                f"自动术语表生成有 {len(glossary_warnings)} 条警告，"
                f"已合并记录到 {reporter.display_path(glossary_generation_review_path)}"
            )
        reporter.progress("glossary", 1, 1, "术语表生成完成")
        glossary_stage.finish()
    elif not parse_only and not export_only and not document.has_text():
        reporter.log("文档没有可翻译的正文，跳过术语表生成与翻译")

    # ---------------------------------------------------------- translation
    translation_summary: TranslationSummary | None = None
    include_translation = False
    client_obj = client
    owned_client = False
    machine_by_block: dict[int, str] = {}
    candidate_count = 0
    candidate_warnings: list[str] = []
    paragraph_summary: ParagraphMergeSummary | None = None

    def run_optional_paragraph_merge() -> ParagraphMergeSummary | None:
        if not config.paragraph_merge.enabled:
            return None
        settings = merge_settings or merge_api_settings(config)
        merge_client = paragraph_merge_client
        owned_merge_client = False
        if merge_client is None:
            if client is not None and settings.source == "translation":
                merge_client = client
            else:
                current_key = merge_key or resolve_paragraph_merge_api_key(
                    config, main_explicit_key=resolved_key
                )
                merge_client = ApiClient(
                    current_key,
                    base_url=settings.base_url,
                    model=settings.model,
                    temperature=settings.temperature,
                    max_output_tokens=settings.max_output_tokens,
                    timeout_seconds=settings.timeout_seconds,
                    retries=settings.retries,
                    protocol=settings.protocol,
                    provider=settings.provider,
                    reasoning_mode=settings.reasoning_mode,
                    reasoning_budget_tokens=settings.reasoning_budget_tokens,
                    max_retry_wait_seconds=settings.max_retry_wait_seconds,
                    stop_event=stop_event,
                    on_log=lambda message: reporter.log(message, "WARN"),
                )
                owned_merge_client = True
        try:
            return merge_paragraphs(
                document,
                config,
                merge_client,
                layout_path=paragraph_layout_path,
                cache_path=paragraph_cache_path,
                stop_event=stop_event,
                on_log=reporter.log,
                on_progress=lambda current, total, message: reporter.progress(
                    "merge", current, total, message
                ),
            )
        finally:
            if owned_merge_client and hasattr(merge_client, "close"):
                merge_client.close()

    if parse_only:
        reporter.log("仅解析模式：跳过翻译")
    elif export_only:
        if not prior_units:
            raise StageError(
                "--export-only 需要已有的 work/translation_units.jsonl；"
                "请先完成一次翻译。"
            )
        validated_units = validate_translation_units(
            prior_units,
            document_sources(document),
            require_translated=True,
        )
        for block, unit in zip(document.text_blocks(), validated_units):
            machine_by_block[block.block_id] = unit["machine_translation"]
            block.translated = unit["machine_translation"]
        include_translation = True
        # Validate/replay a saved grouping before writing anything; a stale
        # layout for changed translations/settings must fail cleanly.
        if config.paragraph_merge.enabled:
            paragraph_summary = load_saved_layout(
                document, config, layout_path=paragraph_layout_path
            )
            atomic_write_json(work_dir / "document.json", document.to_dict())
            reporter.log(
                f"段落合并：复用已保存布局（{paragraph_summary.source_blocks} 个文本块 → "
                f"{paragraph_summary.paragraphs} 个段落），不调用 API"
            )
        reporter.log(
            f"仅导出模式：复用 {len(validated_units)} 段已保存译文，"
            "不调用翻译 API"
        )
    elif not document.has_text():
        reporter.log("文档没有可翻译的正文，跳过翻译")
    else:
        translation_stage = StageTimer(reporter, "翻译").start()
        _check_cancelled(stop_event)
        if client_obj is None:
            client_obj = ApiClient.from_config(
                config,
                resolved_key,
                stop_event=stop_event,
                on_log=lambda message: reporter.log(message, "WARN"),
            )
            owned_client = True
        from .cache import TranslationCache

        cache = TranslationCache(cache_path)
        try:
            chunks_preview = build_chunks(
                document.text_blocks(),
                max_source_chars=config.translation.max_source_chars,
                max_blocks=config.translation.max_blocks,
            )
            reporter.progress(
                "translate",
                0,
                len(chunks_preview),
                f"{api_label} 翻译：共 {len(chunks_preview)} 段"
                f"（并发 {config.translation.concurrency}）",
            )
            service = TranslationService(
                client_obj,
                config,
                cache,
                glossary_entries,
                stop_event=stop_event,
                on_progress=lambda current, total, message: reporter.progress(
                    "translate", current, total, message
                ),
                on_log=reporter.log,
                prompt_bundle=prompt_bundle,
                style_notes=style_notes,
            )
            translation_summary = service.translate(document)
            if config.translation.extract_glossary:
                before_candidates: list[dict[str, Any]] = []
                try:
                    before_candidates = load_glossary_candidates(candidates_path)
                    new_candidates, candidate_warnings = extract_glossary_candidates(
                        client_obj,
                        document.text_blocks(),
                        model=translation_summary.model,
                        provider=translation_summary.provider,
                        protocol=translation_summary.protocol,
                    )
                    merged_candidates = merge_candidates(
                        before_candidates, new_candidates
                    )
                    candidate_count = len(merged_candidates) - len(before_candidates)
                    write_glossary_candidates(candidates_path, merged_candidates)
                    translation_summary.usage = dict(
                        getattr(client_obj, "usage", {}) or {}
                    )
                    translation_summary.api_calls = int(
                        getattr(client_obj, "calls", 0)
                    )
                    reporter.log(
                        f"术语候选提取：新增 {candidate_count} 条待审候选"
                        f"（共 {len(merged_candidates)} 条），未修改正式术语表："
                        f"{reporter.display_path(candidates_path)}"
                    )
                except Exception as exc:  # noqa: BLE001 - optional post-pass
                    candidate_warnings.append(f"术语候选提取失败（翻译结果已保留）：{exc}")
                    reporter.warn(candidate_warnings[-1])
                for warning in candidate_warnings:
                    reporter.warn(f"术语候选提示：{warning}")
        finally:
            cache.close()
            if owned_client and hasattr(client_obj, "close"):
                client_obj.close()
        machine_by_block = {
            block.block_id: block.translated or ""
            for block in document.text_blocks()
        }
        include_translation = True
        # Persist the machine-only snapshot as soon as translation finishes.
        # The optional grouping pass below can be long or cancelled; its layout
        # must not gate the already completed translation/export data.
        units_to_write = build_translation_units(
            document,
            translation_summary,
            machine_translations=machine_by_block,
        )
        write_translation_units(translation_units_path, units_to_write)
        reporter.detail(f"机器译文快照写入 {translation_units_path}")
        write_translation_reports(reports_dir, translation_summary)
        reporter.log(
            f"翻译完成：{translation_summary.translated_blocks} 个段落，"
            f"{translation_summary.chunks} 个分块，"
            f"并发 {translation_summary.concurrency}，"
            f"API 调用 {translation_summary.api_calls} 次，"
            f"应用译文缓存命中 {translation_summary.cache_hits} 个分块"
        )
        provider_prompt_hits = int(
            translation_summary.usage.get("prompt_cache_hit_tokens", 0) or 0
        )
        if provider_prompt_hits > 0:
            reporter.log(
                f"API 用量：供应商提示词前缀缓存命中 {provider_prompt_hits} tokens"
                "（供应商自动缓存，未跳过本应用请求）"
            )
        translation_stage.finish()
        if config.paragraph_merge.enabled:
            merge_stage = StageTimer(reporter, "段落合并").start()
            paragraph_summary = run_optional_paragraph_merge()
            if paragraph_summary is not None:
                atomic_write_json(work_dir / "document.json", document.to_dict())
            merge_stage.finish()

    # --------------------------------------------------------------- export
    export_stage = StageTimer(reporter, "导出 Markdown 与插图").start()
    _check_cancelled(stop_event)
    reporter.progress("export", 0, 1, "导出 Markdown 和插图")
    stem = safe_stem(input_dir.name)
    export = export_book(
        document,
        output_dir,
        stem,
        include_translation=include_translation,
    )
    reporter.progress("export", 1, 1, "Markdown 导出完成")
    reporter.log(f"日文 Markdown：{reporter.display_path(export.jp_markdown)}")
    if export.zh_markdown:
        reporter.log(f"中文 Markdown：{reporter.display_path(export.zh_markdown)}")
    if export.assets_dir:
        reporter.log(
            f"插图目录：{reporter.display_path(export.assets_dir)}"
            f"（{export.asset_count} 张）"
        )
    else:
        reporter.log("本次没有需要导出的封面/插图")
    if export.stale_translation is not None:
        reporter.log(
            "本次未生成中文 Markdown；旧中文稿已改名保留："
            f"{reporter.display_path(export.stale_translation)}"
        )
    export_stage.finish()

    length_review_count = sum(
        page.get("ocr_retry_status") == "length_review" for page in manifest["pages"]
    )
    short_page_count = sum(
        page.get("ocr_retry_status") == "short_page" for page in manifest["pages"]
    )
    line_flagged_pages = sum(
        bool(page.get("suspicious_lines")) for page in manifest["pages"]
    )
    warnings: list[str] = []
    warnings.extend(candidate_warnings)
    translation_consistency_warnings = [
        f"译文一致性待复核：{message}"
        for message in (
            translation_summary.consistency_unresolved
            if translation_summary is not None
            else []
        )
    ]
    warnings.extend(translation_consistency_warnings)
    glossary_warning_messages: list[str] = []
    if glossary_generation_metadata:
        glossary_warning_messages = [
            str(item)
            for item in glossary_generation_metadata.get("warnings", []) or []
        ]
        warnings.extend(glossary_warning_messages)
    if paragraph_summary is not None:
        warnings.extend(paragraph_summary.warnings)
        write_run_summary(
            reports_dir / "paragraph_merge.json", paragraph_summary.to_dict()
        )
    blocking_warning = ""
    if blocking_pages:
        blocking_warning = (
            f"有 {len(blocking_pages)} 页 OCR 需要人工复核，"
            f"详见 {reporter.display_path(retry_csv_path)}"
        )
        warnings.append(blocking_warning)
    if length_review_count:
        warnings.append(f"有 {length_review_count} 页 OCR 字数异常，建议抽查")
    if short_page_count:
        reporter.log(
            f"OCR 短页提示：{short_page_count} 页字数偏少但置信度正常，"
            f"通常为章节/卷尾边界，详见 {reporter.display_path(quality_report_path)}"
        )
    if failed_pages:
        warnings.append(
            f"有 {len(failed_pages)} 页处理失败，未包含在导出中："
            + "、".join(str(index) for index in failed_pages)
            + f"；详见 {reporter.display_path(failed_report_path)}"
        )
    if parse_only:
        warnings.append(
            "仅解析模式：未生成中文 Markdown"
            + (
                f"；旧中文稿已改名为 {export.stale_translation.name}"
                if export.stale_translation is not None
                else ""
            )
        )
    elif not document.has_text():
        warnings.append(
            "未发现可翻译的正文：未生成中文 Markdown"
            + (
                f"；旧中文稿已改名为 {export.stale_translation.name}"
                if export.stale_translation is not None
                else ""
            )
        )
    if not export.assets_dir:
        warnings.append("输入中没有识别为封面或插图的页面")
    if glossary_entries:
        reporter.log(f"本次使用术语表条目 {len(glossary_entries)} 条")
    # Candidate/glossary/merge warnings were already emitted when they
    # happened (glossary failures are aggregated into one stage log).  Keep
    # them in run_summary/PipelineResult.warnings, but do not dump them again
    # after a later stage (e.g. wiki 404s appearing after paragraph merge).
    already_logged = set(glossary_warning_messages) | set(candidate_warnings)
    already_logged.update(translation_consistency_warnings)
    if blocking_warning:
        already_logged.add(blocking_warning)
    if paragraph_summary is not None:
        already_logged.update(paragraph_summary.warnings)
    for warning in warnings:
        if warning in already_logged:
            continue
        reporter.warn(warning)

    elapsed = round(time.monotonic() - started, 2)
    run_ended_at = datetime.now()
    reporter.log(
        "全流程结束："
        f"开始 {run_started_at.strftime('%H:%M:%S')}，"
        f"结束 {run_ended_at.strftime('%H:%M:%S')}，"
        f"用时 {format_elapsed_duration(elapsed)}（{elapsed:.1f} 秒）"
    )
    reporter.log(
        f"报告：{reporter.display_path(reports_dir / 'run_summary.json')}；"
        f"详细日志：{reporter.display_path(reporter.detail_log_path)}"
    )
    summary_payload = {
        "generated_at": utc_now(),
        "input_dir": str(input_dir),
        "output_dir": str(output_dir),
        "book_stem": stem,
        "elapsed_seconds": elapsed,
        "parse_only": parse_only,
        "pages": {
            "total": len(manifest["pages"]),
            "body": sum(page.get("kind") == "body" for page in manifest["pages"]),
            "images": sum(page.get("kind") in IMAGE_KINDS for page in manifest["pages"]),
            "skipped": sum(
                page.get("kind") in {"toc", "copyright", "blank"}
                for page in manifest["pages"]
            ),
            "failed": len(failed_pages),
        },
        "ocr": {
            "continue_on_page_error": continue_on_page_error,
            "concurrency": int(config.ocr.concurrency),
            "workers_used": ocr_workers_used,
            "devices": ocr_devices,
            "blocking_review_pages": blocking_pages,
            "length_review_pages": length_review_count,
            "short_page_pages": short_page_count,
            "line_flagged_pages": line_flagged_pages,
            "failed_pages": failed_pages,
            "failed_pages_report": str(failed_report_path),
            "quality_report": str(quality_report_path),
            "retry_report": str(retry_csv_path),
        },
        "translation": {
            "performed": translation_summary is not None,
            "model": translation_summary.model if translation_summary else "",
            "provider": translation_summary.provider if translation_summary else "",
            "protocol": translation_summary.protocol if translation_summary else "",
            "prompt_version": translation_summary.prompt_version if translation_summary else "",
            "prompt_hash": translation_summary.prompt_hash if translation_summary else "",
            "prompt_source": translation_summary.prompt_source if translation_summary else "",
            "style_notes_hash": translation_summary.style_notes_hash if translation_summary else "",
            "reasoning_mode": translation_summary.reasoning_mode if translation_summary else "",
            "reasoning_budget_tokens": translation_summary.reasoning_budget_tokens if translation_summary else 0,
            "reasoning_effective": translation_summary.reasoning_effective if translation_summary else "",
            "reasoning": translation_summary.reasoning if translation_summary else {},
            "context_paragraphs": (
                translation_summary.context_paragraphs if translation_summary else 0
            ),
            "blocks": translation_summary.translated_blocks if translation_summary else 0,
            "chunks": translation_summary.chunks if translation_summary else 0,
            "concurrency": translation_summary.concurrency if translation_summary else 0,
            "api_calls": translation_summary.api_calls if translation_summary else 0,
            "cache_hits": translation_summary.cache_hits if translation_summary else 0,
            "consistency_repaired": (
                translation_summary.consistency_repaired if translation_summary else 0
            ),
            "consistency_unresolved": (
                len(translation_summary.consistency_unresolved)
                if translation_summary
                else 0
            ),
            "usage": translation_summary.usage if translation_summary else {},
        },
        "translation_units": {
            "path": str(translation_units_path),
            "export_only": export_only,
            "translate_only": translate_only,
            "reuse_ocr": reuse_ocr,
            "written": translation_units_path.exists(),
        },
        "glossary": {
            "entries_used": len(glossary_entries),
            "manual_entries": len(manual_glossary_entries),
            "generated_entries": len(generated_glossary_entries),
            "generated_entries_used": generated_entries_used,
            "generation_enabled": bool(config.glossary_generation.enabled),
            "generation_performed": glossary_generation_performed,
            "generated_glossary_path": (
                str(generated_glossary_path) if glossary_generation_performed else ""
            ),
            "generation_report_json": (
                str(glossary_generation_meta_path)
                if glossary_generation_performed
                else ""
            ),
            "generation_report_markdown": (
                str(glossary_generation_review_path)
                if glossary_generation_performed
                else ""
            ),
            "generation_prompt_version": glossary_generation_metadata.get(
                "prompt_version", ""
            ),
            "generation_model": glossary_generation_metadata.get("model", ""),
            "generation_wikipedia_entries": glossary_generation_metadata.get(
                "wikipedia_entries", 0
            ),
            "generation_inferred_entries": glossary_generation_metadata.get(
                "inferred_entries", 0
            ),
            "generation_evidence_counts": glossary_generation_metadata.get(
                "evidence_counts", {}
            ),
            "generation_search_requests": glossary_generation_metadata.get(
                "search_requests", 0
            ),
            "generation_fetch_requests": glossary_generation_metadata.get(
                "fetch_requests", 0
            ),
            "generation_search_content_pages": glossary_generation_metadata.get(
                "search_content_pages", 0
            ),
            "generation_ignored_non_wikipedia_results": glossary_generation_metadata.get(
                "ignored_non_wikipedia_results", 0
            ),
            "generation_review_status": (
                glossary_generation_metadata.get("review", {}) or {}
            ).get("status", ""),
            "generation_review_revisions": len(
                (glossary_generation_metadata.get("review", {}) or {}).get(
                    "revisions", []
                )
            ),
            "extract_enabled": bool(config.translation.extract_glossary),
            "candidates_path": str(candidates_path),
            "new_candidates": candidate_count,
        },
        "paragraph_merge": (
            paragraph_summary.to_dict()
            if paragraph_summary is not None
            else {"enabled": bool(config.paragraph_merge.enabled)}
        ),
        "outputs": {
            "jp_markdown": str(export.jp_markdown),
            "zh_markdown": str(export.zh_markdown) if export.zh_markdown else None,
            "stale_zh_markdown": (
                str(export.stale_translation) if export.stale_translation else None
            ),
            "assets_dir": str(export.assets_dir) if export.assets_dir else None,
            "assets_count": export.asset_count,
        },
        "warnings": warnings,
        "logs": {
            "run_log": str(reporter.log_path),
            "run_detail_log": str(reporter.detail_log_path),
        },
    }
    write_run_summary(reports_dir / "run_summary.json", summary_payload)
    reporter.progress("done", 1, 1, "处理完成")

    return PipelineResult(
        input_dir=input_dir,
        output_dir=output_dir,
        jp_markdown=export.jp_markdown,
        zh_markdown=export.zh_markdown,
        assets_dir=export.assets_dir,
        reports_dir=reports_dir,
        page_count=len(manifest["pages"]),
        text_blocks=len(document.text_blocks()),
        translated_blocks=translation_summary.translated_blocks if translation_summary else 0,
        image_count=export.asset_count,
        chunks=translation_summary.chunks if translation_summary else 0,
        parse_only=parse_only,
        warnings=warnings,
        quality_blocked_pages=blocking_pages,
        failed_pages=failed_pages,
        usage=translation_summary.usage if translation_summary else {},
        api_calls=translation_summary.api_calls if translation_summary else 0,
        model=translation_summary.model if translation_summary else "",
        provider=translation_summary.provider if translation_summary else "",
        protocol=translation_summary.protocol if translation_summary else "",
        paragraph_merge=(
            paragraph_summary.to_dict() if paragraph_summary is not None else {}
        ),
        glossary_entries_used=len(glossary_entries),
        glossary_generation=glossary_generation_metadata,
        elapsed_seconds=elapsed,
    )
