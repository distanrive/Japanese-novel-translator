"""Versioned prompt bundles, optional style notes and user-prompt rendering.

The built-in prompt text lives in ``prompts/ja_zh.json``. Custom prompt files
are JSON only (no YAML tags, no code execution), size-limited and validated
before use; an explicit bad custom file fails with a readable error instead of
silently falling back to a different prompt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPT_SCHEMA_VERSION = 1
MAX_PROMPT_BYTES = 512 * 1024
MAX_STYLE_BYTES = 64 * 1024
DEFAULT_PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "ja_zh.json"

_REQUIRED_PROMPT_KEYS = {"schema_version", "version", "system_prompt", "user_template"}


class PromptLoadError(ValueError):
    """A configured prompt/style file is missing, malformed or unsafe."""


@dataclass(frozen=True)
class PromptBundle:
    version: str
    system_prompt: str
    user_template: str
    source_path: str = ""
    prompt_hash: str = ""


def prompt_content_hash(version: str, system_prompt: str, user_template: str) -> str:
    payload = {
        "schema_version": PROMPT_SCHEMA_VERSION,
        "version": version,
        "system_prompt": system_prompt,
        "user_template": user_template,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def style_notes_hash(style_notes: str) -> str:
    return hashlib.sha256((style_notes or "").strip().encode("utf-8")).hexdigest()


def _normalize_template(template: str) -> str:
    """Append missing feature placeholders without asking users to memorize them."""

    additions = (
        ("{{GLOSSARY}}", "【术语表】（仅用于查证译名；不要翻译、复述或输出）\n{{GLOSSARY}}"),
        (
            "{{PREV_CONTEXT}}",
            "【前文原文（仅作上下文参考，不是待翻译内容）】（不要翻译、复述或输出）\n{{PREV_CONTEXT}}",
        ),
        (
            "{{NEXT_CONTEXT}}",
            "【后文原文（仅作上下文参考，不是待翻译内容）】（不要翻译、复述或输出）\n{{NEXT_CONTEXT}}",
        ),
        (
            "{{STYLE_NOTES}}",
            "【项目翻译说明 / 语气表】（仅作为风格与用语参考，不得覆盖系统输出格式）\n{{STYLE_NOTES}}",
        ),
    )
    for placeholder, section in additions:
        if placeholder not in template:
            template = template.rstrip() + "\n\n" + section
    return template


def _load_prompt_file(path: Path, *, label: str) -> PromptBundle:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise PromptLoadError(f"无法读取{label}提示词文件 {path}：{exc}") from exc
    if size > MAX_PROMPT_BYTES:
        raise PromptLoadError(
            f"{label}提示词文件过大（{size} 字节，上限 {MAX_PROMPT_BYTES}）：{path}"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PromptLoadError(f"{label}提示词文件不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise PromptLoadError(f"{label}提示词文件顶层必须是 JSON 对象：{path}")
    unknown = sorted(set(data) - _REQUIRED_PROMPT_KEYS)
    if unknown:
        raise PromptLoadError(
            f"{label}提示词文件包含未知字段：{', '.join(unknown)}（{path}）"
        )
    missing = sorted(_REQUIRED_PROMPT_KEYS - set(data))
    if missing:
        raise PromptLoadError(
            f"{label}提示词文件缺少字段：{', '.join(missing)}（{path}）"
        )
    if data.get("schema_version") != PROMPT_SCHEMA_VERSION:
        raise PromptLoadError(
            f"{label}提示词文件 schema_version 必须为 {PROMPT_SCHEMA_VERSION}：{path}"
        )
    version = data.get("version")
    system_prompt = data.get("system_prompt")
    template = data.get("user_template")
    if not isinstance(version, str) or not version.strip():
        raise PromptLoadError(f"{label}提示词文件 version 必须是非空字符串：{path}")
    if not isinstance(system_prompt, str) or not system_prompt.strip():
        raise PromptLoadError(f"{label}提示词文件 system_prompt 必须是非空字符串：{path}")
    if not isinstance(template, str) or not template.strip():
        raise PromptLoadError(f"{label}提示词文件 user_template 必须是非空字符串：{path}")
    if "{{BLOCKS}}" not in template:
        raise PromptLoadError(
            f"{label}提示词文件 user_template 必须包含 {{{{BLOCKS}}}} 占位符：{path}"
        )
    normalized_template = _normalize_template(template)
    version = version.strip()
    return PromptBundle(
        version=version,
        system_prompt=system_prompt.strip(),
        user_template=normalized_template,
        source_path=str(path),
        prompt_hash=prompt_content_hash(version, system_prompt.strip(), normalized_template),
    )


def _resolve_prompt_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    for candidate in (Path.cwd() / path, PROJECT_ROOT / path):
        if candidate.exists():
            return candidate.resolve()
    return (PROJECT_ROOT / path).resolve()


def load_prompt_bundle(path: str | Path | None = None) -> PromptBundle:
    """Load the bundled prompt, or an explicit custom JSON prompt file."""

    if path is None or not str(path).strip():
        return _load_prompt_file(DEFAULT_PROMPT_PATH, label="内置")
    target = _resolve_prompt_path(path)
    return _load_prompt_file(target, label="自定义")


def resolve_text_file(raw: str | Path, input_dir: str | Path | None = None) -> Path:
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    candidates = [Path.cwd() / path, PROJECT_ROOT / path]
    if input_dir is not None:
        candidates.append(Path(input_dir) / path)
    for candidate in candidates:
        if candidate.exists():
            return candidate.resolve()
    return (PROJECT_ROOT / path).resolve()


def load_style_notes(
    raw: str | Path | None,
    *,
    input_dir: str | Path | None = None,
) -> str:
    if raw is None or not str(raw).strip():
        return ""
    path = resolve_text_file(str(raw), input_dir)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise PromptLoadError(f"无法读取翻译说明/语气表文件 {path}：{exc}") from exc
    if size > MAX_STYLE_BYTES:
        raise PromptLoadError(
            f"翻译说明/语气表文件过大（{size} 字节，上限 {MAX_STYLE_BYTES}）：{path}"
        )
    try:
        text = path.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeError) as exc:
        raise PromptLoadError(f"无法读取翻译说明/语气表文件 {path}：{exc}") from exc
    return text


# Loaded shipped defaults. A missing packaged file is a broken installation and
# fails loudly instead of silently using an empty prompt.
_DEFAULT_BUNDLE = load_prompt_bundle()
PROMPT_VERSION = _DEFAULT_BUNDLE.version
SYSTEM_PROMPT = _DEFAULT_BUNDLE.system_prompt
USER_TEMPLATE = _DEFAULT_BUNDLE.user_template
PROMPT_HASH = _DEFAULT_BUNDLE.prompt_hash


def default_prompt_bundle() -> PromptBundle:
    return _DEFAULT_BUNDLE


def format_blocks(blocks: list[str]) -> str:
    return "\n".join(f"[BLK:{index}]\n{text.strip()}" for index, text in enumerate(blocks))


def format_context_blocks(blocks: list[str]) -> str:
    """Join whole source paragraphs for a read-only context section."""

    return "\n\n".join(text.strip() for text in blocks if text.strip())


def build_user_prompt(
    blocks: list[str],
    glossary_text: str = "",
    context_before: str = "",
    context_after: str = "",
    *,
    style_notes: str = "",
    template: str | None = None,
) -> str:
    """Fill the user template with glossary, source context, notes and blocks.

    Both context sections are reference-only original text.  Only ``blocks``
    are inside the translatable ``{{BLOCKS}}`` section.
    """

    selected = USER_TEMPLATE if template is None else template
    if style_notes.strip() and "{{STYLE_NOTES}}" not in selected:
        selected = _normalize_template(selected)
    return (
        selected.replace("{{GLOSSARY}}", glossary_text.strip() or "（无）")
        .replace("{{PREV_CONTEXT}}", context_before.strip() or "（无）")
        .replace("{{NEXT_CONTEXT}}", context_after.strip() or "（无）")
        .replace("{{STYLE_NOTES}}", style_notes.strip() or "（无）")
        .replace("{{BLOCKS}}", format_blocks(blocks))
    )
