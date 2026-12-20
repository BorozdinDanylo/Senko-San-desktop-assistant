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
            CREATE INDEX IF NOT EXISTS pending_events ON inbox(id) WHERE accepted=0;
            CREATE TABLE IF NOT EXISTS actions (
                source TEXT, owner INTEGER, chat INTEGER, message INTEGER, kind TEXT, result TEXT,
                PRIMARY KEY(source,owner,chat,message,kind)
            );
            CREATE TABLE IF NOT EXISTS notices (
                id INTEGER PRIMARY KEY, owner INTEGER NOT NULL, bot TEXT NOT NULL,
                body TEXT NOT NULL, channel INTEGER, post INTEGER, stored INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS pending_notices ON notices(owner, bot) WHERE stored=0;
            CREATE TABLE IF NOT EXISTS notice_parts (
                owner INTEGER, bot TEXT, message INTEGER, notice INTEGER,
                PRIMARY KEY(owner, bot, message)
            );
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
        """)
        self.queued: set[int] = set()

    def add(
        self,
        source: str,
        event_key: str,
        payload: dict[str, Any],
        offset: int | None = None,
        offset_key: str = "bot_offset",
    ) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO inbox(source,event_key,payload) VALUES(?,?,?)",
                (source, event_key, json.dumps(payload, ensure_ascii=False)),
            )
            if offset is not None:
                self.db.execute("INSERT OR REPLACE INTO state VALUES(?, ?)", (offset_key, offset))

    def seen(self, key: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM inbox WHERE source='account' AND event_key=?", (key,)
            ).fetchone()
            is not None
        )

    def discard(self, key: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO inbox(source,event_key,payload,accepted) VALUES('account',?,'{}',1)",
                (key,),
            )

    def set_offset(self, offset: int, key: str = "bot_offset") -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES(?, ?)", (key, offset))

    def offset(self, key: str = "bot_offset") -> int:
        row: tuple[int] | None = self.db.execute(
            "SELECT value FROM state WHERE key=?", (key,)
        ).fetchone()
        return row[0] if row else 0

    def pending(self) -> list[tuple[int, str, dict[str, Any]]]:
        return [
            (row[0], row[1], json.loads(row[2]))
            for row in self.db.execute(
                "SELECT id,source,payload FROM inbox WHERE accepted=0 ORDER BY id"
            )
            if row[0] not in self.queued
        ]

    def acknowledge(self, event_id: int, status: int = 1) -> None:
        with self.db:
            self.db.execute("UPDATE inbox SET accepted=? WHERE id=?", (status, event_id))
        self.queued.discard(event_id)

    def acknowledge_batch(self, ids: list[int], status: int) -> None:
        with self.db:
            self.db.executemany(
                "UPDATE inbox SET accepted=? WHERE id=?", [(status, key) for key in ids]
            )
        self.queued.difference_update(ids)

    def mark_viewed(self, owner: int, chat: int, boundary: int) -> None:
        with self.db:
            self.db.execute(
                """
                UPDATE inbox SET accepted=1 WHERE source='account' AND accepted=0
                AND json_extract(payload,'$.owner_id')=? AND json_extract(payload,'$.chat_id')=?
                AND json_extract(payload,'$.chat_type')!='channel' AND json_extract(payload,'$.message_id')<=?
            """,
                (owner, chat, boundary),
            )

    def close(self) -> None:
        self.db.close()

    def claim(self, rows: list[dict[str, Any]], kind: str) -> bool:
        """Reserve before sending. Ambiguous outcomes require reconciliation, never blind replay."""
        if not rows:
            return False
        try:
            with self.db:
                self.db.executemany(
                    "INSERT INTO actions VALUES('account',?,?,?,?,NULL)",
                    [(row["owner_id"], row["chat_id"], row["message_id"], kind) for row in rows],
                )
        except sqlite3.IntegrityError:
            # Roll the whole batch back. A collision must not reserve the
            # remaining fresh messages for a delivery that will never happen.
            return False
        return True

    def confirm(
        self,
        rows: list[dict[str, Any]],
        kind: str,
        result: object,
        *,
        notice: str | None = None,
        bot: str = "",
    ) -> None:
        with self.db:
            self.db.executemany(
                "UPDATE actions SET result=? WHERE source='account' AND owner=? AND chat=? AND message=? AND kind=?",
                [
                    (str(result), row["owner_id"], row["chat_id"], row["message_id"], kind)
                    for row in rows
                ],
            )

            if notice is None:
                return

            first: dict[str, Any] = rows[0]
            owner: int = first["owner_id"]
            channel: bool = first.get("chat_type") == "channel"
            cursor: sqlite3.Cursor = self.db.execute(
                "INSERT INTO notices(owner,bot,body,channel,post) VALUES(?,?,?,?,?)",
                (
                    owner,
                    bot,
                    notice,
                    first["chat_id"] if channel else None,
                    first["message_id"] if channel else None,
                ),
            )
            if isinstance(result, list):
                self.db.executemany(
                    "INSERT INTO notice_parts VALUES(?,?,?,?)",
                    [(owner, bot, part, cursor.lastrowid) for part in result],
                )

    def pending_notices(self, owner: int, bot: str) -> list[tuple[int, str]]:
        return self.db.execute(
            "SELECT id,body FROM notices WHERE owner=? AND bot=? AND stored=0 ORDER BY id",
            (owner, bot),
        ).fetchall()

    def mark_stored(self, notice: int) -> None:
        with self.db:
            self.db.execute("UPDATE notices SET stored=1 WHERE id=?", (notice,))

    def reply_notice(self, owner: int, bot: str, message: int) -> int | None:
        row: tuple[int] | None = self.db.execute(
            "SELECT notice FROM notice_parts WHERE owner=? AND bot=? AND message=?",
            (owner, bot, message),
        ).fetchone()
        return row[0] if row else None

    def notice_post(self, owner: int, bot: str, notice: int) -> dict[str, Any] | None:
        row: tuple[int, int] | None = self.db.execute(
            "SELECT channel,post FROM notices WHERE owner=? AND bot=? "
            "AND id=? AND channel IS NOT NULL",
            (owner, bot, notice),
        ).fetchone()
        if not row:
            return None
        return self.account_row(f"{owner}:{row[0]}:{row[1]}")

    def account_row(self, key: str) -> dict[str, Any] | None:
        row: tuple[str] | None = self.db.execute(
            "SELECT payload FROM inbox WHERE source='account' AND event_key=?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def outcome(self, row: dict[str, Any], kind: str) -> tuple[str | None] | None:
        return self.db.execute(
            "SELECT result FROM actions WHERE source='account' AND owner=? AND chat=? AND message=? AND kind=?",
            (row["owner_id"], row["chat_id"], row["message_id"], kind),
        ).fetchone()
