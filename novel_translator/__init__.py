"""Japanese light-novel image translator.

The package turns a folder of scanned Japanese novel pages into:

* local NDLOCR-Lite detection/layout + 48px recognition raw text and reports;
* a cleaned, paragraph-reconstructed Japanese document;
* a DeepSeek translation cached per chunk;
* Markdown books with illustrations inserted in their original order.
"""

from __future__ import annotations

from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parent.parent / "version"
try:
    __version__ = _VERSION_FILE.read_text(encoding="utf-8").strip() or "1.0.0"
except OSError:
    __version__ = "1.0.0"

__all__ = ["__version__"]
