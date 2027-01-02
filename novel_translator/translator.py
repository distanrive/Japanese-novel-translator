"""Block translation, chunk caching, validation and recovery.

The HTTP client lives in :mod:`novel_translator.api_client`; this module is
independent of any single provider or wire protocol.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time  # noqa: F401 - kept so old tests can patch translator.time.sleep
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable

from .api_client import ApiClient, CompletionClient
from .api_providers import get_provider
from .audit import (
    ConsistencyIssue,
    audit_blocks,
    audit_translation_consistency,
    parse_marked_blocks,
)
from .cache import TranslationCache
from .config import AppConfig
from .document import Document, ImageBlock, TextBlock
from .errors import PipelineCancelled, ResponseTruncated, TranslationError
from .glossary import GlossaryEntry, select_glossary
from .prompting import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    USER_TEMPLATE,
    PromptBundle,
    build_user_prompt,
    default_prompt_bundle,
    format_context_blocks,
    prompt_content_hash,
    style_notes_hash,
)
from .reasoning import (
    DEFAULT_REASONING_MODE,
    describe_reasoning,
    normalize_reasoning_budget_tokens,
    normalize_reasoning_mode,
)

ProgressCallback = Callable[[int, int, str], None]
LogCallback = Callable[..., None]

_CTX_IMAGE_BREAK = "【上下文场景分隔：插图】"
_CTX_HEADING = "【上下文标题】"
_CTX_AFTER_HEADING = "【上下文场景分隔：上一块是章节标题】"

# Backwards-compatible import name.  The implementation is now protocol-agnostic.
DeepSeekClient = ApiClient


def _build_context_markers(document: Document) -> dict[int, str]:
    """Mark heading/illustration breaks when text is reused as context.

    The translation context is still source-only, but a table of contents or
    an illustration can separate two scenes.  Without a visible marker the
    model sees the two sides as adjacent prose and may carry a speaker or
    pronoun across the break.  These labels are only applied to copied context;
    they never alter the source blocks that are translated.
    """

    markers: dict[int, str] = {}
    pending: list[str] = []
    for item in document.items:
        if isinstance(item, ImageBlock):
            pending.append(_CTX_IMAGE_BREAK)
            continue
        if not isinstance(item, TextBlock):
            continue
        parts: list[str] = []
        if item.is_heading:
            parts.append(_CTX_HEADING)
        if pending:
            parts.extend(pending)
            pending = []
        if parts:
            markers[item.block_id] = "\n".join(parts)
        if item.is_heading:
            pending.append(_CTX_AFTER_HEADING)
    return markers


@dataclass
class ChunkReport:
    index: int
    block_start: int
    block_end: int
    source_chars: int
    translation_chars: int
    length_ratio: float
    kana_count: int
    copied_source_lines: int
    status: str
    flags: list[str]
    cache_hit: bool
    model: str
    prompt_version: str
    provider: str = ""
    protocol: str = ""
    prompt_hash: str = ""
    prompt_source: str = ""
    style_notes_hash: str = ""
    reasoning_mode: str = ""
    reasoning_budget_tokens: int = 0
    reasoning_effective: str = ""
    context_paragraphs: int = 0
    consistency_repaired: int = 0
    consistency_unresolved: list[str] = field(default_factory=list)


@dataclass
class TranslationSummary:
    total_blocks: int
    translated_blocks: int
    chunks: int
    concurrency: int
    cache_hits: int
    api_calls: int
    rows: list[ChunkReport] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    prompt_version: str = PROMPT_VERSION
    model: str = ""
    provider: str = ""
    protocol: str = ""
    prompt_hash: str = ""
    prompt_source: str = ""
    style_notes_hash: str = ""
    reasoning_mode: str = ""
    reasoning_budget_tokens: int = 0
    reasoning_effective: str = ""
    reasoning: dict[str, Any] = field(default_factory=dict)
    context_paragraphs: int = 0
    consistency_repaired: int = 0
    consistency_unresolved: list[str] = field(default_factory=list)


@dataclass
class _ChunkTranslation:
    blocks: list[str]
    used_cache: bool
    consistency_repaired: int = 0
    consistency_unresolved: list[str] = field(default_factory=list)


def build_chunks(
    blocks: list[TextBlock],
    *,
    max_source_chars: int,
    max_blocks: int,
) -> list[list[TextBlock]]:
    chunks: list[list[TextBlock]] = []
    current: list[TextBlock] = []
    current_chars = 0
    for block in blocks:
        size = len(block.text)
        if current and (current_chars + size > max_source_chars or len(current) >= max_blocks):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(block)
        current_chars += size
    if current:
        chunks.append(current)
    return chunks


def chunks_fingerprint(
    source_texts: list[str],
    glossary_text: str,
    *,
    model: str,
    base_url: str,
    temperature: float,
    max_output_tokens: int,
    protocol: str = "openai_chat",
    provider: str = "deepseek",
    context_before: str = "",
    context_after: str = "",
    context_paragraphs: int = 0,
    prompt_version: str | None = None,
    system_prompt: str | None = None,
    user_template: str | None = None,
    prompt_hash: str | None = None,
    style_notes_hash_value: str = "",
    reasoning_mode: str = DEFAULT_REASONING_MODE,
    reasoning_budget_tokens: int = 0,
    reasoning_request: dict[str, Any] | None = None,
) -> str:
    selected_version = PROMPT_VERSION if prompt_version is None else prompt_version
    selected_system = SYSTEM_PROMPT if system_prompt is None else system_prompt
    selected_template = USER_TEMPLATE if user_template is None else user_template
    selected_hash = prompt_hash or prompt_content_hash(
        selected_version, selected_system, selected_template
    )
    payload = {
        "prompt_version": selected_version,
        "system_prompt": selected_system,
        "user_template": selected_template,
        "prompt_hash": selected_hash,
        "style_notes_hash": style_notes_hash_value,
        "model": model,
        "base_url": base_url.rstrip("/"),
        "protocol": protocol,
        "provider": provider,
        "temperature": round(float(temperature), 4),
        "max_output_tokens": int(max_output_tokens),
        "glossary": glossary_text,
        "sources": source_texts,
        "context_before": context_before,
        "context_after": context_after,
        "context_paragraphs": int(context_paragraphs),
    }
    selected_reasoning = normalize_reasoning_mode(reasoning_mode)
    selected_reasoning_budget = normalize_reasoning_budget_tokens(
        reasoning_budget_tokens
    )
    # auto/0 keeps the legacy request shape and is omitted from the payload.
    # The current default is max, so explicit settings and any concrete
    # reasoning payload must always invalidate.
    if selected_reasoning != "auto" or selected_reasoning_budget > 0 or reasoning_request:
        payload["reasoning_mode"] = selected_reasoning
        payload["reasoning_budget_tokens"] = selected_reasoning_budget
        if reasoning_request:
            payload["reasoning_request"] = reasoning_request
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class TranslationService:
    def __init__(
        self,
        client: CompletionClient,
        config: AppConfig,
        cache: TranslationCache,
        glossary: list[GlossaryEntry] | None = None,
        *,
        stop_event: threading.Event | None = None,
        on_progress: ProgressCallback | None = None,
        on_log: LogCallback | None = None,
        prompt_bundle: PromptBundle | None = None,
        style_notes: str = "",
    ) -> None:
        self.client = client
        self.config = config
        self.cache = cache
        self.glossary = glossary or []
        self.stop_event = stop_event
        self.on_progress = on_progress
        self.on_log = on_log
        self.prompt = prompt_bundle or default_prompt_bundle()
        self.style_notes = str(style_notes or "").strip()
        self.style_notes_hash = style_notes_hash(self.style_notes)
        self.context_paragraphs = int(config.translation.context_paragraphs)
        self.model = str(getattr(client, "model_name", "") or config.api.model)
        self.base_url = str(getattr(client, "base_url", "") or config.api.base_url)
        self.provider = str(getattr(client, "provider", "") or config.api.provider)
        self.protocol = str(getattr(client, "protocol", "") or config.api.protocol)
        self.reasoning_mode = normalize_reasoning_mode(
            getattr(client, "reasoning_mode", None) or config.api.reasoning_mode
        )
        self.reasoning_budget_tokens = normalize_reasoning_budget_tokens(
            getattr(
                client,
                "reasoning_budget_tokens",
                config.api.reasoning_budget_tokens,
            )
        )
        self.reasoning = describe_reasoning(
            provider=self.provider,
            protocol=self.protocol,
            model=self.model,
            mode=self.reasoning_mode,
            budget_tokens=self.reasoning_budget_tokens,
            max_output_tokens=self.config.api.max_output_tokens,
        )
        self.reasoning_effective = str(self.reasoning.get("effective", "auto"))
        self._cache_hits = 0
        self._total_blocks = 0
        self._context_markers: dict[int, str] = {}
        # Chunk workers share the cache, API client, progress counters and
        # log callback.  The cache/client hold their own locks; these locks
        # protect this service's own counters and user callback.
        self._stats_lock = threading.Lock()
        self._log_lock = threading.RLock()
        # Identical chunk fingerprints can occur (for example repeated source
        # blocks with context disabled).  Serialize cache-miss/request/cache-
        # write per fingerprint so concurrent workers share one paid request,
        # matching what the serial cache naturally did.
        self._fingerprint_locks: dict[str, threading.Lock] = {}
        self._fingerprint_failures: dict[str, BaseException] = {}
        self._fingerprint_locks_guard = threading.Lock()

    # ---------------------------------------------------------------- helpers
    def _log(
        self, message: str, level: str = "INFO", detail: bool = False
    ) -> None:
        if self.on_log:
            with self._log_lock:
                self.on_log(message, level, detail)

    def _log_unresolved(self, label: str, messages: list[str]) -> None:
        """Full unresolved issue details are term-bearing; keep them local.

        The default/GUI log only gets an aggregate count.  The full messages
        still flow into ``TranslationSummary.consistency_unresolved`` and the
        translation audit report, and the per-item lines go to run_detail.log.
        """

        if not messages:
            return
        for message in messages:
            self._log(f"译文一致性待复核：{message}", detail=True)
        self._log(
            f"译文一致性待复核：{label} 剩余 {len(messages)} 项；"
            "完整明细见 run_detail.log 与 translation_audit 报告",
            "WARN",
        )

    def _record_cache_hit(self) -> None:
        with self._stats_lock:
            self._cache_hits += 1

    def _lock_for_fingerprint(self, fingerprint: str) -> threading.Lock:
        with self._fingerprint_locks_guard:
            lock = self._fingerprint_locks.get(fingerprint)
            if lock is None:
                lock = threading.Lock()
                self._fingerprint_locks[fingerprint] = lock
            return lock

    def _check_cancel(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            raise PipelineCancelled("任务已停止")

    def _progress(self, current: int, total: int, message: str) -> None:
        if self.on_progress:
            self.on_progress(current, total, message)

    def _complete(self, system_prompt: str, user_prompt: str) -> str:
        return self.client.complete(system_prompt, user_prompt)

    def _context_for_chunk(
        self, blocks: list[TextBlock], start: int, end: int
    ) -> tuple[list[str], list[str]]:
        """Neighbouring whole source paragraphs on both sides of a chunk."""

        count = self.context_paragraphs
        if count <= 0:
            return [], []
        before = [
            self._context_text(block)
            for block in blocks[max(0, start - count) : start]
        ]
        after = [
            self._context_text(block) for block in blocks[end : end + count]
        ]
        return before, after

    def _context_text(self, block: TextBlock) -> str:
        marker = self._context_markers.get(block.block_id, "")
        return f"{marker}\n{block.text}" if marker else block.text

    @staticmethod
    def _chunk_label(blocks: list[TextBlock]) -> str:
        if not blocks:
            return "空片段"
        first = blocks[0].block_id + 1
        last = blocks[-1].block_id + 1
        return f"段落 {first}" if first == last else f"段落 {first}–{last}"

    def _retry_prompt(
        self,
        prompt: str,
        problems: list[str],
        attempt: int = 2,
        *,
        expected_count: int | None = None,
    ) -> str:
        detail = "；".join(problems) if problems else "输出不符合要求"
        if expected_count and expected_count > 0:
            range_text = (
                f"本批共 {expected_count} 块，合法标记只能从 [BLK:0] 到 "
                f"[BLK:{expected_count - 1}]，共 {expected_count} 个标记；"
                "不得多写下一个编号，也不得遗漏最后一个块。"
            )
        else:
            range_text = (
                "请检查输入块数量，严格只输出 [BLK:0] 到对应最后一个编号的译文块。"
            )
        return (
            prompt
            + f"\n\n【程序校验未通过（第 {attempt} 次尝试）】上一次输出的问题："
            + detail
            + "。"
            + range_text
            + " 请重新完整翻译以上全部段落，只输出这些块标记及对应译文，不要输出任何额外说明。"
        )

    def _consistency_issues(
        self,
        blocks: list[TextBlock],
        translated: list[str],
    ) -> dict[int, list[ConsistencyIssue]]:
        return audit_translation_consistency(
            [block.text for block in blocks],
            list(translated),
            self.glossary,
            block_ids=[block.block_id for block in blocks],
        )

    @staticmethod
    def _issue_messages(
        issues: dict[int, list[ConsistencyIssue]],
    ) -> list[str]:
        messages: list[str] = []
        for block_id in sorted(issues):
            for issue in issues[block_id]:
                messages.append(issue.as_text(block_id=block_id))
        return messages

    def _repair_consistency(
        self,
        blocks: list[TextBlock],
        translated: list[str],
        issues: dict[int, list[ConsistencyIssue]],
        *,
        context_before: list[str],
        context_after: list[str],
        glossary_text: str,
        label: str,
    ) -> tuple[list[str], dict[int, list[ConsistencyIssue]], int]:
        """Retranslate only flagged blocks once, then keep the better version."""

        flagged_positions = [
            position
            for position, block in enumerate(blocks)
            if block.block_id in issues
        ]
        if not flagged_positions:
            return list(translated), issues, 0
        issue_messages = self._issue_messages(issues)
        self._log(
            f"{label}：一致性检查发现 {len(issue_messages)} 处问题，"
            f"定向重译 {len(flagged_positions)} 个段落",
            detail=True,
        )
        repair_blocks = [blocks[position] for position in flagged_positions]
        repair_texts = [block.text for block in repair_blocks]
        limit = self.context_paragraphs
        if limit > 0:
            before = (
                list(context_before)
                + [self._context_text(block) for block in blocks[: flagged_positions[0]]]
            )[-limit:]
            after = (
                [self._context_text(block) for block in blocks[flagged_positions[-1] + 1 :]]
                + list(context_after)
            )[:limit]
        else:
            before = []
            after = []
        repair_prompt = build_user_prompt(
            repair_texts,
            glossary_text,
            format_context_blocks(before),
            format_context_blocks(after),
            style_notes=self.style_notes,
            template=self.prompt.user_template,
        )
        guidance: list[str] = []
        for repair_index, position in enumerate(flagged_positions):
            block = blocks[position]
            for issue in issues[block.block_id]:
                guidance.append(
                    f"- [BLK:{repair_index}]（原段落 {block.block_id + 1}）："
                    f"{issue.label}——{issue.detail}"
                )
        repair_prompt += (
            "\n\n【程序一致性修正】\n"
            "本次输入只包含需要修正的段落，并已按顺序重新编号为 "
            f"[BLK:0]…[BLK:{len(repair_blocks) - 1}]。\n"
            + "\n".join(guidance)
            + "\n请重新完整翻译这些段落，只输出这些块标记及对应译文；"
            "优先落实术语表译名，不得残留假名或未翻译英文，"
            "也不得为求自然改动原文事实或添加原文没有的内容。"
        )
        self._check_cancel()
        try:
            raw = self._complete(self.prompt.system_prompt, repair_prompt)
        except PipelineCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the already valid translation
            self._log(
                f"{label}：一致性定向重译请求失败，保留原译文："
                f"{type(exc).__name__}: {exc}",
                "WARN",
            )
            return list(translated), issues, 0
        parsed, parse_errors = parse_marked_blocks(raw, len(repair_blocks))
        if parsed is None:
            self._log(
                f"{label}：一致性定向重译输出格式未通过（{'; '.join(parse_errors)}），保留原译文",
                "WARN",
            )
            return list(translated), issues, 0
        repair_audit = audit_blocks(repair_texts, parsed)
        if not repair_audit.passed:
            self._log(
                f"{label}：一致性定向重译未通过基础校验"
                f"（{'; '.join(repair_audit.flags)}），保留原译文",
                "WARN",
            )
            return list(translated), issues, 0
        candidate = list(translated)
        for repair_index, position in enumerate(flagged_positions):
            candidate[position] = parsed[repair_index]
        final_audit = audit_blocks([block.text for block in blocks], candidate)
        if not final_audit.passed:
            self._log(
                f"{label}：一致性定向重译合并后未通过基础校验"
                f"（{'; '.join(final_audit.flags)}），保留原译文",
                "WARN",
            )
            return list(translated), issues, 0
        candidate_issues = self._consistency_issues(blocks, candidate)
        # Accept a repaired block only when that block itself improves (fewer
        # issues, and no new issue kind).  Net batch improvement alone could
        # otherwise hide a block that got worse while another block improved.
        accepted = 0
        for position in flagged_positions:
            block_id = blocks[position].block_id
            before_issues = issues.get(block_id, [])
            after_issues = candidate_issues.get(block_id, [])
            new_codes = {issue.code for issue in after_issues} - {
                issue.code for issue in before_issues
            }
            if len(after_issues) < len(before_issues) and not new_codes:
                accepted += 1
            else:
                candidate[position] = translated[position]
        before_count = sum(len(items) for items in issues.values())
        if not accepted:
            self._log(
                f"{label}：一致性定向重译没有逐块改善问题，保留原译文",
                detail=True,
            )
            return list(translated), issues, 0
        candidate_issues = self._consistency_issues(blocks, candidate)
        after_count = sum(len(items) for items in candidate_issues.values())
        if after_count >= before_count:
            self._log(
                f"{label}：一致性定向重译未减少问题（{before_count}→{after_count}），保留原译文",
                detail=True,
            )
            return list(translated), issues, 0
        changed = sum(
            candidate[position] != translated[position] for position in flagged_positions
        )
        self._log(
            f"{label}：一致性定向重译完成，修正 {changed} 个段落，"
            f"问题 {before_count}→{after_count}",
            detail=True,
        )
        return candidate, candidate_issues, changed

    def _translate_chunk(
        self,
        blocks: list[TextBlock],
        context_before: list[str],
        context_after: list[str],
        *,
        allow_cache_write: bool = True,
    ) -> _ChunkTranslation:
        self._check_cancel()
        source_texts = [block.text for block in blocks]
        label = self._chunk_label(blocks)
        glossary_text = select_glossary(self.glossary, "\n".join(source_texts))
        before_text = format_context_blocks(context_before)
        after_text = format_context_blocks(context_after)
        explicit_reasoning = (
            self.reasoning_mode != "auto" or self.reasoning_budget_tokens > 0
        )
        fingerprint = chunks_fingerprint(
            source_texts,
            glossary_text,
            model=self.model,
            base_url=self.base_url,
            temperature=self.config.api.temperature,
            max_output_tokens=self.config.api.max_output_tokens,
            protocol=self.protocol,
            provider=self.provider,
            context_before=before_text,
            context_after=after_text,
            context_paragraphs=self.context_paragraphs,
            prompt_version=self.prompt.version,
            system_prompt=self.prompt.system_prompt,
            user_template=self.prompt.user_template,
            prompt_hash=self.prompt.prompt_hash,
            style_notes_hash_value=self.style_notes_hash,
            reasoning_mode=self.reasoning_mode,
            reasoning_budget_tokens=self.reasoning_budget_tokens,
            reasoning_request=self.reasoning if explicit_reasoning else None,
        )
        with self._lock_for_fingerprint(fingerprint):
            prior_failure = self._fingerprint_failures.get(fingerprint)
            if prior_failure is not None:
                raise prior_failure
            try:
                return self._translate_chunk_locked(
                    blocks,
                    context_before,
                    context_after,
                    source_texts=source_texts,
                    label=label,
                    glossary_text=glossary_text,
                    before_text=before_text,
                    after_text=after_text,
                    fingerprint=fingerprint,
                    allow_cache_write=allow_cache_write,
                )
            except BaseException as exc:
                # Serial translation aborts on the first chunk error.  Share
                # that terminal failure with duplicates of this fingerprint
                # instead of paying for the same failing request again.
                self._fingerprint_failures[fingerprint] = exc
                raise

    def _translate_chunk_locked(
        self,
        blocks: list[TextBlock],
        context_before: list[str],
        context_after: list[str],
        *,
        source_texts: list[str],
        label: str,
        glossary_text: str,
        before_text: str,
        after_text: str,
        fingerprint: str,
        allow_cache_write: bool = True,
    ) -> _ChunkTranslation:
        """Cache/API body; caller holds the per-fingerprint lock."""

        # A worker may have waited behind another worker with the same
        # fingerprint; check cancellation again after acquiring that lock.
        self._check_cancel()
        cached_entry = self.cache.get_entry(fingerprint)
        cached = cached_entry[0] if cached_entry is not None else None
        cached_metadata = cached_entry[1] if cached_entry is not None else {}
        if cached is not None and len(cached) == len(blocks):
            cached_audit = audit_blocks(source_texts, cached)
            if cached_audit.passed:
                cached_issues = self._consistency_issues(blocks, cached)
                if not cached_issues:
                    self._record_cache_hit()
                    self._log(f"{label}：使用已缓存译文", detail=True)
                    return _ChunkTranslation(cached, True)
                unresolved = self._issue_messages(cached_issues)
                if cached_metadata.get("consistency_reviewed"):
                    self._record_cache_hit()
                    self._log(
                        f"{label}：使用已缓存译文（保留 {len(unresolved)} 项一致性待复核）",
                        detail=True,
                    )
                    self._log_unresolved(label, unresolved)
                    return _ChunkTranslation(cached, True, 0, unresolved)
                self._log(
                    f"{label}：缓存译文存在一致性待复核项，进入定向修正",
                    detail=True,
                )
                chosen, remaining, repaired_count = self._repair_consistency(
                    blocks,
                    cached,
                    cached_issues,
                    context_before=context_before,
                    context_after=context_after,
                    glossary_text=glossary_text,
                    label=label,
                )
                unresolved = self._issue_messages(remaining)
                if allow_cache_write:
                    self.cache.put(
                        fingerprint,
                        chosen,
                        model=self.model,
                        prompt_version=self.prompt.version,
                        metadata={
                            "blocks": len(blocks),
                            "model": self.model,
                            "provider": self.provider,
                            "protocol": self.protocol,
                            "prompt_hash": self.prompt.prompt_hash,
                            "prompt_source": self.prompt.source_path,
                            "style_notes_hash": self.style_notes_hash,
                            "context_paragraphs": self.context_paragraphs,
                            "reasoning_mode": self.reasoning_mode,
                            "reasoning_budget_tokens": self.reasoning_budget_tokens,
                            "reasoning_effective": self.reasoning_effective,
                            "consistency_reviewed": True,
                            "consistency_remaining": len(unresolved),
                        },
                    )
                self._log_unresolved(label, unresolved)
                return _ChunkTranslation(
                    chosen, False, repaired_count, unresolved
                )
            self._log(
                f"{label}：缓存译文未通过校验（{'; '.join(cached_audit.flags)}），重新翻译",
                "WARN",
            )

        prompt = build_user_prompt(
            source_texts,
            glossary_text,
            before_text,
            after_text,
            style_notes=self.style_notes,
            template=self.prompt.user_template,
        )
        problems: list[str] = []
        for attempt in range(2):
            self._check_cancel()
            request_prompt = (
                prompt
                if attempt == 0
                else self._retry_prompt(
                    prompt,
                    problems,
                    attempt + 1,
                    expected_count=len(blocks),
                )
            )
            try:
                raw = self._complete(self.prompt.system_prompt, request_prompt)
            except ResponseTruncated as exc:
                if len(blocks) > 1:
                    self._log(
                        f"{label}：输出被截断，拆分为更小段落重试", "WARN"
                    )
                    return self._split_and_translate(
                        blocks,
                        context_before,
                        context_after,
                        label,
                        fingerprint,
                        source_texts,
                        allow_cache_write=allow_cache_write,
                    )
                raise TranslationError(f"{label}：输出被截断，请调大 max_output_tokens：{exc}") from exc
            self._check_cancel()
            parsed, parse_errors = parse_marked_blocks(raw, len(blocks))
            if parsed is None:
                problems = parse_errors
                self._log(
                    f"{label}：输出格式校验未通过（{'; '.join(parse_errors)}）",
                    "WARN",
                )
                continue
            audit = audit_blocks(source_texts, parsed)
            if audit.passed:
                issues = self._consistency_issues(blocks, parsed)
                if issues:
                    chosen, remaining, repaired_count = self._repair_consistency(
                        blocks,
                        parsed,
                        issues,
                        context_before=context_before,
                        context_after=context_after,
                        glossary_text=glossary_text,
                        label=label,
                    )
                else:
                    chosen, remaining, repaired_count = parsed, {}, 0
                unresolved = self._issue_messages(remaining)
                if allow_cache_write:
                    self.cache.put(
                        fingerprint,
                        chosen,
                        model=self.model,
                        prompt_version=self.prompt.version,
                        metadata={
                            "blocks": len(blocks),
                            "model": self.model,
                            "provider": self.provider,
                            "protocol": self.protocol,
                            "prompt_hash": self.prompt.prompt_hash,
                            "prompt_source": self.prompt.source_path,
                            "style_notes_hash": self.style_notes_hash,
                            "context_paragraphs": self.context_paragraphs,
                            "reasoning_mode": self.reasoning_mode,
                            "reasoning_budget_tokens": self.reasoning_budget_tokens,
                            "reasoning_effective": self.reasoning_effective,
                            "consistency_reviewed": True,
                            "consistency_remaining": len(unresolved),
                        },
                    )
                self._log_unresolved(label, unresolved)
                return _ChunkTranslation(
                    chosen, False, repaired_count, unresolved
                )
            problems = audit.flags
            self._log(
                f"{label}：译后校验未通过（{'; '.join(audit.flags)}）", "WARN"
            )

        if len(blocks) > 1:
            self._log(
                f"{label}：两次校验仍未通过，拆分为更小段落重试", "WARN"
            )
            return self._split_and_translate(
                blocks,
                context_before,
                context_after,
                label,
                fingerprint,
                source_texts,
                allow_cache_write=allow_cache_write,
            )
        raise TranslationError(
            f"{label}：翻译校验未通过（{'; '.join(problems) or '输出格式错误'}）"
        )

    def _split_and_translate(
        self,
        blocks: list[TextBlock],
        context_before: list[str],
        context_after: list[str],
        label: str,
        parent_fingerprint: str,
        source_texts: list[str],
        *,
        allow_cache_write: bool = True,
    ) -> _ChunkTranslation:
        middle = len(blocks) // 2
        limit = self.context_paragraphs
        if limit > 0:
            # A split makes the sibling half the nearest neighbour.  Context
            # stays source-only and still contains whole paragraphs.
            left_after = (
                [self._context_text(block) for block in blocks[middle:]]
                + list(context_after)
            )[:limit]
            right_before = (
                list(context_before)
                + [self._context_text(block) for block in blocks[:middle]]
            )[-limit:]
        else:
            left_after = []
            right_before = []
        left = self._translate_chunk(
            blocks[:middle],
            context_before,
            left_after,
            allow_cache_write=False,
        )
        right = self._translate_chunk(
            blocks[middle:],
            right_before,
            context_after,
            allow_cache_write=False,
        )
        combined = left.blocks + right.blocks
        if len(combined) != len(blocks):
            raise TranslationError(f"{label}：拆分翻译后块数量不一致")
        final_audit = audit_blocks(source_texts, combined)
        if not final_audit.passed:
            raise TranslationError(f"{label}：拆分翻译后仍未通过校验（{'; '.join(final_audit.flags)}）")
        unresolved = list(left.consistency_unresolved) + list(
            right.consistency_unresolved
        )
        if allow_cache_write:
            self.cache.put(
                parent_fingerprint,
                combined,
                model=self.model,
                prompt_version=self.prompt.version,
                metadata={
                    "split_fallback": True,
                    "provider": self.provider,
                    "protocol": self.protocol,
                    "prompt_hash": self.prompt.prompt_hash,
                    "context_paragraphs": self.context_paragraphs,
                    "reasoning_mode": self.reasoning_mode,
                    "reasoning_budget_tokens": self.reasoning_budget_tokens,
                    "reasoning_effective": self.reasoning_effective,
                    "consistency_reviewed": True,
                    "consistency_remaining": len(unresolved),
                },
            )
        return _ChunkTranslation(
            combined,
            left.used_cache or right.used_cache,
            left.consistency_repaired + right.consistency_repaired,
            unresolved,
        )

    # ---------------------------------------------------------------- public
    def _chunk_report(
        self,
        index: int,
        chunk: list[TextBlock],
        audit: Any,
        result: _ChunkTranslation,
    ) -> ChunkReport:
        """Build the deterministic per-chunk report after its result is final."""

        return ChunkReport(
            index=index,
            block_start=chunk[0].block_id + 1,
            block_end=chunk[-1].block_id + 1,
            source_chars=audit.source_chars,
            translation_chars=audit.translation_chars,
            length_ratio=audit.length_ratio,
            kana_count=audit.kana_count,
            copied_source_lines=audit.copied_source_lines,
            status=audit.status,
            flags=list(audit.flags),
            cache_hit=result.used_cache,
            model=self.model,
            prompt_version=self.prompt.version,
            provider=self.provider,
            protocol=self.protocol,
            prompt_hash=self.prompt.prompt_hash,
            prompt_source=self.prompt.source_path,
            style_notes_hash=self.style_notes_hash,
            reasoning_mode=self.reasoning_mode,
            reasoning_budget_tokens=self.reasoning_budget_tokens,
            reasoning_effective=self.reasoning_effective,
            context_paragraphs=self.context_paragraphs,
            consistency_repaired=result.consistency_repaired,
            consistency_unresolved=list(result.consistency_unresolved),
        )

    def translate(self, document: Document) -> TranslationSummary:
        blocks = document.text_blocks()
        self._context_markers = _build_context_markers(document)
        self._total_blocks = len(blocks)
        self._cache_hits = 0
        # A TranslationService instance may be reused; fingerprint locks and
        # shared failures are scoped to this translate() invocation.
        with self._fingerprint_locks_guard:
            self._fingerprint_locks.clear()
            self._fingerprint_failures.clear()
        if not blocks:
            return TranslationSummary(
                total_blocks=0,
                translated_blocks=0,
                chunks=0,
                concurrency=0,
                cache_hits=0,
                api_calls=int(getattr(self.client, "calls", 0)),
                rows=[],
                usage=dict(getattr(self.client, "usage", {}) or {}),
                model=self.model,
                provider=self.provider,
                protocol=self.protocol,
                prompt_version=self.prompt.version,
                prompt_hash=self.prompt.prompt_hash,
                prompt_source=self.prompt.source_path,
                style_notes_hash=self.style_notes_hash,
                reasoning_mode=self.reasoning_mode,
                reasoning_budget_tokens=self.reasoning_budget_tokens,
                reasoning_effective=self.reasoning_effective,
                reasoning=dict(self.reasoning),
                context_paragraphs=self.context_paragraphs,
            )
        chunks = build_chunks(
            blocks,
            max_source_chars=self.config.translation.max_source_chars,
            max_blocks=self.config.translation.max_blocks,
        )
        # Chunks only read immutable source/context/glossary data and use
        # independent cache keys.  Prepare their descriptors on the calling
        # thread, run a bounded window concurrently, and commit each returned
        # chunk's disjoint blocks on the calling thread.  Rows are rebuilt in
        # original chunk order before the summary is returned.
        chunk_specs: list[tuple[int, list[TextBlock], list[str], list[str]]] = []
        chunk_start = 0
        for index, chunk in enumerate(chunks, start=1):
            chunk_end = chunk_start + len(chunk)
            context_before, context_after = self._context_for_chunk(
                blocks, chunk_start, chunk_end
            )
            chunk_specs.append((index, chunk, context_before, context_after))
            chunk_start = chunk_end
        workers = min(
            max(1, int(self.config.translation.concurrency)),
            len(chunks),
        )
        rows_by_index: dict[int, ChunkReport] = {}
        completed = 0
        next_spec = 0
        errors_by_index: dict[int, BaseException] = {}
        in_flight: dict[Any, tuple[int, list[TextBlock]]] = {}
        executor = ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="jnt-translate",
        )

        def submit_next() -> None:
            nonlocal next_spec
            index, chunk, context_before, context_after = chunk_specs[next_spec]
            future = executor.submit(
                self._translate_chunk,
                chunk,
                context_before,
                context_after,
            )
            in_flight[future] = (index, chunk)
            next_spec += 1

        try:
            while (
                next_spec < len(chunk_specs)
                and len(in_flight) < workers
                and not errors_by_index
            ):
                submit_next()
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    index, chunk = in_flight.pop(future)
                    try:
                        result = future.result()
                    except BaseException as exc:  # noqa: BLE001 - re-raised below
                        errors_by_index.setdefault(index, exc)
                        continue
                    translated = result.blocks
                    if len(translated) != len(chunk):
                        errors_by_index.setdefault(
                            index,
                            TranslationError(
                                f"翻译结果块数量不一致（{self._chunk_label(chunk)}）"
                            ),
                        )
                        continue
                    source_texts = [block.text for block in chunk]
                    audit = audit_blocks(source_texts, translated)
                    if not audit.passed:
                        errors_by_index.setdefault(
                            index,
                            TranslationError(
                                f"{self._chunk_label(chunk)}：最终译文未通过校验"
                                f"（{'; '.join(audit.flags)}）"
                            ),
                        )
                        continue
                    for block, text in zip(chunk, translated):
                        block.translated = text
                    self._log(
                        f"第 {index} 个分块完成（累计 {completed + 1}/{len(chunks)}）："
                        f"{self._chunk_label(chunk)}，"
                        f"字符 {audit.source_chars}→{audit.translation_chars}"
                        + ("（缓存）" if result.used_cache else "")
                        + (
                            f"，一致性定向修正 {result.consistency_repaired} 段"
                            if result.consistency_repaired
                            else ""
                        ),
                        detail=True,
                    )
                    rows_by_index[index] = self._chunk_report(
                        index, chunk, audit, result
                    )
                    completed += 1
                    self._progress(
                        completed,
                        len(chunks),
                        f"{get_provider(self.provider).label} 翻译 "
                        f"{completed} / {len(chunks)} 段"
                        f"（{self._chunk_label(chunk)}）",
                    )
                if not errors_by_index:
                    while (
                        next_spec < len(chunk_specs)
                        and len(in_flight) < workers
                    ):
                        submit_next()
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        if errors_by_index:
            first_index = min(errors_by_index)
            for index in sorted(errors_by_index):
                if index == first_index:
                    continue
                error = errors_by_index[index]
                if isinstance(error, Exception) and not isinstance(
                    error, PipelineCancelled
                ):
                    self._log(
                        f"翻译分块 {index}/{len(chunks)} 失败："
                        f"{type(error).__name__}: {error}",
                        "ERROR",
                    )
            raise errors_by_index[first_index]
        rows = [rows_by_index[index] for index in range(1, len(chunks) + 1)]
        return TranslationSummary(
            total_blocks=len(blocks),
            translated_blocks=len(blocks),
            chunks=len(chunks),
            concurrency=workers,
            cache_hits=self._cache_hits,
            api_calls=int(getattr(self.client, "calls", 0)),
            rows=rows,
            usage=dict(getattr(self.client, "usage", {}) or {}),
            model=self.model,
            provider=self.provider,
            protocol=self.protocol,
            prompt_version=self.prompt.version,
            prompt_hash=self.prompt.prompt_hash,
            prompt_source=self.prompt.source_path,
            style_notes_hash=self.style_notes_hash,
            reasoning_mode=self.reasoning_mode,
            reasoning_budget_tokens=self.reasoning_budget_tokens,
            reasoning_effective=self.reasoning_effective,
            reasoning=dict(self.reasoning),
            context_paragraphs=self.context_paragraphs,
            consistency_repaired=sum(row.consistency_repaired for row in rows),
            consistency_unresolved=[
                message for row in rows for message in row.consistency_unresolved
            ],
        )
