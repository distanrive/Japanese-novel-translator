"""Application configuration shared by the GUI and CLI.

Settings live in JSON (``config.json`` by default). API keys are stored per
provider as Windows DPAPI ciphertext; a provider's environment variable (for
example ``DEEPSEEK_API_KEY``) always works as an alternative. Defaults in this
module are the single source of truth.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TypeVar

from .api_providers import (
    DEEPSEEK_BASE_URL,
    DEFAULT_MAX_TOTAL_CONCURRENCY,
    DEEPSEEK_MODELS,
    DEFAULT_MODEL,
    DEFAULT_PROVIDER,
    DEFAULT_PROTOCOL,
    ENABLED_PROTOCOL_IDS,
    ENABLED_PROVIDER_IDS,
    model_max_total_concurrency,
    provider_env_vars,
)
from .reasoning import (
    DEFAULT_REASONING_MODE,
    normalize_deepseek_reasoning_mode,
)
from .secrets import protect_secret, unprotect_secret
from .utils import atomic_write_json

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
CONFIG_ENV_VAR = "NOVEL_TRANSLATOR_CONFIG"
API_KEY_OVERRIDE_ENV = "NOVEL_TRANSLATOR_API_KEY"
MERGE_API_KEY_ENV = "NOVEL_TRANSLATOR_MERGE_API_KEY"
DATA_DIR_ENV = "NOVEL_TRANSLATOR_DATA_DIR"
MODEL_CACHE_ENV = "NOVEL_TRANSLATOR_MODEL_CACHE"
CONFIG_SCHEMA_VERSION = 6
# OCR keys retired in 2.0.0 (schema 4 -> 5).  The legacy NDLOCR-Lite 24px
# recognizer and the PaddleOCR backend were removed from the product; schema 5
# keeps only the ndlocr48 backend and quality/reporting thresholds.
RETIRED_OCR_FIELDS = (
    "ndlocr_python",
    "device",
    "lang",
    "use_orientation",
    "auto_retry",
    "retry_timeout_seconds",
    "model_cache_dir",
)

# User-facing defaults.  The migration in ``_migrate_config_data`` upgrades
# schema 1 configs that still carry the old defaults to these values.
DEFAULT_MAX_OUTPUT_TOKENS = 65536
DEFAULT_MAX_SOURCE_CHARS = 9000
DEFAULT_MAX_BLOCKS = 200
DEFAULT_CONTEXT_PARAGRAPHS = 100
DEFAULT_TRANSLATION_CONCURRENCY = 64
DEFAULT_PARAGRAPH_MERGE_CONCURRENCY = 64
MAX_CONCURRENCY = 256
# The OCR worker always shares one model instance and one CUDA cache.  Lanes
# only control how many pages may be in flight; two is enough to overlap CPU
# detection with GPU recognition without creating another model process.
DEFAULT_OCR_LANES = 1
MAX_OCR_LANES = 2

try:  # Optional convenience: a local .env may provide DEEPSEEK_API_KEY.
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env", override=False)
except Exception:  # pragma: no cover - dotenv is an optional fallback here
    pass


class ConfigError(RuntimeError):
    """A readable, non-destructive configuration failure.

    ``backup_path`` points at the original file saved before a failed load or
    migration.  The application never silently replaces a broken config.
    """

    def __init__(
        self,
        message: str,
        *,
        path: str | os.PathLike[str] | None = None,
        reason: str = "",
        backup_path: str | os.PathLike[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.path = str(path or "")
        self.reason = reason or message
        self.backup_path = str(backup_path or "")


@dataclass
class ApiConfig:
    provider: str = DEFAULT_PROVIDER
    protocol: str = "openai_chat"
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    temperature: float = 0.35
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    # Application-wide cap on simultaneous API requests across every book,
    # translation/merge/glossary stage and HTTP retry.  The allowed upper
    # bound depends on the selected model and the value must cover each
    # configured per-stage concurrency.
    max_concurrency: int = DEFAULT_MAX_TOTAL_CONCURRENCY
    timeout_seconds: int = 180
    retries: int = 3
    max_retry_wait_seconds: int = 60
    reasoning_mode: str = DEFAULT_REASONING_MODE
    reasoning_budget_tokens: int = 0
    api_key_encrypted: str = ""
    api_keys_encrypted: dict[str, str] = field(default_factory=dict)


@dataclass
class OcrConfig:
    # 2.0.0 keeps only one product backend: NDLOCR-Lite detection/layout with
    # the 48px manga-image-translator line recognizer.  The field stays as a
    # canonical "ndlocr48" marker for manifests and older clients; legacy
    # values are normalized to it and never select another engine.
    backend: str = "ndlocr48"
    ndlocr48_python: str = ""
    ndlocr48_device: str = "auto"
    lanes: int = DEFAULT_OCR_LANES
    confidence_threshold: float = 0.82
    text_ratio_threshold: float = 0.65
    min_reference_chars: int = 260
    strip_ruby: bool = True
    ruby_width_ratio: float = 0.72
    strict_gate: bool = False


FILENAME_HINT_KINDS: tuple[str, ...] = (
    "cover",
    "illustration",
    "toc",
    "copyright",
    "blank",
)

# Default filename filter word library.  Matching is case-insensitive against
# the file stem (extension excluded).  A keyword containing ``*`` or ``?`` is
# matched as a glob over the whole stem (``*`` = any character sequence,
# ``?`` = one character; wrap in ``*...*`` for substring matching); other ASCII
# keywords match whole words while non-ASCII keywords match as substrings.
# The defaults preserve the previously hard-coded behaviour, including the
# intentionally substring-based ``*cover*``/``*fmatter*`` rules.
DEFAULT_FILENAME_HINTS: dict[str, tuple[str, ...]] = {
    "cover": ("*cover*", "hyoushi", "front", "表紙", "表纸"),
    "illustration": (
        "illust",
        "illustration",
        "insert",
        "color",
        "colour",
        "kuchie",
        "*fmatter*",
        "口絵",
        "挿絵",
        "插画",
        "插图",
    ),
    "toc": ("toc", "contents", "mokuji", "目次"),
    "copyright": ("copyright", "colophon", "okuduke", "奥付"),
    "blank": ("blank", "白紙", "白纸"),
}

MAX_FILENAME_HINT_KEYWORDS = 200
MAX_FILENAME_HINT_LENGTH = 120


def default_filename_hints() -> dict[str, list[str]]:
    """Return a fresh copy of the built-in filename filter word library."""

    return {kind: list(DEFAULT_FILENAME_HINTS[kind]) for kind in FILENAME_HINT_KINDS}


def normalize_filename_hint_tokens(tokens: object, field_name: str) -> list[str]:
    """Trim, drop empties and de-duplicate (case-insensitively) hint keywords."""

    if not isinstance(tokens, (list, tuple)):
        raise ValueError(f"{field_name} 必须是字符串数组")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in tokens:
        if not isinstance(item, str):
            raise ValueError(f"{field_name} 的词条必须是字符串")
        token = item.strip()
        if not token:
            continue
        if len(token) > MAX_FILENAME_HINT_LENGTH:
            raise ValueError(
                f"{field_name} 的词条超过 {MAX_FILENAME_HINT_LENGTH} 字符："
                f"{token[:30]}…"
            )
        key = token.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(token)
    if len(cleaned) > MAX_FILENAME_HINT_KEYWORDS:
        raise ValueError(
            f"{field_name} 最多允许 {MAX_FILENAME_HINT_KEYWORDS} 个词条"
        )
    return cleaned


@dataclass
class FilenameHintsConfig:
    """Editable filename filter word library, one keyword list per page kind.

    The kind order (cover → illustration → toc → copyright → blank) is the
    match priority.  Every field is a list of filename keywords; see
    ``DEFAULT_FILENAME_HINTS`` for the default matching semantics.
    """

    cover: list[str] = field(
        default_factory=lambda: list(DEFAULT_FILENAME_HINTS["cover"])
    )
    illustration: list[str] = field(
        default_factory=lambda: list(DEFAULT_FILENAME_HINTS["illustration"])
    )
    toc: list[str] = field(default_factory=lambda: list(DEFAULT_FILENAME_HINTS["toc"]))
    copyright: list[str] = field(
        default_factory=lambda: list(DEFAULT_FILENAME_HINTS["copyright"])
    )
    blank: list[str] = field(
        default_factory=lambda: list(DEFAULT_FILENAME_HINTS["blank"])
    )

    def as_dict(self) -> dict[str, list[str]]:
        return {kind: list(getattr(self, kind)) for kind in FILENAME_HINT_KINDS}


@dataclass
class TranslationConfig:
    max_source_chars: int = DEFAULT_MAX_SOURCE_CHARS
    max_blocks: int = DEFAULT_MAX_BLOCKS
    # Number of independent translation chunks allowed to be in flight.  The
    # default matches the DeepScribe-style bounded pool; the effective value
    # is capped by the actual number of chunks.  1 keeps strict serial order.
    concurrency: int = DEFAULT_TRANSLATION_CONCURRENCY
    glossary_path: str = ""
    # Number of whole source blocks taken from each side of the current
    # translation chunk.  Context is original text only, never a translation,
    # and is never cut inside a paragraph.
    context_paragraphs: int = DEFAULT_CONTEXT_PARAGRAPHS
    series_glossary_path: str = ""
    prompt_path: str = ""
    style_notes_path: str = ""
    extract_glossary: bool = False


@dataclass
class GlossaryGenerationConfig:
    """Parse-then-generate glossary stage before translation.

    The stage only feeds the parsed Japanese text and programmatically
    fetched ja.wikipedia.org / zh.wikipedia.org excerpts to the model; it is
    skipped by ``--parse-only`` and ``--export-only``.
    """

    enabled: bool = True


@dataclass
class ParagraphMergeConfig:
    """Optional reflow-only pass: merge adjacent translated blocks into paragraphs.

    ``api_source`` is ``translation`` (same API and model as the main
    translation) or ``secondary`` (the explicitly configured second model).
    The merge reasoning level is independent from the main translation and
    defaults to ``high`` (changed from ``off`` after a real high-thinking run
    showed that 8192 output tokens were too small).  There is no automatic
    downgrade at runtime; the user can explicitly choose
    ``off`` / ``low`` / ``high`` / ``max``.
    """

    enabled: bool = False
    api_source: str = "translation"
    provider: str = "deepseek"
    protocol: str = "openai_chat"
    base_url: str = "https://api.deepseek.com"
    model: str = ""
    reasoning_mode: str = "high"
    reasoning_budget_tokens: int = 0
    batch_blocks: int = 60
    # Independent merge batches are safe to prepare concurrently.  The
    # effective value is capped by the actual number of batches; stitching
    # still happens in original batch order.  1 is the historical serial path.
    concurrency: int = DEFAULT_PARAGRAPH_MERGE_CONCURRENCY


@dataclass
class RuntimeConfig:
    last_input_dir: str = ""
    last_output_dir: str = ""
    log_keep: int = 20


@dataclass
class AppConfig:
    schema_version: int = CONFIG_SCHEMA_VERSION
    api: ApiConfig = field(default_factory=ApiConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    filename_hints: FilenameHintsConfig = field(default_factory=FilenameHintsConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)
    glossary_generation: GlossaryGenerationConfig = field(
        default_factory=GlossaryGenerationConfig
    )
    paragraph_merge: ParagraphMergeConfig = field(default_factory=ParagraphMergeConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)

    def normalize(self) -> "AppConfig":
        """Clamp and repair values loaded from manually edited JSON."""

        api = self.api
        self.schema_version = CONFIG_SCHEMA_VERSION
        # 1.6.0: DeepSeek only, using the OpenAI-compatible Chat Completions
        # standard endpoint documented by DeepSeek.  Older provider/protocol
        # fields remain in the file for migration compatibility but are
        # always canonicalized here and never exposed in the UI.
        raw_provider = str(api.provider or "").strip().lower() or DEFAULT_PROVIDER
        raw_protocol = str(api.protocol or "").strip().lower() or DEFAULT_PROTOCOL
        standard_endpoint = (
            raw_provider in ENABLED_PROVIDER_IDS
            and raw_protocol in ENABLED_PROTOCOL_IDS
        )
        api.provider = DEFAULT_PROVIDER
        api.protocol = DEFAULT_PROTOCOL
        raw_base_url = str(api.base_url or "").strip().rstrip("/")
        # The documented official endpoint is the fallback; a manually set
        # DeepSeek-compatible gateway remains possible (the provider/protocol
        # are still fixed to DeepSeek's OpenAI-compatible Chat interface).
        # A legacy non-DeepSeek provider/protocol is reset to the official
        # standard endpoint instead of keeping another vendor's URL.
        api.base_url = (
            raw_base_url if (standard_endpoint and raw_base_url) else DEEPSEEK_BASE_URL
        )
        model_name = str(api.model).strip()
        api.model = model_name if model_name in DEEPSEEK_MODELS else DEFAULT_MODEL
        api.temperature = min(2.0, max(0.0, float(api.temperature)))
        api.max_output_tokens = min(65536, max(256, int(api.max_output_tokens)))
        api.timeout_seconds = min(3600, max(15, int(api.timeout_seconds)))
        api.retries = min(10, max(0, int(api.retries)))
        api.max_retry_wait_seconds = min(3600, max(0, int(api.max_retry_wait_seconds)))
        api.reasoning_mode = normalize_deepseek_reasoning_mode(api.reasoning_mode)
        # DeepSeek documents named reasoning_effort levels, not token budgets.
        api.reasoning_budget_tokens = 0

        raw_keys = api.api_keys_encrypted if isinstance(api.api_keys_encrypted, dict) else {}
        had_key_mapping = any(str(value or "").strip() for value in raw_keys.values())
        clean_keys: dict[str, str] = {}
        for name, ciphertext in raw_keys.items():
            key_name = str(name or "").strip().lower()
            key_value = str(ciphertext or "").strip()
            if key_name and key_value:
                clean_keys[key_name] = key_value
        legacy_cipher = str(api.api_key_encrypted or "").strip()
        if legacy_cipher and not had_key_mapping and "deepseek" not in clean_keys:
            # Old configs only had one DeepSeek-compatible key and no map at all.
            # Once a map exists, clearing one provider must never resurrect it
            # from the legacy mirror of another provider.
            clean_keys["deepseek"] = legacy_cipher
        api.api_keys_encrypted = clean_keys
        # Keep the legacy single-key field as a mirror of the only active
        # provider.  Other ciphertexts, if any, are preserved but unused.
        api.api_key_encrypted = clean_keys.get(DEFAULT_PROVIDER, "")

        ocr = self.ocr
        ocr.backend = "ndlocr48"
        ocr.ndlocr48_python = str(ocr.ndlocr48_python or "").strip()
        ocr.ndlocr48_device = str(ocr.ndlocr48_device or "").strip().lower()
        if ocr.ndlocr48_device not in {"auto", "cpu", "cuda"}:
            ocr.ndlocr48_device = "auto"
        ocr.lanes = min(MAX_OCR_LANES, max(1, int(ocr.lanes)))
        ocr.confidence_threshold = min(1.0, max(0.0, float(ocr.confidence_threshold)))
        ocr.text_ratio_threshold = min(1.0, max(0.05, float(ocr.text_ratio_threshold)))
        ocr.min_reference_chars = min(5000, max(20, int(ocr.min_reference_chars)))
        ocr.strip_ruby = bool(ocr.strip_ruby)
        ocr.ruby_width_ratio = min(1.0, max(0.3, float(ocr.ruby_width_ratio)))
        ocr.strict_gate = bool(ocr.strict_gate)

        hints = self.filename_hints
        for kind in FILENAME_HINT_KINDS:
            setattr(
                hints,
                kind,
                normalize_filename_hint_tokens(
                    getattr(hints, kind), f"filename_hints.{kind}"
                ),
            )

        translation = self.translation
        translation.max_source_chars = min(20000, max(300, int(translation.max_source_chars)))
        translation.max_blocks = min(500, max(1, int(translation.max_blocks)))
        translation.concurrency = min(
            MAX_CONCURRENCY, max(1, int(translation.concurrency))
        )
        translation.glossary_path = str(translation.glossary_path or "").strip()
        translation.context_paragraphs = min(
            500, max(0, int(translation.context_paragraphs))
        )
        translation.series_glossary_path = str(
            translation.series_glossary_path or ""
        ).strip()
        translation.prompt_path = str(translation.prompt_path or "").strip()
        translation.style_notes_path = str(translation.style_notes_path or "").strip()
        translation.extract_glossary = bool(translation.extract_glossary)

        self.glossary_generation.enabled = bool(self.glossary_generation.enabled)

        paragraph_merge = self.paragraph_merge
        paragraph_merge.enabled = bool(paragraph_merge.enabled)
        raw_source = str(paragraph_merge.api_source or "").strip().lower()
        paragraph_merge.api_source = (
            raw_source if raw_source in {"translation", "secondary"} else "translation"
        )
        paragraph_merge.provider = DEFAULT_PROVIDER
        paragraph_merge.protocol = DEFAULT_PROTOCOL
        paragraph_merge.base_url = DEEPSEEK_BASE_URL
        merge_model = str(paragraph_merge.model or "").strip()
        paragraph_merge.model = merge_model if merge_model in DEEPSEEK_MODELS else ""
        # Merge reasoning is independent from the main translation.  The
        # retired value "inherit" (the 1.6.0 default) is reset to the current
        # default instead of being migrated.  An explicitly saved "off" stays
        # off; only fresh/absent values get the new default.
        paragraph_merge.reasoning_mode = normalize_deepseek_reasoning_mode(
            paragraph_merge.reasoning_mode,
            default="high",
        )
        paragraph_merge.reasoning_budget_tokens = 0
        paragraph_merge.batch_blocks = min(
            200, max(1, int(paragraph_merge.batch_blocks))
        )
        paragraph_merge.concurrency = min(
            MAX_CONCURRENCY, max(1, int(paragraph_merge.concurrency))
        )
        total_concurrency = int(api.max_concurrency)
        model_limit = model_max_total_concurrency(api.model)
        if total_concurrency > model_limit:
            raise ConfigError(
                f"总最大并发数（api.max_concurrency={total_concurrency}）"
                f"超过当前模型 {api.model} 的上限 {model_limit}"
            )
        required_total = max(
            int(translation.concurrency), int(paragraph_merge.concurrency)
        )
        if total_concurrency <= required_total:
            raise ConfigError(
                f"总最大并发数（api.max_concurrency={total_concurrency}）"
                f"必须大于单个任务的并发设置（翻译 {translation.concurrency} / "
                f"合并 {paragraph_merge.concurrency}）；"
                "请提高总最大并发数，或降低单书翻译/合并并发数"
            )
        api.max_concurrency = total_concurrency

        self.runtime.last_input_dir = str(self.runtime.last_input_dir or "")
        self.runtime.last_output_dir = str(self.runtime.last_output_dir or "")
        self.runtime.log_keep = min(100, max(0, int(self.runtime.log_keep)))
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


T = TypeVar("T")


def _type_error(path: str, expected: str, value: Any) -> ConfigError:
    actual = type(value).__name__
    reason = f"字段 {path} 应为 {expected}，实际为 {actual}"
    return ConfigError(f"配置文件字段类型错误：{reason}", reason=reason)


def _build_dataclass(cls: type[T], data: Any, *, path: str = "") -> T:
    """Validate JSON types while filling newly added fields with defaults.

    Numbers may be clamped by ``AppConfig.normalize``, but a string where a
    number is required is a typo/corruption and must stay visible to the user.
    """

    defaults = cls()
    if not isinstance(data, dict):
        if not path:
            raise _type_error("config", "object", data)
        raise _type_error(path, "object", data)
    known_names = {item.name for item in fields(cls)}
    unknown = sorted(set(data) - known_names)
    if unknown:
        label = path or "config"
        reason = f"字段 {label} 包含未知项：{', '.join(unknown)}"
        raise ConfigError(f"配置文件包含未知字段：{reason}", reason=reason)
    kwargs: dict[str, Any] = {}
    for item in fields(cls):
        default = getattr(defaults, item.name)
        raw = data.get(item.name)
        present = item.name in data
        field_path = f"{path}.{item.name}" if path else item.name
        if is_dataclass(default):
            if not present:
                kwargs[item.name] = default
            else:
                kwargs[item.name] = _build_dataclass(
                    type(default), raw, path=field_path
                )
        elif not present:
            kwargs[item.name] = default
        elif raw is None:
            expected = (
                "object"
                if isinstance(default, dict)
                else "boolean"
                if isinstance(default, bool)
                else "integer"
                if isinstance(default, int)
                else "number"
                if isinstance(default, float)
                else "string"
            )
            raise _type_error(field_path, expected, raw)
        elif isinstance(default, dict):
            if not isinstance(raw, dict):
                raise _type_error(field_path, "object", raw)
            cleaned: dict[str, str] = {}
            for key, value in raw.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    raise _type_error(field_path, "string-to-string object", raw)
                cleaned[key] = value
            kwargs[item.name] = cleaned
        elif isinstance(default, list):
            if not isinstance(raw, list):
                raise _type_error(field_path, "array", raw)
            if any(not isinstance(item, str) for item in raw):
                raise _type_error(field_path, "array of strings", raw)
            kwargs[item.name] = list(raw)
        elif isinstance(default, bool):
            if not isinstance(raw, bool):
                raise _type_error(field_path, "boolean", raw)
            kwargs[item.name] = raw
        elif isinstance(default, int):
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise _type_error(field_path, "integer", raw)
            kwargs[item.name] = raw
        elif isinstance(default, float):
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise _type_error(field_path, "number", raw)
            try:
                numeric = float(raw)
            except (OverflowError, ValueError) as exc:
                raise _type_error(field_path, "finite number", raw) from exc
            if not math.isfinite(numeric):
                raise _type_error(field_path, "finite number", raw)
            kwargs[item.name] = numeric
        elif isinstance(default, str):
            if not isinstance(raw, str):
                raise _type_error(field_path, "string", raw)
            kwargs[item.name] = raw
        else:
            raise ConfigError(
                f"配置文件字段 {field_path} 使用不支持的默认类型",
                reason=f"unsupported default type for {field_path}",
            )
    return cls(**kwargs)


def resolve_config_path(path: str | os.PathLike[str] | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    env_path = os.environ.get(CONFIG_ENV_VAR)
    if env_path:
        return Path(env_path).expanduser()
    # ``data_dir()`` defaults to the project root (backwards compatible) and
    # can point at a writable location for read-only program installs.
    return data_dir() / "config.json"


def data_dir() -> Path:
    """Writable application data root (project root unless overridden)."""

    raw = (os.environ.get(DATA_DIR_ENV) or "").strip()
    return Path(raw).expanduser() if raw else PROJECT_ROOT


def resolve_model_cache_dir(configured: str | os.PathLike[str] | None = None) -> Path:
    """Resolve the model cache: env override > config > project ``.cache``."""

    raw = (
        (os.environ.get(MODEL_CACHE_ENV) or "").strip()
        or str(configured or "").strip()
    )
    if raw:
        path = Path(raw).expanduser()
        return path if path.is_absolute() else (data_dir() / path).resolve()
    return data_dir() / ".cache"


def _config_backup_path(config_path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    candidate = config_path.with_name(f"{config_path.name}.bak.{stamp}")
    serial = 1
    while candidate.exists():
        candidate = config_path.with_name(f"{config_path.name}.bak.{stamp}-{serial}")
        serial += 1
    return candidate


def backup_broken_config(path: str | os.PathLike[str] | None = None) -> Path | None:
    """Copy a config file next to itself; return the backup path if present."""

    config_path = resolve_config_path(path)
    if not config_path.exists() or not config_path.is_file():
        return None
    destination = _config_backup_path(config_path)
    shutil.copyfile(config_path, destination)
    return destination


def _with_backup(path: Path, exc: ConfigError) -> ConfigError:
    if not exc.path:
        exc.path = str(path)
    if not exc.backup_path and path.exists():
        try:
            backup = _config_backup_path(path)
            shutil.copyfile(path, backup)
            exc.backup_path = str(backup)
        except OSError as backup_exc:
            exc.reason += f"；备份失败：{backup_exc}"
    location = f"；原文件已备份到：{exc.backup_path}" if exc.backup_path else ""
    exc.args = (f"{exc}（配置文件：{path}）{location}",)
    return exc


def _migrate_config_data(data: Any, path: Path) -> tuple[dict[str, Any], bool]:
    if not isinstance(data, dict):
        raise ConfigError(
            "配置文件顶层必须是 JSON 对象",
            path=path,
            reason="top-level value is not an object",
        )
    version = data.get("schema_version", 0)
    if isinstance(version, bool) or not isinstance(version, int):
        raise ConfigError(
            f"配置文件 schema_version 无效：{version!r}（应为整数）",
            path=path,
            reason="invalid schema_version",
        )
    if version < 0 or version > CONFIG_SCHEMA_VERSION:
        hint = (
            f"当前程序最高支持 schema_version={CONFIG_SCHEMA_VERSION}"
            "，请不要用旧版程序打开新版配置"
        )
        raise ConfigError(
            f"不支持的配置文件版本 schema_version={version}；{hint}",
            path=path,
            reason=f"unsupported schema_version {version}",
        )
    migrated = dict(data)
    changed = False
    if version == 0:
        # v0 is the original unversioned layout. Dataclass defaults fill newly
        # added fields; legacy single-key migration is handled by normalize().
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    if version < 2:
        # 1.5 replaced the character-sliced translated-text context and the
        # opt-in multi-turn history with whole-paragraph source context on
        # both sides.  Old values cannot be mapped to a paragraph count, so
        # the retired keys are dropped.  Values that exactly match the old
        # defaults move to the new defaults; custom values are kept.
        translation = migrated.get("translation")
        if isinstance(translation, dict):
            updated_translation = dict(translation)
            updated_translation.pop("context_chars", None)
            updated_translation.pop("history_turns", None)
            if "context_paragraphs" not in updated_translation:
                updated_translation["context_paragraphs"] = (
                    DEFAULT_CONTEXT_PARAGRAPHS
                )
            if updated_translation.get("max_source_chars") == 3000:
                updated_translation["max_source_chars"] = DEFAULT_MAX_SOURCE_CHARS
            if updated_translation.get("max_blocks") == 40:
                updated_translation["max_blocks"] = DEFAULT_MAX_BLOCKS
            migrated["translation"] = updated_translation
        api = migrated.get("api")
        if isinstance(api, dict):
            updated_api = dict(api)
            # Old schema-1 "auto" was the backwards-compatible default that
            # explicitly disabled DeepSeek thinking.  The current default is
            # max; auto remains available when a user explicitly selects it.
            if str(updated_api.get("reasoning_mode", "")).strip().lower() == "auto":
                updated_api["reasoning_mode"] = DEFAULT_REASONING_MODE
            if updated_api.get("max_output_tokens") == 8192:
                updated_api["max_output_tokens"] = DEFAULT_MAX_OUTPUT_TOKENS
            migrated["api"] = updated_api
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    if version < 3:
        # 1.6.0 pauses every non-DeepSeek model.  Reset the API settings to
        # DeepSeek's documented standard (official base URL, OpenAI-compatible
        # Chat Completions, deepseek-flash / deepseek-v4-pro), map legacy
        # reasoning levels to the documented low/high/max + off set, and add
        # the new parse-stage glossary generation switch (default on).
        api = migrated.get("api")
        if isinstance(api, dict):
            updated_api = dict(api)
            updated_api["provider"] = DEFAULT_PROVIDER
            updated_api["protocol"] = DEFAULT_PROTOCOL
            updated_api["base_url"] = DEEPSEEK_BASE_URL
            model_name = str(updated_api.get("model", "")).strip()
            updated_api["model"] = (
                model_name if model_name in DEEPSEEK_MODELS else DEFAULT_MODEL
            )
            if "reasoning_mode" in updated_api:
                updated_api["reasoning_mode"] = normalize_deepseek_reasoning_mode(
                    updated_api.get("reasoning_mode")
                )
            updated_api["reasoning_budget_tokens"] = 0
            migrated["api"] = updated_api
        merge = migrated.get("paragraph_merge")
        if isinstance(merge, dict):
            updated_merge = dict(merge)
            updated_merge["provider"] = DEFAULT_PROVIDER
            updated_merge["protocol"] = DEFAULT_PROTOCOL
            updated_merge["base_url"] = DEEPSEEK_BASE_URL
            merge_model = str(updated_merge.get("model", "")).strip()
            updated_merge["model"] = (
                merge_model if merge_model in DEEPSEEK_MODELS else ""
            )
            if "reasoning_mode" in updated_merge:
                updated_merge["reasoning_mode"] = normalize_deepseek_reasoning_mode(
                    updated_merge.get("reasoning_mode"),
                    default="high",
                )
            updated_merge["reasoning_budget_tokens"] = 0
            migrated["paragraph_merge"] = updated_merge
        glossary_generation = migrated.get("glossary_generation")
        if not isinstance(glossary_generation, dict):
            migrated["glossary_generation"] = {"enabled": True}
        elif "enabled" not in glossary_generation:
            updated_generation = dict(glossary_generation)
            updated_generation["enabled"] = True
            migrated["glossary_generation"] = updated_generation
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    if version < 4:
        # 1.6.6 expands the default read-only source context from 50 to 100
        # whole paragraphs per side.  Upgrade only the exact old default;
        # a user-selected custom count (including 0 to disable) is preserved.
        translation = migrated.get("translation")
        if isinstance(translation, dict):
            updated_translation = dict(translation)
            if updated_translation.get("context_paragraphs") == 50:
                updated_translation["context_paragraphs"] = (
                    DEFAULT_CONTEXT_PARAGRAPHS
                )
            migrated["translation"] = updated_translation
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    if version < 5:
        # 2.0.0 removes the legacy NDLOCR-Lite 24px recognizer and PaddleOCR
        # backends.  Drop retired OCR keys and pin the only remaining backend;
        # API keys, thresholds and every other section are preserved.  The
        # original file is backed up by load_config before this is written.
        ocr = migrated.get("ocr")
        if isinstance(ocr, dict):
            updated_ocr = dict(ocr)
            for retired in RETIRED_OCR_FIELDS:
                updated_ocr.pop(retired, None)
            updated_ocr["backend"] = "ndlocr48"
            migrated["ocr"] = updated_ocr
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    if version < 6:
        # 2.4.0 replaces independent full OCR workers with one shared-model
        # process.  The old K was a worker count (1-4); the new setting is a
        # bounded page-lane count (1-2).  Preserve 1/2 and clamp larger legacy
        # values instead of failing on the retired key.  The original file is
        # backed up by load_config before the rewritten schema-6 config lands.
        ocr = migrated.get("ocr")
        if isinstance(ocr, dict):
            updated_ocr = dict(ocr)
            legacy_lanes = updated_ocr.pop("concurrency", None)
            if "lanes" not in updated_ocr and legacy_lanes is not None:
                if isinstance(legacy_lanes, bool):
                    lane_value = DEFAULT_OCR_LANES
                else:
                    try:
                        lane_value = int(legacy_lanes)
                    except (TypeError, ValueError):
                        lane_value = DEFAULT_OCR_LANES
                updated_ocr["lanes"] = min(
                    MAX_OCR_LANES, max(1, lane_value)
                )
            migrated["ocr"] = updated_ocr
        migrated["schema_version"] = CONFIG_SCHEMA_VERSION
        changed = True
    return migrated, changed


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    config_path = resolve_config_path(path)
    if not config_path.exists():
        return AppConfig().normalize()
    try:
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        migrated, changed = _migrate_config_data(data, config_path)
        config = _build_dataclass(AppConfig, migrated)
        config.normalize()
        if changed:
            # Keep an untouched copy before writing the upgraded layout. The
            # normalizer never needs the old file again.
            backup = _config_backup_path(config_path)
            shutil.copyfile(config_path, backup)
            save_config(config, config_path)
        return config
    except ConfigError as exc:
        raise _with_backup(config_path, exc) from exc
    except (
        OSError,
        UnicodeError,
        json.JSONDecodeError,
        ValueError,
        OverflowError,
        RecursionError,
    ) as exc:
        reason = f"无法读取或解析配置文件：{exc}"
        raise _with_backup(
            config_path, ConfigError(reason, path=config_path, reason=str(exc))
        ) from exc


def save_config(config: AppConfig, path: str | os.PathLike[str] | None = None) -> Path:
    config_path = resolve_config_path(path)
    config.normalize()
    atomic_write_json(config_path, config.to_dict())
    return config_path


def set_stored_api_key(config: AppConfig, api_key: str, provider: str | None = None) -> None:
    """Encrypt and store a key for ``config.api.provider`` (or an explicit one)."""

    provider = _credential_provider(config.api.provider if provider is None else provider)
    key = (api_key or "").strip()
    keys = config.api.api_keys_encrypted
    if not isinstance(keys, dict):
        keys = {}
        config.api.api_keys_encrypted = keys
    ciphertext = protect_secret(key) if key else ""
    if ciphertext:
        keys[provider] = ciphertext
    else:
        keys.pop(provider, None)
    if provider == _credential_provider(config.api.provider):
        config.api.api_key_encrypted = ciphertext


def clear_stored_api_key(config: AppConfig, provider: str | None = None) -> None:
    set_stored_api_key(config, "", provider=provider)


def _credential_provider(provider: object) -> str:
    return str(provider or "").strip().lower() or DEFAULT_PROVIDER


def credential_ciphertext(config: AppConfig, provider: str | None = None) -> str:
    provider = _credential_provider(config.api.provider if provider is None else provider)
    keys = config.api.api_keys_encrypted if isinstance(config.api.api_keys_encrypted, dict) else {}
    ciphertext = str(keys.get(provider) or "").strip()
    if not ciphertext and provider == "deepseek" and not keys:
        # Backwards compatibility for configs built directly by old callers.
        ciphertext = str(config.api.api_key_encrypted or "").strip()
    return ciphertext


def stored_api_key(config: AppConfig, provider: str | None = None) -> str:
    ciphertext = credential_ciphertext(config, provider)
    if not ciphertext:
        return ""
    try:
        return unprotect_secret(ciphertext)
    except Exception:
        return ""


def has_stored_api_key(config: AppConfig, provider: str | None = None) -> bool:
    return bool(credential_ciphertext(config, provider))


def stored_api_key_status(config: AppConfig, provider: str | None = None) -> tuple[bool, bool, str]:
    """Return (has_ciphertext, decrypt_ok, error_message)."""

    ciphertext = credential_ciphertext(config, provider)
    if not ciphertext:
        return False, True, ""
    try:
        unprotect_secret(ciphertext)
        return True, True, ""
    except Exception as exc:  # noqa: BLE001 - show the Win32 error to the user
        return True, False, str(exc)


def environment_api_key(provider: str | None = None) -> str:
    provider = _credential_provider(provider or DEFAULT_PROVIDER)
    for name in provider_env_vars(provider):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def override_api_key() -> str:
    return (os.environ.get(API_KEY_OVERRIDE_ENV) or "").strip()


def resolve_api_key(
    config: AppConfig,
    explicit: str | None = None,
    provider: str | None = None,
) -> str:
    """Resolve a key: explicit > worker override > provider env > stored DPAPI."""

    provider = _credential_provider(config.api.provider if provider is None else provider)
    for candidate in (
        explicit,
        override_api_key(),
        environment_api_key(provider),
        stored_api_key(config, provider),
    ):
        if candidate and candidate.strip():
            return candidate.strip()
    return ""


def api_key_source(config: AppConfig, provider: str | None = None) -> str:
    provider = _credential_provider(config.api.provider if provider is None else provider)
    if override_api_key() or environment_api_key(provider):
        return "env"
    if has_stored_api_key(config, provider):
        return "stored"
    return "none"


def resolve_paragraph_merge_api_key(
    config: AppConfig,
    *,
    main_explicit_key: str | None = None,
) -> str:
    """Resolve the key for the optional paragraph-merge API.

    ``NOVEL_TRANSLATOR_API_KEY`` is the backend's override for the *main*
    provider.  It must never be sent to a different secondary provider.  A
    secondary model that uses another provider therefore uses that provider's
    own environment variable or DPAPI-stored key only.
    """

    merge = config.paragraph_merge
    main_provider = _credential_provider(config.api.provider)
    if merge.api_source == "secondary":
        # Dedicated optional override for a second endpoint (especially useful
        # for custom endpoints in CLI use). It is independent of the main
        # provider's worker override.
        dedicated = (os.environ.get(MERGE_API_KEY_ENV) or "").strip()
        if dedicated:
            return dedicated
    if merge.api_source != "secondary" or merge.provider == main_provider:
        return resolve_api_key(
            config,
            explicit=main_explicit_key,
            provider=main_provider,
        )
    # Never read NOVEL_TRANSLATOR_API_KEY here: in a GUI worker that variable
    # is the explicit override carrying the *main* provider's saved key.
    for name in provider_env_vars(merge.provider):
        if name == API_KEY_OVERRIDE_ENV:
            continue
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return stored_api_key(config, merge.provider)
