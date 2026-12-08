"""Durable receipt before acknowledging Telegram updates or queuing LLM input."""
import json
from pathlib import Path
import sqlite3
from typing import Any


class TelegramInbox:
    def __init__(self, path: Path) -> None:
        self.db: sqlite3.Connection = sqlite3.connect(path)
        path.chmod(0o600)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS inbox (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, event_key TEXT NOT NULL,
                payload TEXT NOT NULL, accepted INTEGER NOT NULL DEFAULT 0,
                UNIQUE(source, event_key)
            );
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
        """)
        self.queued: set[int] = set()

    def add(
        self, source: str, event_key: str, payload: dict[str, Any],
        offset: int | None = None, offset_key: str = "bot_offset",
    ) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO inbox(source,event_key,payload) VALUES(?,?,?)",
                (source, event_key, json.dumps(payload, ensure_ascii=False)),
            )
            if offset is not None:
                self.db.execute("INSERT OR REPLACE INTO state VALUES(?, ?)", (offset_key, offset))

    def set_offset(self, offset: int, key: str = "bot_offset") -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES(?, ?)", (key, offset))

    def offset(self, key: str = "bot_offset") -> int:
        row: tuple[int] | None = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row[0] if row else 0

    def pending(self) -> list[tuple[int, str, dict[str, Any]]]:
        return [
            (row[0], row[1], json.loads(row[2]))
            for row in self.db.execute("SELECT id,source,payload FROM inbox WHERE accepted=0 ORDER BY id")
            if row[0] not in self.queued
        ]

    def acknowledge(self, event_id: int) -> None:
        with self.db:
            self.db.execute("UPDATE inbox SET accepted=1 WHERE id=?", (event_id,))
        self.queued.discard(event_id)

    def close(self) -> None:
        self.db.close()
