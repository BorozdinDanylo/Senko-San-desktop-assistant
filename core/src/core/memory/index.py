# Індекс розбиває документи на фрагменти й шукає близькі за змістом
# записи.

"""Incremental SQLite memory index with locally computed semantic vectors."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import json
import math
import logging
from pathlib import Path
import re
import sqlite3

from core.markdown import MarkdownHeading, markdown_headings


type Embed = Callable[[Sequence[str]], list[list[float]]]


@dataclass(frozen=True)
class Block:
    heading: str
    identifier: str
    start: int
    end: int
    text: str


def split_markdown(text: str, max_chars: int = 480) -> list[Block]:
    """Split at headings and bounded line ranges; keep every source line addressable."""
    lines: list[str] = text.splitlines()
    headings: list[MarkdownHeading] = markdown_headings(text)
    result: list[Block] = []
    boundaries: list[tuple[int, str, str]] = []
    if not headings or headings[0].start_line > 1:
        boundaries.append((0, "[preamble]", "preamble:1"))
    boundaries.extend(
        (heading.start_line - 1, " / ".join(heading.path), heading.identifier)
        for heading in headings
    )
    position: int

    for position, (start, heading, identifier) in enumerate(boundaries):
        end: int = (
            boundaries[position + 1][0]
            if position + 1 < len(boundaries)
            else len(lines)
        )
        chunk_start: int = start
        while chunk_start < end:
            chunk_end: int = chunk_start
            size: int = 0
            while chunk_end < end and (
                size < max_chars or chunk_end == chunk_start
            ):
                size += len(lines[chunk_end]) + 1
                chunk_end += 1

            content: str = "\n".join(lines[chunk_start:chunk_end])
            offset: int
            for offset in range(0, max(1, len(content)), max_chars):
                part: str = content[offset : offset + max_chars]
                if part.strip():
                    result.append(
                        Block(
                            heading,
                            identifier,
                            chunk_start + 1,
                            chunk_end,
                            part,
                        )
                    )

            chunk_start = chunk_end

    return result


def normalize(vector: Sequence[float]) -> list[float]:
    values: list[float] = [float(value) for value in vector]
    length: float = math.sqrt(sum(value * value for value in values))
    if not values or not math.isfinite(length) or length == 0:
        raise ValueError("Embedding must be a nonzero finite vector")
    return [value / length for value in values]


def identities(text: str) -> set[str]:
    return {
        match.casefold()
        for match in re.findall(
            r"(?<!\w)@[\w]{3,}|(?<!\d)-?\d{5,}(?!\d)", text
        )
    }


class MemoryIndex:
    def __init__(
        self, root: Path, database: Path, embed: Embed, model_version: str
    ) -> None:
        self.root: Path = root.resolve()
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db: sqlite3.Connection = sqlite3.connect(database, timeout=30)
        self.embed: Embed = embed
        self.model_version: str = model_version
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS memory_files(path TEXT PRIMARY KEY, digest TEXT NOT NULL, model TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_blocks(
                path TEXT NOT NULL, heading TEXT NOT NULL, heading_id TEXT NOT NULL,
                start_line INTEGER NOT NULL, end_line INTEGER NOT NULL, content TEXT NOT NULL,
                vector TEXT NOT NULL, identities TEXT NOT NULL, digest TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS memory_blocks_path ON memory_blocks(path);
        """)

    def close(self) -> None:
        self.db.close()

    def refresh(self) -> int:
        seen: set[str] = set()
        changed: int = 0
        path: Path

        for path in sorted(self.root.rglob("*.md")):
            resolved: Path = path.resolve()
            if not resolved.is_relative_to(self.root) or not path.is_file():
                continue
            name: str = str(resolved)
            seen.add(name)

            try:
                raw: bytes = path.read_bytes()
                text: str = raw.decode("utf-8")
            except OSError, UnicodeError:
                logging.getLogger(__name__).warning(
                    "Cannot read a Markdown memory file; previous index preserved"
                )
                continue

            digest: str = hashlib.sha256(raw).hexdigest()
            existing: tuple[str, str] | None = self.db.execute(
                "SELECT digest, model FROM memory_files WHERE path=?",
                (name,),
            ).fetchone()
            if existing == (digest, self.model_version):
                continue
            blocks: list[Block] = split_markdown(text)
            vectors: list[list[float]] = (
                self.embed(
                    [block.heading + "\n" + block.text for block in blocks]
                )
                if blocks
                else []
            )
            if len(vectors) != len(blocks):
                raise ValueError("Embedding backend returned wrong batch size")
            rows: list[tuple[object, ...]] = [
                (
                    name,
                    block.heading,
                    block.identifier,
                    block.start,
                    block.end,
                    block.text,
                    json.dumps(normalize(vector)),
                    json.dumps(
                        sorted(identities(block.heading + "\n" + block.text))
                    ),
                    digest,
                )
                for block, vector in zip(blocks, vectors, strict=True)
            ]

            with self.db:
                self.db.execute(
                    "DELETE FROM memory_blocks WHERE path=?", (name,)
                )
                self.db.executemany(
                    "INSERT INTO memory_blocks VALUES (?,?,?,?,?,?,?,?,?)",
                    rows,
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO memory_files VALUES (?,?,?)",
                    (name, digest, self.model_version),
                )

            changed += 1

        stale: list[str] = [
            row[0]
            for row in self.db.execute("SELECT path FROM memory_files")
            if row[0] not in seen
        ]
        with self.db:
            self.db.executemany(
                "DELETE FROM memory_blocks WHERE path=?",
                [(name,) for name in stale],
            )
            self.db.executemany(
                "DELETE FROM memory_files WHERE path=?",
                [(name,) for name in stale],
            )

        return changed + len(stale)

    def search(
        self, query: str, limit: int = 5, threshold: float = 0.3
    ) -> list[dict[str, object]]:
        query_vector: list[float] = normalize(self.embed([query])[0])
        wanted: set[str] = identities(query)
        matches: list[tuple[float, dict[str, object]]] = []
        row: tuple[object, ...]
        # Тимчасово недоступний файл може мати вектори від старої
        # моделі. Зберігаємо запис для переіндексації, але не порівнюємо
        # вектори з різних просторів.
        for row in self.db.execute(
            "SELECT b.path,b.heading,b.heading_id,b.start_line,b.end_line,b.content,b.vector,b.identities,b.digest "
            "FROM memory_blocks b JOIN memory_files f ON f.path=b.path WHERE f.model=?",
            (self.model_version,),
        ):
            vector: list[float] = json.loads(str(row[6]))
            if len(vector) != len(query_vector):
                raise ValueError(
                    "Embedding dimensions changed; rebuild with a new model version"
                )
            score: float = sum(
                left * right
                for left, right in zip(query_vector, vector, strict=True)
            )
            exact: bool = bool(wanted.intersection(json.loads(str(row[7]))))

            if score >= threshold or exact:
                matches.append(
                    (
                        score + (2 if exact else 0),
                        {
                            "path": row[0],
                            "heading": row[1],
                            "heading_id": row[2],
                            "start_line": row[3],
                            "end_line": row[4],
                            "excerpt": row[5],
                            "file_sha256": row[8],
                            "similarity": round(score, 4),
                            "identity_match": exact,
                        },
                    )
                )

        matches.sort(
            key=lambda item: (
                -item[0],
                str(item[1]["path"]),
                int(item[1]["start_line"]),
            )
        )
        return [item[1] for item in matches[:limit]]
