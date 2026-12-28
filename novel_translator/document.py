"""Document model: interleaved translated text blocks and illustration pages."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig
from .manifest import IMAGE_KINDS, SKIP_OUTPUT_KINDS
from .ocr_engine import HORIZONTAL, OcrLine, detect_writing_mode, order_lines, split_ruby_candidates
from .text_processing import (
    PageLines,
    build_local_blocks,
    clean_page_lines,
    collect_repeated_margin_texts,
    filter_obvious_noise,
    is_terminated_text,
    merge_punctuation_fragments,
    page_text_from_lines,
    remove_margin_lines,
)


class DocumentBuildError(RuntimeError):
    pass


@dataclass
class TextBlock:
    text: str
    heading_level: int = 0
    start_page: int = 0
    end_page: int = 0
    block_id: int = -1
    translated: str | None = None
    # Presentation-only grouping assigned by the optional paragraph merge
    # pass.  Never read by translation, audit or cache fingerprints.
    paragraph_group: int | None = None

    @property
    def is_heading(self) -> bool:
        return self.heading_level > 0


@dataclass
class ImageBlock:
    page_index: int
    source_path: Path
    kind: str
    filename: str = ""


Item = TextBlock | ImageBlock


@dataclass
class Document:
    items: list[Item] = field(default_factory=list)

    def text_blocks(self) -> list[TextBlock]:
        return [item for item in self.items if isinstance(item, TextBlock)]

    def image_blocks(self) -> list[ImageBlock]:
        return [item for item in self.items if isinstance(item, ImageBlock)]

    def has_text(self) -> bool:
        return any(isinstance(item, TextBlock) and item.text.strip() for item in self.items)

    def assign_ids(self) -> None:
        for position, block in enumerate(self.text_blocks()):
            block.block_id = position

    def to_dict(self) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for item in self.items:
            if isinstance(item, TextBlock):
                items.append(
                    {
                        "type": "text",
                        "block_id": item.block_id,
                        "heading_level": item.heading_level,
                        "start_page": item.start_page,
                        "end_page": item.end_page,
                        "text": item.text,
                        "translated": item.translated,
                        "paragraph_group": item.paragraph_group,
                    }
                )
            else:
                items.append(
                    {
                        "type": "image",
                        "page_index": item.page_index,
                        "source_path": str(item.source_path),
                        "kind": item.kind,
                    }
                )
        return {"items": items}


@dataclass
class DocumentBuildResult:
    document: Document
    page_texts: dict[int, str]
    ruby_rows: list[dict[str, Any]]
    correction_rows: list[dict[str, Any]]
    margin_rows: list[dict[str, Any]]
    noise_rows: list[dict[str, Any]]


def _join_across_pages(previous: str, following: str, mode: str) -> str:
    if not previous:
        return following
    if not following:
        return previous
    if (
        mode == HORIZONTAL
        and previous[-1].isascii()
        and previous[-1].isalnum()
        and following[0].isascii()
        and following[0].isalnum()
    ):
        return previous + " " + following
    return previous + following


def build_document(
    manifest: dict[str, Any],
    raw_lines_by_page: dict[int, list[OcrLine]],
    config: AppConfig,
) -> DocumentBuildResult:
    """Build the reading-order document from final OCR lines.

    Page kinds from the manifest decide whether a page contributes an image or
    translated text. Paragraphs that end mid-sentence are merged across page
    boundaries; illustration and skipped pages act as hard separators.
    """

    document = Document()
    page_texts: dict[int, str] = {}
    ruby_rows: list[dict[str, Any]] = []
    correction_rows: list[dict[str, Any]] = []
    margin_rows: list[dict[str, Any]] = []
    noise_rows: list[dict[str, Any]] = []

    pages = sorted(manifest.get("pages", []), key=lambda item: int(item["index"]))
    repeated_margin_texts = collect_repeated_margin_texts(raw_lines_by_page, pages)
    for page in pages:
        index = int(page["index"])
        kind = str(page.get("kind", "unknown"))
        filename = str(page.get("filename", ""))

        if page.get("export_status") == "failed":
            # A failed page is listed in failed_pages.csv and warnings. It is
            # never silently treated as an empty body page or an illustration.
            continue
        if kind in IMAGE_KINDS:
            source_path = Path(manifest.get("input_dir", "")) / filename
            document.items.append(
                ImageBlock(
                    page_index=index,
                    source_path=source_path,
                    kind=kind,
                    filename=filename,
                )
            )
            continue
        if kind in SKIP_OUTPUT_KINDS:
            continue
        if kind != "body":
            raise DocumentBuildError(f"第 {index} 页类型尚未确定：{kind}")

        raw_lines = raw_lines_by_page.get(index)
        if raw_lines is None:
            raise DocumentBuildError(f"第 {index} 页缺少 OCR 结果")
        if not raw_lines:
            continue
        raw_lines, dropped_noise = filter_obvious_noise(raw_lines)
        for row in dropped_noise:
            row["page"] = index
            row["filename"] = filename
            noise_rows.append(row)
        if not raw_lines:
            continue
        mode = detect_writing_mode(raw_lines)
        text_lines = raw_lines
        if config.ocr.strip_ruby:
            text_lines, page_ruby_rows = split_ruby_candidates(
                raw_lines, config.ocr.ruby_width_ratio, mode=mode
            )
            for row in page_ruby_rows:
                row["page"] = f"{index:04d}"
                row["file"] = filename
                ruby_rows.append(row)
        page_lines = PageLines(
            index=index,
            filename=filename,
            lines=text_lines,
            mode=mode,
            width=page.get("width"),
            height=page.get("height"),
        )
        page_lines, removed_margin = remove_margin_lines(
            page_lines, page, repeated_margin_texts
        )
        margin_rows.extend(removed_margin)
        if not page_lines.lines:
            continue
        ordered_lines = order_lines(page_lines.lines, mode)
        page_lines = PageLines(
            index=index,
            filename=filename,
            lines=ordered_lines,
            mode=mode,
            width=page.get("width"),
            height=page.get("height"),
        )
        page_lines, corrections = clean_page_lines(page_lines)
        correction_rows.extend(corrections)
        page_lines = PageLines(
            index=index,
            filename=filename,
            lines=merge_punctuation_fragments(page_lines.lines),
            mode=mode,
            width=page.get("width"),
            height=page.get("height"),
        )
        page_texts[index] = page_text_from_lines(page_lines)
        local_blocks = build_local_blocks(page_lines)
        if not local_blocks:
            continue

        pending_blocks = list(local_blocks)
        last_item = document.items[-1] if document.items else None
        if (
            isinstance(last_item, TextBlock)
            and not last_item.is_heading
            and last_item.end_page == index - 1
            and pending_blocks
            and not pending_blocks[0].explicit_start
            and not pending_blocks[0].heading_level
            and not is_terminated_text(last_item.text)
            and not last_item.text.endswith(("。", "！", "？", "」", "』"))
        ):
            first = pending_blocks.pop(0)
            last_item.text = _join_across_pages(last_item.text, first.text, mode)
            last_item.end_page = index

        for block in pending_blocks:
            document.items.append(
                TextBlock(
                    text=block.text,
                    heading_level=block.heading_level,
                    start_page=index,
                    end_page=index,
                )
            )

    document.assign_ids()
    return DocumentBuildResult(
        document=document,
        page_texts=page_texts,
        ruby_rows=ruby_rows,
        correction_rows=correction_rows,
        margin_rows=margin_rows,
        noise_rows=noise_rows,
    )


def render_markdown(
    document: Document,
    *,
    translated: bool,
    image_links: dict[int, str] | None = None,
) -> str:
    """Render the document to Markdown. Images are inserted where they occur."""

    image_links = image_links or {}
    parts: list[str] = []
    last_text_index: int | None = None
    last_group: int | None = None
    for item in document.items:
        if isinstance(item, TextBlock):
            if translated:
                if item.translated is None:
                    raise ValueError(f"文本块 {item.block_id} 尚未翻译")
                text = item.translated.strip()
            else:
                text = item.text.strip()
            if not text:
                continue
            if item.heading_level > 0:
                parts.append("#" * item.heading_level + " " + text)
                last_text_index = None
                last_group = None
            else:
                group = item.paragraph_group if translated else None
                if (
                    group is not None
                    and last_text_index is not None
                    and last_group == group
                ):
                    separator = (
                        " "
                        if parts[last_text_index][-1:].isascii()
                        and parts[last_text_index][-1:].isalnum()
                        and text[:1].isascii()
                        and text[:1].isalnum()
                        else ""
                    )
                    parts[last_text_index] += separator + text
                else:
                    parts.append(text)
                    last_text_index = len(parts) - 1
                    last_group = group
        else:
            link = image_links.get(item.page_index)
            if not link:
                raise ValueError(f"图片页 {item.page_index} 缺少资源链接")
            if item.kind == "cover":
                alt = "封面"
            else:
                alt = f"插图（第 {item.page_index} 页）"
            parts.append(f"![{alt}]({link})")
            last_text_index = None
            last_group = None
    if not parts:
        return ""
    return "\n\n".join(parts).rstrip() + "\n"
