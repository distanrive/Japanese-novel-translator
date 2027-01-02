"""Optional reflow-only paragraph merge pass.

The translation contract (``[BLK:n]``, audit, SQLite machine cache, review
artifacts) is never changed here.  This pass groups *already translated*
adjacent body blocks into natural paragraphs by asking a model for a JSON list
of block-id groups.  It never accepts rewritten translation text.  Grouping is
cached separately and applied only while rendering the Chinese Markdown.

The pass is opt-in.  It can reuse the main translation API/model or a second
explicitly configured model; its reasoning tier is configured independently
(default high) and its output allowance follows the main API's
``max_output_tokens`` setting.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import AppConfig
from .document import Document, ImageBlock, TextBlock
from .errors import ApiError, PipelineCancelled, ResponseTruncated, StageError
from .reasoning import (
    describe_reasoning,
    normalize_deepseek_reasoning_mode,
    normalize_reasoning_budget_tokens,
)
from .utils import atomic_write_json, read_json, utc_now

PARAGRAPH_MERGE_SCHEMA_VERSION = 2
PARAGRAPH_MERGE_PROMPT_VERSION = "2026-12-28.2"
FATAL_MERGE_ERROR_KINDS = frozenset({"auth", "quota", "model_not_found", "bad_request"})
MAX_CONSECUTIVE_MERGE_FAILURES = 2
# Thinking tokens count toward ``max_tokens``.  A hard 8192-token cap for this
# stage truncated high/max-thinking batches before they could emit the JSON
# grouping (11 of 61 batches were truncated in a real high-thinking run, and
# 6 more were skipped by the old consecutive-failure stop), so the merge stage
# now uses the main API's configured allowance (default 65536) instead of a
# separate small cap.  The main translation budget is untouched.
LogCallback = Callable[..., None]
ProgressCallback = Callable[[int, int, str], None]

PARAGRAPH_MERGE_SYSTEM_PROMPT = """你是中文小说的段落排版编辑。用户会给出若干已经翻译完成、按原文顺序排列的短段落，每段带有固定的 [BLK:n] 编号。
你的唯一任务是决定哪些相邻段落应属于同一个自然段，并只输出分组编号。

规则：
1. 不翻译、不改写、不润色、不增删任何文字，也不要返回译文。
2. 只把相邻编号合并为连续组；每个输入编号必须恰好出现一次，按升序排列。
3. 只合并明显因 OCR 分列、换行或过短分句而被切碎、合起来读更自然的段落。不要把正常短段强行拉长。
4. 后续批次的开头可能给出与上一批重叠的最后一个编号（锚点）。它若与后面的编号放在同一组，就表示允许跨批把上一段与本批续接；不要因为它在批首就一律单独分组。
5. 对话说话人变化、场景/视角/时间跳跃、标题或插图前后，保守地保持分段。不同说话人的台词绝不合并；一段里已有两对以上引号且说话人可能不同时，不要再把相邻块并进去，保持原块为单独组。台词只能与明确属于它的说话人提示叙述合并，不能接到另一人的台词或动作后面。
6. 只输出一个 JSON 对象，不要 Markdown 代码块或解释。格式必须严格为：
{"groups":[[编号,...],[编号],...]}
例如 {"groups":[[0,1],[2],[3,4]]}。"""


class ParagraphMergeError(StageError):
    """Paragraph merge could not be configured/loaded or produced invalid data."""


@dataclass(frozen=True)
class MergeApiSettings:
    source: str
    provider: str
    protocol: str
    base_url: str
    model: str
    reasoning_mode: str
    reasoning_budget_tokens: int
    temperature: float
    max_output_tokens: int
    timeout_seconds: int
    retries: int
    max_retry_wait_seconds: int

    def reasoning_description(self) -> dict[str, Any]:
        return describe_reasoning(
            provider=self.provider,
            protocol=self.protocol,
            model=self.model,
            mode=self.reasoning_mode,
            budget_tokens=self.reasoning_budget_tokens,
            max_output_tokens=self.max_output_tokens,
        )


def merge_api_settings(config: AppConfig) -> MergeApiSettings:
    """Resolve which API/model is used for paragraph merging.

    Primary mode copies the main API's model.  Secondary mode requires an
    explicit model name.  The reasoning tier is the explicit, independent
    ``paragraph_merge.reasoning_mode`` (default ``high``) for both modes and
    never silently inherits the main translation's setting.  Timeouts, retries,
    temperature and the output allowance (``api.max_output_tokens``, default
    65536) all come from the main API.
    """

    api = config.api
    merge = config.paragraph_merge
    reasoning_mode = normalize_deepseek_reasoning_mode(
        merge.reasoning_mode, default="high"
    )
    reasoning_budget = normalize_reasoning_budget_tokens(api.reasoning_budget_tokens)
    max_output_tokens = int(api.max_output_tokens)
    if merge.api_source != "secondary":
        return MergeApiSettings(
            source="translation",
            provider=api.provider,
            protocol=api.protocol,
            base_url=api.base_url,
            model=api.model,
            reasoning_mode=reasoning_mode,
            reasoning_budget_tokens=reasoning_budget,
            temperature=float(api.temperature),
            max_output_tokens=max_output_tokens,
            timeout_seconds=int(api.timeout_seconds),
            retries=int(api.retries),
            max_retry_wait_seconds=int(api.max_retry_wait_seconds),
        )
    if not str(merge.model or "").strip():
        raise ParagraphMergeError(
            "已启用第二模型段落合并，但未填写第二模型名。"
            "请在「配置 → 段落合并」选择模型；或改回“与主翻译 API 相同”。"
        )
    return MergeApiSettings(
        source="secondary",
        provider=merge.provider,
        protocol=merge.protocol,
        base_url=merge.base_url,
        model=merge.model,
        reasoning_mode=reasoning_mode,
        reasoning_budget_tokens=reasoning_budget,
        temperature=float(api.temperature),
        max_output_tokens=max_output_tokens,
        timeout_seconds=int(api.timeout_seconds),
        retries=int(api.retries),
        max_retry_wait_seconds=int(api.max_retry_wait_seconds),
    )


def _document_layout_items(document: Document) -> list[list[Any]]:
    items: list[list[Any]] = []
    for item in document.items:
        if isinstance(item, TextBlock):
            items.append(
                [
                    "text",
                    int(item.block_id),
                    int(item.heading_level),
                    item.text,
                    item.translated if item.translated is not None else "",
                ]
            )
        elif isinstance(item, ImageBlock):
            items.append(["image", int(item.page_index), item.kind, item.filename])
    return items


def layout_input_fingerprint(document: Document, settings: MergeApiSettings) -> str:
    payload = {
        "schema_version": PARAGRAPH_MERGE_SCHEMA_VERSION,
        "prompt_version": PARAGRAPH_MERGE_PROMPT_VERSION,
        "settings": asdict(settings),
        "reasoning": settings.reasoning_description(),
        "items": _document_layout_items(document),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def body_runs(document: Document) -> list[list[int]]:
    """Consecutive non-heading body blocks separated by headings/images."""

    runs: list[list[int]] = []
    current: list[int] = []
    for item in document.items:
        if isinstance(item, TextBlock) and not item.is_heading:
            current.append(int(item.block_id))
            continue
        if current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def batches_for_runs(runs: list[list[int]], batch_blocks: int) -> list[list[int]]:
    """Split body runs into batches with a one-block overlap at boundaries.

    Each run's first batch contains up to ``batch_blocks`` blocks.  Every
    following batch starts with the previous batch's last block id (the
    anchor) and then new blocks, still at most ``batch_blocks`` ids in total.
    The overlap lets a later batch decide whether that anchor joins the next
    block, which stitches the two adjacent paragraph groups across the
    artificial batch boundary.  Headings/images remain hard run boundaries.
    """

    size = max(1, int(batch_blocks))
    batches: list[list[int]] = []
    for run in runs:
        if not run:
            continue
        if size == 1:
            batches.extend([[block_id] for block_id in run])
            continue
        start = 0
        while start < len(run):
            end = min(len(run), start + size)
            batches.append(list(run[start:end]))
            if end >= len(run):
                break
            # The next batch starts with this batch's last block as anchor.
            start = end - 1
    return batches


def stitch_batch_groups(
    accumulated: list[list[int]],
    block_ids: list[int],
    groups: list[list[int]],
) -> bool:
    """Merge one validated batch grouping into the accumulated paragraph groups.

    Adjacent batches overlap exactly on ``block_ids[0]``.  If this batch puts
    the anchor together with following blocks, extend the previous group
    (which ended at the anchor) with those new blocks.  If the anchor is a
    singleton group, the boundary stays a paragraph break.  Returns True when
    a cross-batch join occurred.
    """

    if not groups:
        return False
    anchor = int(block_ids[0])
    first = [int(value) for value in groups[0]]
    if not first or first[0] != anchor:
        raise ParagraphMergeError(
            f"段落合并批次的分组未从锚点 block {anchor} 开始"
        )
    normalized = [
        [int(value) for value in group] for group in groups
    ]
    if not accumulated or accumulated[-1][-1] != anchor:
        accumulated.extend(normalized)
        return False
    if len(first) > 1:
        accumulated[-1].extend(first[1:])
        accumulated.extend(normalized[1:])
        return True
    accumulated.extend(normalized[1:])
    return False


def build_batch_prompt(
    block_ids: list[int],
    translations: dict[int, str],
) -> tuple[str, str]:
    chunks: list[str] = []
    for block_id in block_ids:
        text = str(translations.get(block_id, "")).strip()
        chunks.append(f"[BLK:{block_id}]\n{text}")
    user_prompt = (
        "【待分组段落】（编号是原始 block_id，必须原样使用）\n"
        + "\n\n".join(chunks)
        + "\n\n请只返回覆盖以上全部编号的 JSON 分组：{\"groups\":[[...]]}"
    )
    return PARAGRAPH_MERGE_SYSTEM_PROMPT, user_prompt


def parse_paragraph_groups(
    raw: str,
    expected_ids: list[int],
) -> tuple[list[list[int]] | None, list[str]]:
    """Parse a reflow-only grouping answer; never accept any translated text."""

    expected = [int(value) for value in expected_ids]
    if not isinstance(raw, str) or not raw.strip():
        return None, ["模型返回了空的分组结果"]
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None, ["输出不是 JSON 对象"]
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        return None, [f"输出不是合法 JSON：{exc.msg}"]
    if not isinstance(payload, dict) or set(payload) != {"groups"}:
        return None, ['输出必须是仅含 "groups" 字段的 JSON 对象']
    raw_groups = payload["groups"]
    if not isinstance(raw_groups, list) or not raw_groups:
        return None, ['"groups" 必须是非空数组']
    groups: list[list[int]] = []
    flattened: list[int] = []
    for position, raw_group in enumerate(raw_groups, start=1):
        if not isinstance(raw_group, list) or not raw_group:
            return None, [f"第 {position} 个分组必须是非空编号数组"]
        group: list[int] = []
        for value in raw_group:
            if isinstance(value, bool) or not isinstance(value, int):
                return None, ["分组编号必须是整数"]
            if group and value != group[-1] + 1:
                return None, ["同一分组内的编号必须严格连续升序"]
            group.append(value)
        flattened.extend(group)
        groups.append(group)
    if flattened != expected:
        missing = [value for value in expected if value not in flattened]
        extra = [value for value in flattened if value not in expected]
        duplicates = sorted({value for value in flattened if flattened.count(value) > 1})
        details: list[str] = []
        if missing:
            details.append(f"缺少编号 {missing}")
        if extra:
            details.append(f"多余编号 {extra}")
        if duplicates:
            details.append(f"重复编号 {duplicates}")
        if not details:
            details.append("编号必须按输入顺序恰好覆盖一次")
        return None, ["分组不完整：" + "；".join(details)]
    return groups, []


def _batch_fingerprint(
    block_ids: list[int],
    translations: dict[int, str],
    settings: MergeApiSettings,
    system_prompt: str,
    user_prompt: str,
) -> str:
    payload = {
        "schema_version": PARAGRAPH_MERGE_SCHEMA_VERSION,
        "prompt_version": PARAGRAPH_MERGE_PROMPT_VERSION,
        "settings": asdict(settings),
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "block_ids": block_ids,
        "translations": [translations.get(block_id, "") for block_id in block_ids],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ParagraphMergeCache:
    """Small JSON cache for validated grouping answers, keyed by full prompt."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        raw = read_json(self.path, default={})
        self.entries: dict[str, Any] = {}
        if isinstance(raw, dict) and raw.get("schema_version") == PARAGRAPH_MERGE_SCHEMA_VERSION:
            entries = raw.get("entries")
            if isinstance(entries, dict):
                self.entries = dict(entries)
        self.dirty = False

    def get(self, fingerprint: str, block_ids: list[int]) -> list[list[int]] | None:
        with self._lock:
            entry = self.entries.get(fingerprint)
            if not isinstance(entry, dict) or entry.get("block_ids") != block_ids:
                return None
            groups = entry.get("groups")
            if not isinstance(groups, list):
                return None
            parsed = _validate_batch_groups(groups, block_ids)
            return parsed

    def put(self, fingerprint: str, block_ids: list[int], groups: list[list[int]]) -> None:
        with self._lock:
            self.entries[fingerprint] = {
                "block_ids": list(block_ids),
                "groups": [list(group) for group in groups],
            }
            self.dirty = True

    def save(self) -> None:
        with self._lock:
            if not self.dirty:
                return
            atomic_write_json(
                self.path,
                {
                    "schema_version": PARAGRAPH_MERGE_SCHEMA_VERSION,
                    "entries": self.entries,
                },
            )
            self.dirty = False


def _validate_batch_groups(groups: Any, block_ids: list[int]) -> list[list[int]] | None:
    if not isinstance(groups, list) or not groups:
        return None
    flattened: list[int] = []
    normalized: list[list[int]] = []
    for raw_group in groups:
        if not isinstance(raw_group, list) or not raw_group:
            return None
        group: list[int] = []
        for value in raw_group:
            if isinstance(value, bool) or not isinstance(value, int):
                return None
            group.append(value)
        normalized.append(group)
        flattened.extend(group)
    if flattened != block_ids:
        return None
    return normalized


def validate_paragraph_groups(document: Document, groups: Any) -> list[list[int]]:
    """Validate full coverage/order and forbid crossing headings or images."""

    if not isinstance(groups, list):
        raise ParagraphMergeError("段落布局 groups 必须是数组")
    text_blocks = document.text_blocks()
    expected_ids = [int(block.block_id) for block in text_blocks]
    flattened: list[int] = []
    normalized: list[list[int]] = []
    for raw_group in groups:
        if not isinstance(raw_group, list) or not raw_group:
            raise ParagraphMergeError("段落布局的每个分组必须是非空编号数组")
        group: list[int] = []
        for value in raw_group:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ParagraphMergeError("段落布局的分组编号必须是整数")
            group.append(value)
        normalized.append(group)
        flattened.extend(group)
    if flattened != expected_ids:
        raise ParagraphMergeError(
            "段落布局的 block_id 必须恰好覆盖全部正文块并按原顺序出现，不能遗漏、重复或重排"
        )
    allowed_next: set[tuple[int, int]] = set()
    items = document.items
    for left, right in zip(items, items[1:]):
        if (
            isinstance(left, TextBlock)
            and isinstance(right, TextBlock)
            and not left.is_heading
            and not right.is_heading
        ):
            allowed_next.add((int(left.block_id), int(right.block_id)))
    for group in normalized:
        if len(group) > 1:
            for earlier, later in zip(group, group[1:]):
                if (earlier, later) not in allowed_next:
                    raise ParagraphMergeError(
                        f"段落布局试图跨标题/插图或非相邻块合并：[{earlier}, {later}]"
                    )
    return normalized


def apply_paragraph_groups(document: Document, groups: list[list[int]]) -> list[list[int]]:
    normalized = validate_paragraph_groups(document, groups)
    by_id = {block.block_id: block for block in document.text_blocks()}
    for group_id, group in enumerate(normalized):
        for block_id in group:
            by_id[block_id].paragraph_group = group_id
    return normalized


@dataclass
class ParagraphMergeSummary:
    api_source: str = "translation"
    model: str = ""
    provider: str = ""
    protocol: str = ""
    reasoning_mode: str = ""
    reasoning_budget_tokens: int = 0
    reasoning_effective: str = ""
    max_output_tokens: int = 0
    source_blocks: int = 0
    paragraphs: int = 0
    batches: int = 0
    concurrency: int = 0
    cache_hits: int = 0
    api_calls: int = 0
    failed_batches: int = 0
    overlap_joins: int = 0
    warnings: list[str] = field(default_factory=list)
    layout_path: str = ""
    reused_layout: bool = False
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def merged_blocks(self) -> int:
        return max(0, int(self.source_blocks) - int(self.paragraphs))

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "api_source": self.api_source,
            "model": self.model,
            "provider": self.provider,
            "protocol": self.protocol,
            "reasoning_mode": self.reasoning_mode,
            "reasoning_budget_tokens": self.reasoning_budget_tokens,
            "reasoning_effective": self.reasoning_effective,
            "max_output_tokens": self.max_output_tokens,
            "source_blocks": self.source_blocks,
            "paragraphs": self.paragraphs,
            "merged_blocks": self.merged_blocks,
            "batches": self.batches,
            "concurrency": self.concurrency,
            "cache_hits": self.cache_hits,
            "api_calls": self.api_calls,
            "failed_batches": self.failed_batches,
            "overlap_joins": self.overlap_joins,
            "warnings": list(self.warnings),
            "layout_path": self.layout_path,
            "reused_layout": self.reused_layout,
            "usage": dict(self.usage),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ParagraphMergeSummary":
        return cls(
            api_source=str(payload.get("api_source", "translation") or "translation"),
            model=str(payload.get("model", "") or ""),
            provider=str(payload.get("provider", "") or ""),
            protocol=str(payload.get("protocol", "") or ""),
            reasoning_mode=str(payload.get("reasoning_mode", "") or ""),
            reasoning_budget_tokens=int(payload.get("reasoning_budget_tokens", 0) or 0),
            reasoning_effective=str(payload.get("reasoning_effective", "") or ""),
            max_output_tokens=int(payload.get("max_output_tokens", 0) or 0),
            source_blocks=int(payload.get("source_blocks", 0) or 0),
            paragraphs=int(payload.get("paragraphs", 0) or 0),
            batches=int(payload.get("batches", 0) or 0),
            concurrency=int(payload.get("concurrency", 0) or 0),
            cache_hits=int(payload.get("cache_hits", 0) or 0),
            api_calls=int(payload.get("api_calls", 0) or 0),
            failed_batches=int(payload.get("failed_batches", 0) or 0),
            overlap_joins=int(payload.get("overlap_joins", 0) or 0),
            warnings=[str(item) for item in payload.get("warnings", []) if str(item)],
            layout_path=str(payload.get("layout_path", "") or ""),
            reused_layout=bool(payload.get("reused_layout", False)),
            usage={
                str(key): int(value)
                for key, value in (payload.get("usage") or {}).items()
                if isinstance(value, int)
            },
        )


def _summary_for_settings(
    settings: MergeApiSettings,
    *,
    source_blocks: int,
    paragraphs: int,
) -> ParagraphMergeSummary:
    reasoning = settings.reasoning_description()
    return ParagraphMergeSummary(
        api_source=settings.source,
        model=settings.model,
        provider=settings.provider,
        protocol=settings.protocol,
        reasoning_mode=settings.reasoning_mode,
        reasoning_budget_tokens=settings.reasoning_budget_tokens,
        reasoning_effective=str(reasoning.get("effective", "auto")),
        max_output_tokens=settings.max_output_tokens,
        source_blocks=source_blocks,
        paragraphs=paragraphs,
    )


def _usage_delta(
    before_usage: dict[str, int], after_usage: dict[str, Any]
) -> dict[str, int]:
    delta: dict[str, int] = {}
    for key, value in after_usage.items():
        if not isinstance(value, int):
            continue
        previous = int(before_usage.get(key, 0) or 0)
        amount = int(value) - previous
        if amount:
            delta[str(key)] = amount
    return delta


def _group_batch(
    client: Any,
    block_ids: list[int],
    translations: dict[int, str],
    settings: MergeApiSettings,
    cache: ParagraphMergeCache,
) -> tuple[list[list[int]], bool]:
    system_prompt, user_prompt = build_batch_prompt(block_ids, translations)
    fingerprint = _batch_fingerprint(
        block_ids, translations, settings, system_prompt, user_prompt
    )
    cached = cache.get(fingerprint, block_ids)
    if cached is not None:
        return cached, True
    request_prompt = user_prompt
    errors: list[str] = []
    for attempt in range(2):
        raw = client.complete(system_prompt, request_prompt)
        groups, errors = parse_paragraph_groups(raw, block_ids)
        if groups is not None:
            cache.put(fingerprint, block_ids, groups)
            return groups, False
        if attempt == 0:
            request_prompt = (
                user_prompt
                + "\n\n【程序校验未通过】上次输出问题："
                + "；".join(errors)
                + "。请重新只输出覆盖全部给定编号的合法 JSON，不要解释或改写译文。"
            )
    raise ParagraphMergeError(
        "段落合并模型输出校验未通过：" + ("；".join(errors) or "格式无效")
    )


def merge_paragraphs(
    document: Document,
    config: AppConfig,
    client: Any,
    *,
    layout_path: str | Path,
    cache_path: str | Path,
    stop_event: threading.Event | None = None,
    on_log: LogCallback | None = None,
    on_progress: ProgressCallback | None = None,
) -> ParagraphMergeSummary:
    """Ask the selected model for reflow-only groups, validate and apply them.

    A failed batch is never allowed to destroy the translation: it falls back
    to the original paragraph boundaries and records a visible warning.  The
    normal pipeline later stores this warning in run_summary/warnings.  Invalid
    output never enters the layout or cache.
    """

    settings = merge_api_settings(config)
    text_blocks = document.text_blocks()
    translations = {
        int(block.block_id): (block.translated if block.translated is not None else "")
        for block in text_blocks
    }
    runs = body_runs(document)
    batches = batches_for_runs(runs, config.paragraph_merge.batch_blocks)
    cache = ParagraphMergeCache(Path(cache_path))
    cache_hits = 0
    api_calls_before = int(getattr(client, "calls", 0) or 0)
    usage_before = {
        str(key): int(value)
        for key, value in (getattr(client, "usage", {}) or {}).items()
        if isinstance(value, int)
    }
    collected_groups: list[list[int]] = []
    successful_groups: dict[int, list[list[int]]] = {}
    failures_by_index: dict[int, tuple[list[int], Exception]] = {}
    warning_by_index: dict[int, str] = {}
    unsent_count = 0
    stop_reason = ""
    stop_error: Exception | None = None
    stop_scheduling = False
    cancellation: PipelineCancelled | None = None
    overlap_joins = 0
    outcomes: dict[int, str] = {}
    next_outcome = 0
    failure_run = 0
    buffered_failures = 0

    def _log(message: str, level: str = "INFO", detail: bool = False) -> None:
        if on_log is not None:
            try:
                on_log(message, level, detail)
            except Exception:  # noqa: BLE001 - logging must never break the merge
                pass

    _progress = on_progress or (lambda _current, _total, _message: None)
    total_batches = len(batches)
    workers = min(
        max(1, int(config.paragraph_merge.concurrency)),
        max(1, total_batches),
    )
    boundary_count = sum(
        1
        for previous, following in zip(batches, batches[1:])
        if previous[-1] == following[0]
    )
    _log(
        "段落合并："
        f"{settings.source}，{settings.provider}/{settings.protocol} / {settings.model}，"
        f"思考模式 {settings.reasoning_mode}，输出上限 {settings.max_output_tokens} tokens，"
        f"共 {total_batches} 批，并发 {workers}"
        + (f"（{boundary_count} 个批间锚点重叠）" if boundary_count else "")
    )

    def run_batch(
        block_ids: list[int],
    ) -> tuple[list[list[int]], bool, float]:
        batch_started = time.monotonic()
        groups, cache_hit = _group_batch(
            client, block_ids, translations, settings, cache
        )
        return groups, cache_hit, time.monotonic() - batch_started

    def evaluate_prefix() -> None:
        """Advance the serial failure rule in original batch order.

        A truncation is batch-specific (no increment and no reset), exactly as
        in the historical serial loop.  Only a contiguous prefix can advance;
        out-of-order completions wait for the missing earlier batch.
        """

        nonlocal next_outcome, failure_run, buffered_failures
        nonlocal stop_scheduling, stop_reason, stop_error
        if stop_scheduling:
            return
        while next_outcome in outcomes:
            kind = outcomes[next_outcome]
            if kind == "success":
                failure_run = 0
            elif kind == "failure":
                buffered_failures -= 1
                failure_run += 1
                if failure_run >= MAX_CONSECUTIVE_MERGE_FAILURES:
                    stop_reason = f"连续 {failure_run} 批失败"
                    stop_error = failures_by_index[next_outcome][1]
                    stop_scheduling = True
                    return
            # "truncated" neither increments nor resets failure_run.
            next_outcome += 1

    def record_outcome(index: int, kind: str) -> None:
        nonlocal buffered_failures
        if kind == "failure":
            buffered_failures += 1
        outcomes[index] = kind
        evaluate_prefix()

    def failure_gate_active() -> bool:
        # Do not outrun an unresolved failure streak: until the ordered
        # outcome prefix catches up, dispatch at most the immediate next batch
        # needed to decide whether the streak continues.  The success-only
        # path keeps the full concurrency window.
        return failure_run > 0 or buffered_failures > 0

    next_index = 0
    completed = 0
    in_flight: dict[Any, int] = {}

    def submit_next(executor: ThreadPoolExecutor) -> None:
        nonlocal next_index, cancellation, stop_scheduling
        if stop_event is not None and stop_event.is_set():
            cancellation = cancellation or PipelineCancelled("任务已停止")
            stop_scheduling = True
            return
        index = next_index
        block_ids = batches[index]
        _log(
            f"段落合并 {index + 1}/{total_batches} 批开始："
            f"block {block_ids[0]}–{block_ids[-1]}（{len(block_ids)} 块）",
            detail=True,
        )
        future = executor.submit(run_batch, block_ids)
        in_flight[future] = index
        next_index += 1

    def fill_window(executor: ThreadPoolExecutor) -> None:
        while (
            not stop_scheduling
            and len(in_flight) < workers
            and next_index < total_batches
        ):
            if failure_gate_active():
                if next_index != next_outcome:
                    break
                submit_next(executor)
                break
            submit_next(executor)

    try:
        executor = ThreadPoolExecutor(
            max_workers=workers,
            thread_name_prefix="jnt-merge",
        )
        try:
            fill_window(executor)
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                for future in done:
                    index = in_flight.pop(future)
                    block_ids = batches[index]
                    try:
                        groups, cache_hit, batch_elapsed = future.result()
                    except PipelineCancelled as exc:
                        cancellation = cancellation or exc
                        stop_scheduling = True
                        continue
                    except Exception as exc:  # noqa: BLE001 - optional pass falls back visibly
                        # Output-limit truncation is batch-specific (a long
                        # batch or long reasoning trace), not evidence that the
                        # API is down.  It still falls back and is not cached.
                        is_truncated = isinstance(exc, ResponseTruncated)
                        warning = (
                            f"段落合并第 {index + 1}/{total_batches} 批失败（"
                            f"block {block_ids[0]}–{block_ids[-1]}），"
                            f"已保留原段落：{exc}"
                        )
                        failures_by_index[index] = (block_ids, exc)
                        warning_by_index[index] = warning
                        _log(warning, "WARN")
                        fatal_kind = (
                            isinstance(exc, ApiError)
                            and not exc.retryable
                            and exc.kind in FATAL_MERGE_ERROR_KINDS
                        )
                        if fatal_kind:
                            if not stop_scheduling:
                                stop_reason = (
                                    f"API {exc.kind} 错误，继续请求没有意义"
                                )
                                stop_error = exc
                                stop_scheduling = True
                        else:
                            record_outcome(
                                index,
                                "truncated" if is_truncated else "failure",
                            )
                        completed += 1
                        _progress(
                            completed,
                            total_batches,
                            f"段落合并 {index + 1} / {total_batches} 批"
                            "（失败，保留原段落）",
                        )
                        continue
                    if cache_hit:
                        cache_hits += 1
                    else:
                        # Persist after every successful batch.  In serial
                        # mode this happens before the next request; with
                        # concurrency, already in-flight work may finish
                        # first, but no completed response is left unsaved.
                        try:
                            cache.save()
                        except OSError as exc:
                            _log(
                                "段落合并批次缓存写入失败"
                                "（本次结果仍有效）",
                                "WARN",
                            )
                            _log(
                                "段落合并批次缓存写入失败详情："
                                f"{type(exc).__name__}: {exc}",
                                detail=True,
                            )
                    successful_groups[index] = groups
                    record_outcome(index, "success")
                    _log(
                        f"段落合并 {index + 1}/{total_batches} 批完成："
                        + (
                            "缓存命中"
                            if cache_hit
                            else f"用时 {batch_elapsed:.1f} 秒"
                        ),
                        detail=True,
                    )
                    completed += 1
                    _progress(
                        completed,
                        total_batches,
                        f"段落合并 {index + 1} / {total_batches} 批"
                        + ("（缓存）" if cache_hit else ""),
                    )
                if not stop_scheduling:
                    fill_window(executor)
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
        if cancellation is not None:
            raise cancellation
        unsent_count = max(0, total_batches - next_index)
        if stop_reason and unsent_count:
            detail = f"：{stop_error}" if stop_error is not None else ""
            stop_warning = (
                f"段落合并提前停止（{stop_reason}{detail}）：其余 "
                f"{unsent_count} 批保留原段落，未再请求 API"
            )
            _log(stop_warning, "WARN")
            _progress(
                total_batches,
                total_batches,
                "段落合并提前停止，其余批次保留原段落",
            )
        for index in range(total_batches):
            block_ids = batches[index]
            groups = successful_groups.get(index)
            if groups is None:
                groups = [[block_id] for block_id in block_ids]
            if stitch_batch_groups(collected_groups, block_ids, groups):
                overlap_joins += 1
        warnings = [
            warning_by_index[index] for index in sorted(warning_by_index)
        ]
        if stop_reason and unsent_count:
            warnings.append(stop_warning)
        cache.save()
        # Headings and any other text not sent to the reflow model stay single.
        sent_ids = {block_id for batch in batches for block_id in batch}
        for block in text_blocks:
            if int(block.block_id) not in sent_ids:
                collected_groups.append([int(block.block_id)])
        collected_groups.sort(key=lambda group: group[0] if group else -1)
        normalized_groups = validate_paragraph_groups(document, collected_groups)
        apply_paragraph_groups(document, normalized_groups)
    finally:
        try:
            cache.save()
        except OSError:
            pass

    summary = _summary_for_settings(
        settings,
        source_blocks=len(text_blocks),
        paragraphs=len(normalized_groups),
    )
    summary.batches = total_batches
    summary.concurrency = workers
    summary.cache_hits = cache_hits
    summary.api_calls = max(0, int(getattr(client, "calls", 0) or 0) - api_calls_before)
    summary.failed_batches = len(failures_by_index) + unsent_count
    summary.overlap_joins = overlap_joins
    summary.warnings = warnings
    summary.usage = _usage_delta(
        usage_before, dict(getattr(client, "usage", {}) or {})
    )
    summary.layout_path = str(layout_path)
    layout_payload = {
        "schema_version": PARAGRAPH_MERGE_SCHEMA_VERSION,
        "created_at": utc_now(),
        "prompt_version": PARAGRAPH_MERGE_PROMPT_VERSION,
        "input_fingerprint": layout_input_fingerprint(document, settings),
        "settings": asdict(settings),
        "reasoning": settings.reasoning_description(),
        "groups": normalized_groups,
        "summary": summary.to_dict(),
    }
    atomic_write_json(Path(layout_path), layout_payload)
    _log(
        f"段落合并完成：{len(text_blocks)} 个文本块 → {len(normalized_groups)} 个段落，"
        f"缓存命中 {cache_hits}/{total_batches} 批，"
        f"失败回退 {summary.failed_batches} 批，"
        f"跨批锚点续接 {overlap_joins} 处"
    )
    return summary


def load_saved_layout(
    document: Document,
    config: AppConfig,
    *,
    layout_path: str | Path,
) -> ParagraphMergeSummary:
    """Reuse a previously validated layout for key-free export-only replay."""

    settings = merge_api_settings(config)
    path = Path(layout_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise ParagraphMergeError(
            "已启用段落合并，但无法读取 work/paragraph_layout.json；"
            "请先正常翻译一次（或取消启用段落合并）再导出。"
        ) from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ParagraphMergeError(
            f"work/paragraph_layout.json 无法解析：{exc}。"
            "请先正常翻译一次重新生成布局。"
        ) from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != PARAGRAPH_MERGE_SCHEMA_VERSION:
        raise ParagraphMergeError(
            "work/paragraph_layout.json 的 schema_version 不受支持；请先重新翻译生成布局。"
        )
    expected_fingerprint = layout_input_fingerprint(document, settings)
    if str(payload.get("input_fingerprint", "")) != expected_fingerprint:
        raise ParagraphMergeError(
            "work/paragraph_layout.json 与当前译文或段落合并设置不一致，"
            "无法仅导出复用；请先运行一次翻译（可加 --translate-only）重新生成布局。"
        )
    raw_groups = payload.get("groups")
    groups = validate_paragraph_groups(document, raw_groups)
    apply_paragraph_groups(document, groups)
    saved_summary = payload.get("summary")
    summary = (
        ParagraphMergeSummary.from_dict(saved_summary)
        if isinstance(saved_summary, dict)
        else _summary_for_settings(
            settings,
            source_blocks=len(document.text_blocks()),
            paragraphs=len(groups),
        )
    )
    summary.layout_path = str(path)
    summary.reused_layout = True
    summary.api_calls = 0
    summary.cache_hits = 0
    return summary
