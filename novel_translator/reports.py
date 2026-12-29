"""CSV/Markdown quality reports for OCR and translation."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, Iterable

from .audit import FLAG_LABELS
from .config import AppConfig
from .translator import TranslationSummary
from .utils import atomic_write_json, atomic_write_text, utc_now


def write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> Path:
    path = Path(path)
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({field: row.get(field, "") for field in fields})
    atomic_write_text(path, buffer.getvalue(), encoding="utf-8-sig")
    return path


RETRY_FIELDS = [
    "page",
    "file",
    "reasons",
    "reference_chars",
    "baseline_confidence",
    "baseline_chars",
    "chosen_variant",
    "final_confidence",
    "final_chars",
    "char_gain",
    "status",
    "decision",
    "review_note",
    "attempts",
]
RUBY_FIELDS = [
    "page",
    "file",
    "text",
    "score",
    "x1",
    "y1",
    "x2",
    "y2",
    "width",
    "height",
    "near_x_distance",
    "near_text",
    "reason",
]
CORRECTION_FIELDS = ["page", "filename", "line", "type", "before", "after", "note"]
MARGIN_FIELDS = ["page", "filename", "text", "reason"]
NOISE_FIELDS = ["page", "filename", "text", "score"]
FAILED_PAGE_FIELDS = ["page", "filename", "stage", "reason", "retryable"]


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    path = Path(path)
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    except OSError as exc:
        raise OSError(
            f"无法读取 CSV 文件（可能被其他程序占用）：{path}：{exc}"
        ) from exc


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def write_ocr_quality_report(path: Path, manifest: dict[str, Any], config: AppConfig) -> Path:
    pages = manifest.get("pages", [])
    total = len(pages)
    kinds: dict[str, int] = {}
    for page in pages:
        kinds[str(page.get("kind", "unknown"))] = kinds.get(str(page.get("kind", "unknown")), 0) + 1
    low_conf = [
        page
        for page in pages
        if isinstance(page.get("mean_confidence"), (int, float))
        and page["mean_confidence"] < config.ocr.confidence_threshold
    ]
    blocking = [page for page in pages if page.get("ocr_retry_status") == "blocking_review"]
    length_review = [page for page in pages if page.get("ocr_retry_status") == "length_review"]
    short_pages = [page for page in pages if page.get("ocr_retry_status") == "short_page"]
    line_flagged = [page for page in pages if page.get("suspicious_lines")]
    accepted = [page for page in pages if page.get("ocr_retry_status") == "accepted"]
    errors = [page for page in pages if page.get("ocr_status") == "error"]
    lines = [
        "# OCR 质量报告",
        "",
        f"- 生成时间：{utc_now()}",
        f"- 图片总数：{total}",
        "- 页面类型：" + "，".join(f"{key} {value}" for key, value in sorted(kinds.items())),
        f"- 正文页：{sum(page.get('kind') == 'body' for page in pages)}",
        f"- 封面/插图页：{sum(page.get('kind') in {'cover', 'illustration'} for page in pages)}",
        f"- 跳过页（目录/版权/空白）：{sum(page.get('kind') in {'toc', 'copyright', 'blank'} for page in pages)}",
        f"- 置信度阈值：{config.ocr.confidence_threshold:.2f}",
        f"- 低于阈值页数：{len(low_conf)}",
        f"- 待人工复核页数（blocking_review）：{len(blocking)}",
        f"- 字数异常提示页数（length_review）：{len(length_review)}",
        f"- 高置信度短页提示页数（short_page）：{len(short_pages)}",
        f"- 含行级提示的页数（低置信行/装饰行）：{len(line_flagged)}",
        f"- 已人工接受页数（accepted）：{len(accepted)}",
        f"- 识别失败页数：{len(errors)}",
        "- 低质量页处理：仅标记人工复核（2.0.0 已移除自动增强重识别）",
        f"- 严格质量检查：{'开启' if config.ocr.strict_gate else '关闭'}",
        "",
        "## 待人工复核页面",
        "",
    ]
    if blocking:
        for page in blocking:
            reasons = "；".join(page.get("retry_blocking_reasons") or [])
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"置信度 {_fmt(page.get('mean_confidence'))}，{reasons or '首次低置信度需确认'}"
            )
        lines.extend(
            [
                "",
                "可以将 `ocr_retry.csv` 中对应行的 `decision` 改为 `accept` 后重新运行，"
                "或关闭“严格质量检查”继续翻译。",
            ]
        )
    else:
        lines.append("- 无")
    lines.extend(["", "## 低置信度页面", ""])
    if low_conf:
        for page in low_conf:
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"confidence={_fmt(page.get('mean_confidence'))}，type={page.get('kind')}"
            )
    else:
        lines.append("- 无")
    lines.extend(["", "## 字数异常提示页面", ""])
    if length_review:
        for page in length_review:
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"chars={page.get('char_count')}，{'; '.join(page.get('retry_blocking_reasons') or [])}"
            )
    else:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 高置信度短页提示（不阻断）",
            "",
            "这些页面相对邻近正文页字数偏少，但平均置信度和文本合理性正常，"
            "通常是章节/卷尾边界；可按需抽查原图。",
            "",
        ]
    )
    if short_pages:
        for page in short_pages:
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"chars={page.get('char_count')}，"
                f"confidence={_fmt(page.get('mean_confidence'))}，"
                f"plausibility={_fmt(page.get('text_plausibility'))}，"
                f"{'; '.join(page.get('retry_blocking_reasons') or [])}"
            )
    else:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 行级提示（仅报告）",
            "",
            "低置信行与装饰/符号行只是复核线索，不等于识别错误，"
            "不会自动删除或触发重识别。",
            "",
        ]
    )
    if line_flagged:
        for page in line_flagged:
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"最低行置信 {_fmt(page.get('line_min_confidence'))}，"
                f"低置信行 {page.get('low_confidence_line_count', 0)}，"
                f"装饰行 {page.get('decoration_line_count', 0)}"
            )
            for item in page.get("suspicious_lines") or []:
                flags = "、".join(str(flag) for flag in item.get("flags") or [])
                lines.append(
                    f"  - 行 {item.get('line', '?')}：`{item.get('text', '')}`"
                    f"（score={_fmt(item.get('score'))}；{flags}）"
                )
    else:
        lines.append("- 无")
    lines.extend(["", "## 识别失败页面", ""])
    if errors:
        for page in errors:
            lines.append(
                f"- 第 {int(page['index']):04d} 页 `{page.get('filename', '')}`："
                f"{page.get('ocr_error', '')}"
            )
    else:
        lines.append("- 无")
    lines.extend(
        [
            "",
            "## 处理说明",
            "",
            "- OCR 模型：NDLOCR-Lite 2.0.0 检测/版面 + 48px AR 识别（ndlocr48）。",
            "- 读序优先使用 NDLOCR-Lite 返回的原始行顺序；仅当缓存缺少顺序信息时才用本地 XY-cut/重叠聚类回退（竖排从右到左、横排从上到下）。",
            "- 振假名只剥离同时满足纯假名、局部尺寸更小、位于竖排正文右侧/横排正文上方且与正文重叠的候选，并记录在 `ruby_candidates.csv`；证据不足的保留在正文。",
            "- 质量信号分为置信度（页均值与行级）、文本合理性、页面长度三组；行级最低置信/装饰行只是弱提示，不自动删除或重识别。",
            "- 低置信度页只标记为待人工复核；相对邻页字数偏少且置信度/合理性异常的正文页标为 `length_review`，高置信度短页标为 `short_page` 提示。",
            "- 页眉、页脚、页码等边缘文字在进入段落前会被移除并记录在 `margin_lines.csv`。",
        ]
    )
    atomic_write_text(Path(path), "\n".join(lines) + "\n")
    return Path(path)


def write_translation_reports(
    report_dir: Path,
    summary: TranslationSummary,
) -> tuple[Path, Path]:
    report_dir = Path(report_dir)
    rows = []
    for row in summary.rows:
        rows.append(
            {
                "chunk": row.index,
                "block_start": row.block_start,
                "block_end": row.block_end,
                "status": row.status,
                "flags": ";".join(row.flags),
                "source_chars": row.source_chars,
                "translation_chars": row.translation_chars,
                "length_ratio": row.length_ratio,
                "kana_count": row.kana_count,
                "copied_source_lines": row.copied_source_lines,
                "cache_hit": "yes" if row.cache_hit else "no",
                "model": row.model,
                "provider": row.provider,
                "protocol": row.protocol,
                "prompt_version": row.prompt_version,
                "prompt_hash": row.prompt_hash,
                "prompt_source": row.prompt_source,
                "style_notes_hash": row.style_notes_hash,
                "reasoning_mode": row.reasoning_mode,
                "reasoning_budget_tokens": row.reasoning_budget_tokens,
                "reasoning_effective": row.reasoning_effective,
                "context_paragraphs": row.context_paragraphs,
                "consistency_repaired": row.consistency_repaired,
                "consistency_unresolved": "；".join(
                    row.consistency_unresolved
                ),
            }
        )
    csv_path = write_csv(
        report_dir / "translation_audit.csv",
        [
            "chunk",
            "block_start",
            "block_end",
            "status",
            "flags",
            "source_chars",
            "translation_chars",
            "length_ratio",
            "kana_count",
            "copied_source_lines",
            "cache_hit",
            "model",
            "provider",
            "protocol",
            "prompt_version",
            "prompt_hash",
            "prompt_source",
            "style_notes_hash",
            "reasoning_mode",
            "reasoning_budget_tokens",
            "reasoning_effective",
            "context_paragraphs",
            "consistency_repaired",
            "consistency_unresolved",
        ],
        rows,
    )
    usage = summary.usage or {}
    lines = [
        "# 翻译校验报告",
        "",
        f"- 生成时间：{utc_now()}",
        f"- 模型：`{summary.model}`",
        f"- API 供应商：`{summary.provider or '-'}`",
        f"- API 协议：`{summary.protocol or '-'}`",
        f"- 提示词版本：`{summary.prompt_version}`",
        f"- 提示词内容哈希：`{summary.prompt_hash or '-'}`",
        f"- 提示词模板来源：`{summary.prompt_source or '-'}`",
        f"- 翻译说明/语气表哈希：`{summary.style_notes_hash or '-'}`",
        f"- 思考模式：`{summary.reasoning_mode or 'auto'}`"
        f"（实际：`{summary.reasoning_effective or 'auto'}`；"
        f"显式预算：{summary.reasoning_budget_tokens or '未设置'}）",
        f"- 上下文：前后各最多 {summary.context_paragraphs} 个原文段落（只读，不翻译）",
        f"- 段落总数：{summary.total_blocks}",
        f"- 已翻译段落：{summary.translated_blocks}",
        f"- 翻译分块数：{summary.chunks}",
        f"- 翻译并发数：{summary.concurrency or 1}",
        f"- 应用译文缓存命中分块（复用已有 SQLite 译文、未发起请求）：{summary.cache_hits}",
        f"- 一致性定向修正段落：{summary.consistency_repaired}",
        f"- 一致性待复核项：{len(summary.consistency_unresolved)}",
        f"- API 调用次数：{summary.api_calls}",
        f"- 输入 token：{usage.get('prompt_tokens', 0)}",
        f"- 输出 token：{usage.get('completion_tokens', 0)}",
        f"- 总 token：{usage.get('total_tokens', 0)}",
        *(
            [
                f"- 供应商提示词前缀缓存命中 tokens：{int(usage.get('prompt_cache_hit_tokens', 0) or 0)}"
                "（API 自动前缀缓存，不是应用译文缓存；不会跳过本应用的翻译请求）"
            ]
            if int(usage.get("prompt_cache_hit_tokens", 0) or 0) > 0
            else []
        ),
        "",
        "## 分段结果",
        "",
        "| 分块 | 段落范围 | 状态 | 长度比 | 假名数 | 缓存 | 告警 |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in summary.rows:
        flag_text = "、".join(FLAG_LABELS.get(flag, flag) for flag in row.flags) or "-"
        lines.append(
            f"| {row.index} | {row.block_start}–{row.block_end} | {row.status} | "
            f"{row.length_ratio} | {row.kana_count} | {'是' if row.cache_hit else '否'} | {flag_text} |"
        )
    lines.extend(
        [
            "",
            "## 校验项",
            "",
            "- 块标记完整性：`[BLK:n]` 必须完整、顺序正确，且与段数一致。",
            "- 日文假名残留：过多假名会被判定为未翻译完全。",
            "- 原文复制：检测译文是否直接复制了源文段落。",
            "- 长度比例：译文与源文有效字数比例应在合理区间。",
            "- 模型说明：检测“以下是翻译”“如需调整”等多余文字。",
            "- 术语/残留一致性：按块检查未落实的术语、假名残留与异常英文，"
            "仅定向重译问题块；无法消除时保留原译文并列入待复核。",
        ]
    )
    if summary.consistency_unresolved:
        lines.extend(["", "## 一致性待复核项", ""])
        lines.extend(f"- {message}" for message in summary.consistency_unresolved)
    md_path = Path(report_dir) / "translation_audit.md"
    atomic_write_text(md_path, "\n".join(lines) + "\n")
    return csv_path, md_path


def write_run_summary(path: Path, summary: dict[str, Any]) -> None:
    atomic_write_json(Path(path), summary)
