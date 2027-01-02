"""Shared test fixtures: synthetic pages, OCR lines and fake clients."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from PIL import Image, ImageDraw

from novel_translator.audit import parse_marked_blocks
from novel_translator.config import AppConfig
from novel_translator.ocr_engine import OcrLine

TRANSLATION_FILLER = "这是用于验证翻译流程的中文测试译文，内容与原文长度大致对应。"


def log_collector(target: list[str]):
    """Adapter for pipeline/module log callbacks of any supported arity."""

    def _collect(message: str, level: str = "INFO", detail: bool = False) -> None:
        target.append(message)

    return _collect


def make_vertical_lines(
    paragraphs: list[list[str]],
    *,
    start_x: int = 1050,
    step_x: int = 50,
    top: int = 140,
    indent: int = 40,
    width: int = 42,
    full_height: int = 640,
    score: float = 0.95,
) -> list[OcrLine]:
    lines: list[OcrLine] = []
    x = start_x
    for paragraph in paragraphs:
        for column_index, text in enumerate(paragraph):
            y = top + (indent if column_index == 0 else 0)
            if column_index < len(paragraph) - 1:
                height = full_height
            else:
                height = min(round(full_height * 0.85), max(80, len(text) * 40))
            lines.append(
                OcrLine(
                    text=text,
                    score=score,
                    points=[
                        (float(x), float(y)),
                        (float(x + width), float(y)),
                        (float(x + width), float(y + height)),
                        (float(x), float(y + height)),
                    ],
                )
            )
            x -= step_x
    return lines


def make_line(
    text: str,
    *,
    x: float,
    y: float,
    width: float = 44.0,
    height: float = 200.0,
    score: float = 0.95,
) -> OcrLine:
    return OcrLine(
        text=text,
        score=score,
        points=[
            (x, y),
            (x + width, y),
            (x + width, y + height),
            (x, y + height),
        ],
    )


def make_book_images(folder: Path) -> list[Path]:
    """Create four simple synthetic pages: cover, body, illustration, body."""

    folder.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []

    cover = Image.new("RGB", (1200, 1700), (42, 70, 116))
    draw = ImageDraw.Draw(cover)
    draw.rectangle([150, 350, 1050, 1350], fill=(224, 195, 130))
    draw.ellipse([380, 520, 820, 960], fill=(247, 238, 214))
    cover_path = folder / "001.jpg"
    cover.save(cover_path, quality=92)
    paths.append(cover_path)

    for name in ("002.jpg", "004.jpg"):
        body = Image.new("RGB", (1200, 1700), (252, 251, 247))
        draw = ImageDraw.Draw(body)
        # Sparse faint marks keep the visual ink ratio low.
        for y in range(120, 1500, 140):
            draw.line([(120, y), (1080, y)], fill=(243, 241, 233), width=2)
        body_path = folder / name
        body.save(body_path, quality=92)
        paths.append(body_path)

    illustration = Image.new("RGB", (1200, 1700), (245, 232, 205))
    draw = ImageDraw.Draw(illustration)
    draw.ellipse([160, 120, 1040, 1000], fill=(247, 198, 142))
    draw.rectangle([280, 700, 920, 1580], fill=(36, 58, 100))
    draw.ellipse([440, 470, 760, 790], fill=(249, 233, 214))
    draw.ellipse([505, 590, 565, 650], fill=(45, 65, 110))
    draw.ellipse([635, 590, 695, 650], fill=(45, 65, 110))
    draw.polygon([(120, 1600), (600, 900), (1080, 1600)], fill=(66, 86, 130))
    illustration_path = folder / "003.jpg"
    illustration.save(illustration_path, quality=92)
    # Keep natural filename order: 001, 002, 003, 004.
    paths.insert(2, illustration_path)
    return paths


def page_lines_for_book() -> dict[str, list[OcrLine]]:
    page_two = make_vertical_lines(
        [
            ["彼女は窓の外を見つめていた。", "雨はまだ降り続いている。"],
            ["「今日はどこにも行けないね」と", "彼は静かに言った。"],
        ]
    )
    page_four = make_vertical_lines(
        [
            ["その声はどこか懐かしかった。", "少年は一度だけ深呼吸をしてから答えた。"],
            ["「行こう」と彼女は言った。", "二人は傘を手に取って扉を開けた。"],
        ]
    )
    return {
        "001.jpg": [],
        "002.jpg": page_two,
        "003.jpg": [],
        "004.jpg": page_four,
    }


class FakeOcrEngine:
    def __init__(self, pages: dict[str, list[OcrLine]]) -> None:
        self.pages = pages
        self.calls: list[str] = []
        self.closed = False

    def recognize(self, image_path: Path) -> list[OcrLine]:
        name = Path(image_path).name
        self.calls.append(name)
        if name in self.pages:
            return list(self.pages[name])
        return []

    def close(self) -> None:
        self.closed = True


def source_blocks_from_prompt(user_prompt: str) -> list[str]:
    section = user_prompt.split("【待翻译内容】\n", 1)[1].split("\n\n现在开始翻译：", 1)[0]
    count = len(re.findall(r"\[BLK:\d+\]", section))
    blocks, errors = parse_marked_blocks(section, count)
    if blocks is None:
        raise AssertionError(f"Could not parse fake source blocks: {errors}")
    return blocks


def fake_translation_for_blocks(blocks: list[str]) -> str:
    translated = []
    for block in blocks:
        length = max(4, int(len(block) * 0.7))
        translated.append((TRANSLATION_FILLER * (length // len(TRANSLATION_FILLER) + 1))[:length])
    return "\n".join(f"[BLK:{index}]\n{text}" for index, text in enumerate(translated))


class FakeTranslationClient:
    model_name = "deepseek-flash"
    base_url = "https://api.deepseek.com"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls = 0
        self.usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        self.closed = False
        self.history_calls: list[list[dict[str, str]]] = []

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        with self._lock:
            self.calls += 1
            self.history_calls.append(list(history or []))
            self.usage["prompt_tokens"] += 100
            self.usage["completion_tokens"] += 100
            self.usage["total_tokens"] += 200
        blocks = source_blocks_from_prompt(user_prompt)
        return fake_translation_for_blocks(blocks)

    def close(self) -> None:
        self.closed = True


def default_test_config() -> AppConfig:
    config = AppConfig()
    # Keep the offline test suite independent of the local NDLOCR+48px venv:
    # pipeline tests inject a fake engine through ``ocr_engine_factory``.
    config.ocr.strict_gate = False
    config.api.model = "deepseek-flash"
    # Pipeline tests unrelated to the parse-stage glossary use fake clients
    # that only implement translation prompts.  Glossary-stage tests opt in
    # explicitly with a dedicated fake.
    config.glossary_generation.enabled = False
    return config
