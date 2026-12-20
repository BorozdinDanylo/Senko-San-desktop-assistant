# Перевіряємо тип файлу й межі фрагмента перед читанням або заміною
# тексту.

"""Line-oriented UTF-8 filesystem tools with optimistic edit protection."""

import asyncio
from dataclasses import asdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Annotated, Any

from pydantic import Field

from core.markdown import MarkdownHeading, markdown_headings
from tools.types.tool import Tool


def _read(path: Path) -> tuple[str, str]:
    # Неблокувальне відкриття дає перевірити FIFO без зависання.
    # Звичайні файли ігнорують O_NONBLOCK. Пристрої на кшталт /dev/zero
    # не можна читати як текстові файли.
    descriptor: int = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("Only regular UTF-8 text files can be read")
        data: bytes = source.read()

    text: str = data.decode("utf-8")
    if "\x00" in text:
        raise ValueError("Expected a UTF-8 text file, not binary data")
    return text, hashlib.sha256(data).hexdigest()


def _range(lines: list[str], start: int, end: int) -> None:
    if not 1 <= start <= end <= len(lines):
        raise ValueError(
            f"Range must satisfy 1 <= start <= end <= {len(lines)} (inclusive)"
        )


def _replace(
    path: Path, start: int, end: int, replacement: str, expected_sha256: str
) -> str:
    # Розкриваємо символічне посилання, щоб замінити цільовий файл і
    # зберегти саме посилання.
    target: Path = path.resolve(strict=True)
    descriptor: int = os.open(target, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        original_stat: os.stat_result = os.fstat(source.fileno())
        if not stat.S_ISREG(original_stat.st_mode):
            raise ValueError("Only regular text files can be edited")
        fcntl.flock(source.fileno(), fcntl.LOCK_EX)
        text: str
        revision: str
        text, revision = _read(target)
        if revision != expected_sha256:
            raise ValueError("File changed; read it again before editing")
        lines: list[str] = text.splitlines(keepends=True)
        _range(lines, start, end)
        if (
            replacement
            and end < len(lines)
            and not replacement.endswith(("\n", "\r"))
        ):
            raise ValueError(
                "Replacement before remaining lines must end with a newline"
            )
        updated: str = (
            "".join(lines[: start - 1]) + replacement + "".join(lines[end:])
        )
        temporary: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=f".{target.name}.", delete=False
            ) as output:
                temporary = Path(output.name)
                output.write(updated.encode("utf-8"))
                output.flush()
                os.fchmod(output.fileno(), stat.S_IMODE(original_stat.st_mode))
                os.fsync(output.fileno())

            current_stat: os.stat_result = target.stat()
            if (
                current_stat.st_dev,
                current_stat.st_ino,
                current_stat.st_mtime_ns,
                current_stat.st_size,
            ) != (
                original_stat.st_dev,
                original_stat.st_ino,
                original_stat.st_mtime_ns,
                original_stat.st_size,
            ) or _read(target)[1] != revision:
                raise ValueError(
                    "File changed during editing; no changes written"
                )
            os.replace(temporary, target)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    return json.dumps(
        {
            "sha256": hashlib.sha256(updated.encode("utf-8")).hexdigest(),
            "line_count": len(updated.splitlines()),
        }
    )


class FileSystem(Tool):
    @staticmethod
    @Tool.tool
    async def line_count(
        path: Annotated[str, Field(description="Path to a UTF-8 text file")],
    ) -> str:
        """Return text line count and SHA-256 revision. Empty files have zero lines."""
        text: str
        revision: str
        text, revision = await asyncio.to_thread(_read, Path(path))
        return json.dumps(
            {"line_count": len(text.splitlines()), "sha256": revision}
        )

    @staticmethod
    @Tool.tool
    async def read_lines(
        path: Annotated[str, Field(description="Path to a UTF-8 text file")],
        start: Annotated[int, Field(description="First line, starting at 1")],
        end: Annotated[int, Field(description="Last line, inclusive")],
    ) -> str:
        """Read an inclusive line range and return its file revision for safe editing."""
        text: str
        revision: str
        text, revision = await asyncio.to_thread(_read, Path(path))
        lines: list[str] = text.splitlines(keepends=True)
        _range(lines, start, end)
        return json.dumps(
            {
                "text": "".join(lines[start - 1 : end]),
                "sha256": revision,
                "line_count": len(lines),
            },
            ensure_ascii=False,
        )

    @staticmethod
    @Tool.tool
    async def replace_lines(
        path: Annotated[
            str, Field(description="Path to an existing UTF-8 text file")
        ],
        start: Annotated[
            int, Field(description="First line to replace, starting at 1")
        ],
        end: Annotated[
            int, Field(description="Last line to replace, inclusive")
        ],
        replacement: Annotated[
            str,
            Field(
                description="Replacement text; empty deletes the range; include newline before remaining lines"
            ),
        ],
        expected_sha256: Annotated[
            str,
            Field(
                description="SHA-256 returned by the latest read or line_count; stale revisions are rejected"
            ),
        ],
    ) -> str:
        """Atomically replace lines after checking revision; preserve permission bits and symlinks. Uses advisory locking; unrelated writers must cooperate for strict exclusion."""
        return await asyncio.to_thread(
            _replace, Path(path), start, end, replacement, expected_sha256
        )

    @staticmethod
    @Tool.tool
    async def headings(
        path: Annotated[
            str, Field(description="Path to a UTF-8 Markdown file")
        ],
    ) -> str:
        """List heading IDs, hierarchy, inclusive section ranges and file revision. Ignore fenced code."""
        text: str
        revision: str
        text, revision = await asyncio.to_thread(_read, Path(path))
        return json.dumps(
            {
                "sha256": revision,
                "headings": [
                    asdict(heading) for heading in markdown_headings(text)
                ],
            },
            ensure_ascii=False,
        )

    @staticmethod
    @Tool.tool
    async def section(
        path: Annotated[
            str, Field(description="Path to a UTF-8 Markdown file")
        ],
        heading_id: Annotated[
            str,
            Field(
                description="Exact identifier returned by filesystem_headings; distinguishes duplicate titles"
            ),
        ],
    ) -> str:
        """Read a heading and all descendants, ending before the next same/higher heading."""
        text: str
        revision: str
        text, revision = await asyncio.to_thread(_read, Path(path))
        heading: MarkdownHeading | None = next(
            (
                item
                for item in markdown_headings(text)
                if item.identifier == heading_id
            ),
            None,
        )
        if heading is None:
            raise ValueError("Unknown heading ID; list current headings first")
        result: dict[str, Any] = asdict(heading)
        result.update(
            sha256=revision,
            text="".join(
                text.splitlines(keepends=True)[
                    heading.start_line - 1 : heading.end_line
                ]
            ),
        )
        return json.dumps(result, ensure_ascii=False)
