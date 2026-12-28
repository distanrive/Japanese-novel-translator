"""Small shared helpers: atomic writes, JSON, timestamps and safe file names."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp for manifests and reports."""

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write text atomically using a temp file in the same directory."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(text)
        last_error: PermissionError | None = None
        # On Windows, antivirus/indexers can briefly open a just-written temp
        # file. os.replace then fails with WinError 5/32 even though the target
        # is writable. A short bounded retry avoids spurious pipeline failures
        # without masking a genuinely read-only destination.
        for attempt in range(6):
            try:
                os.replace(tmp_name, path)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                if attempt < 5:
                    time.sleep(0.02 * (attempt + 1))
        if last_error is not None:
            raise last_error
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    """Read JSON, returning ``default`` when the file is missing or invalid."""

    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def natural_key(value: str) -> list[tuple[int, Any]]:
    """Sort key that compares embedded integers numerically and stably."""

    pieces = re.split(r"([0-9]+)", unicodedata.normalize("NFKC", value).casefold())
    return [(0, int(piece)) if piece.isdigit() else (1, piece) for piece in pieces if piece]


def safe_stem(name: str, *, fallback: str = "book", max_length: int = 80) -> str:
    """Make a filename/asset-directory friendly stem without spaces or quotes.

    CJK characters are intentionally kept so Japanese/Chinese folder names
    remain readable; punctuation that is awkward in Markdown links (spaces,
    parentheses, brackets) becomes underscore.
    """

    normalized = unicodedata.normalize("NFC", name).strip()
    cleaned = re.sub(r"[^\w\u3040-\u30ff\u3400-\u9fff-]+", "_", normalized, flags=re.UNICODE)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.-")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip("_.-") or fallback
    return cleaned
