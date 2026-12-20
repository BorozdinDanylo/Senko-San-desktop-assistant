# Перевіряємо межі читання та заміну тексту у файлах.

"""Filesystem contracts, Markdown locations, and stale-edit protection."""

import json
import os
from pathlib import Path
import tempfile
from typing import Any
import unittest
from unittest.mock import patch

from core.markdown import markdown_headings
from tools import FileSystem, Tool


class FileSystemTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.directory: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.root: Path = Path(self.directory.name)
        self.path: Path = self.root / "text.md"

    def tearDown(self) -> None:
        self.directory.cleanup()

    async def test_ranges_revision_and_atomic_replace(self) -> None:
        self.path.write_bytes("один\r\nдва\r\nтри".encode())
        self.path.chmod(0o640)
        result: dict[str, Any] = json.loads(
            await FileSystem.read_lines(str(self.path), 2, 3)
        )
        self.assertEqual(result["text"], "два\r\nтри")
        self.assertEqual(result["line_count"], 3)
        await FileSystem.replace_lines(
            str(self.path), 2, 2, "нове\r\n", result["sha256"]
        )
        self.assertEqual(
            self.path.read_bytes(), "один\r\nнове\r\nтри".encode()
        )
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

        with self.assertRaisesRegex(ValueError, "changed"):
            await FileSystem.replace_lines(
                str(self.path), 1, 1, "bad\n", result["sha256"]
            )

    async def test_empty_files_invalid_ranges_and_line_boundaries(
        self,
    ) -> None:
        self.path.write_text("")
        self.assertEqual(
            json.loads(await FileSystem.line_count(str(self.path)))[
                "line_count"
            ],
            0,
        )
        with self.assertRaises(ValueError):
            await FileSystem.read_lines(str(self.path), 1, 1)

        self.path.write_text("a\nb\n")
        revision: str = json.loads(
            await FileSystem.line_count(str(self.path))
        )["sha256"]
        start: int
        end: int

        for start, end in ((0, 1), (2, 1), (1, 3)):
            with self.assertRaises(ValueError):
                await FileSystem.read_lines(str(self.path), start, end)

        with self.assertRaisesRegex(ValueError, "newline"):
            await FileSystem.replace_lines(
                str(self.path), 1, 1, "merged", revision
            )
        await FileSystem.replace_lines(str(self.path), 1, 2, "", revision)
        self.assertEqual(self.path.read_text(), "")

    async def test_symlink_target_and_binary_rejection(self) -> None:
        self.path.write_text("a\nb")
        link: Path = self.root / "link"
        link.symlink_to(self.path)
        revision: str = json.loads(await FileSystem.line_count(str(link)))[
            "sha256"
        ]

        await FileSystem.replace_lines(str(link), 2, 2, "c", revision)
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.path.read_text(), "a\nc")
        self.path.write_bytes(b"abc\x00def")

        with self.assertRaisesRegex(ValueError, "binary"):
            await FileSystem.line_count(str(self.path))

    async def test_external_change_during_preparation_is_preserved(
        self,
    ) -> None:
        self.path.write_text("original\n")
        revision: str = json.loads(
            await FileSystem.line_count(str(self.path))
        )["sha256"]

        def external_write(descriptor: int) -> None:
            self.path.write_text("external\n")

        with patch("tools.file_system.os.fsync", side_effect=external_write):
            with self.assertRaisesRegex(ValueError, "changed during"):
                await FileSystem.replace_lines(
                    str(self.path), 1, 1, "replacement\n", revision
                )

        self.assertEqual(self.path.read_text(), "external\n")
        self.assertEqual(list(self.root.iterdir()), [self.path])

    async def test_special_files_are_rejected_without_waiting_for_a_writer(
        self,
    ) -> None:
        fifo: Path = self.root / "input.pipe"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, "regular"):
            await FileSystem.line_count(str(fifo))

        with self.assertRaisesRegex(ValueError, "regular"):
            await FileSystem.replace_lines(str(fifo), 1, 1, "text", "unused")
        with self.assertRaisesRegex(ValueError, "regular"):
            await FileSystem.line_count("/dev/zero")

    async def test_heading_sections_duplicates_setext_and_fences(self) -> None:
        text: str = "intro\n# Root\nbody\n## Same\none\n```md\n# False\n```\n## Same\ntwo\nNext\n====\nend\n"
        self.path.write_text(text)
        headings: list[Any] = markdown_headings(text)
        self.assertEqual(
            [item.title for item in headings], ["Root", "Same", "Same", "Next"]
        )
        self.assertEqual(
            [item.identifier for item in headings],
            ["root:1", "same:1", "same:2", "next:1"],
        )
        self.assertEqual(headings[1].path, ("Root", "Same"))
        self.assertEqual(
            (headings[0].start_line, headings[0].end_line), (2, 10)
        )
        result: dict[str, Any] = json.loads(
            await FileSystem.section(str(self.path), "same:2")
        )
        self.assertEqual(result["text"], "## Same\ntwo\n")
        result = json.loads(await FileSystem.section(str(self.path), "root:1"))
        self.assertIn("## Same", result["text"])
        self.assertNotIn("Next", result["text"])

        with self.assertRaisesRegex(ValueError, "Unknown"):
            await FileSystem.section(str(self.path), "same")
        self.assertEqual(
            len(
                json.loads(await FileSystem.headings(str(self.path)))[
                    "headings"
                ]
            ),
            4,
        )

    async def test_registered_tools(self) -> None:
        self.assertTrue(
            {
                "filesystem_line_count",
                "filesystem_read_lines",
                "filesystem_replace_lines",
                "filesystem_headings",
                "filesystem_section",
            }
            <= Tool.tools.keys()
        )


if __name__ == "__main__":
    unittest.main()
