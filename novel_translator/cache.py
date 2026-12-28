"""SQLite cache for completed translation chunks."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .utils import utc_now


class TranslationCache:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path))
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS chunks (
                fingerprint TEXT PRIMARY KEY,
                model TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                blocks_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        self._connection.commit()

    def get(self, fingerprint: str) -> list[str] | None:
        entry = self.get_entry(fingerprint)
        return entry[0] if entry is not None else None

    def get_entry(
        self, fingerprint: str
    ) -> tuple[list[str], dict] | None:
        """Return cached blocks plus metadata, or None for a miss/corrupt row."""

        row = self._connection.execute(
            "SELECT blocks_json, metadata_json FROM chunks WHERE fingerprint = ?",
            (fingerprint,),
        ).fetchone()
        if not row:
            return None
        try:
            blocks = json.loads(row[0])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(blocks, list) or not all(isinstance(block, str) for block in blocks):
            return None
        try:
            metadata = json.loads(row[1])
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        return blocks, metadata

    def put(
        self,
        fingerprint: str,
        blocks: list[str],
        *,
        model: str,
        prompt_version: str,
        metadata: dict | None = None,
    ) -> None:
        self._connection.execute(
            """
            INSERT OR REPLACE INTO chunks
                (fingerprint, model, prompt_version, blocks_json, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                fingerprint,
                model,
                prompt_version,
                json.dumps(blocks, ensure_ascii=False),
                json.dumps(metadata or {}, ensure_ascii=False),
                utc_now(),
            ),
        )
        self._connection.commit()

    def close(self) -> None:
        try:
            self._connection.commit()
        finally:
            self._connection.close()

    def __enter__(self) -> "TranslationCache":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()
