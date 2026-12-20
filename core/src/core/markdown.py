# Розбір заголовків Markdown визначає межі розділів документа.

"""Lightweight Markdown section locations shared by filesystem and memory tools."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class MarkdownHeading:
    identifier: str
    title: str
    level: int
    start_line: int
    end_line: int
    path: tuple[str, ...]


def markdown_headings(text: str) -> list[MarkdownHeading]:
    """Find ATX/setext headings outside fenced code; ranges include subsections."""
    lines: list[str] = text.splitlines()
    found: list[tuple[str, int, int]] = []
    fence: str | None = None
    fence_length: int = 0
    index: int = 0

    while index < len(lines):
        line: str = lines[index]
        marker: re.Match[str] | None = re.match(
            r"^ {0,3}(`{3,}|~{3,})(.*)$", line
        )
        if marker is not None:
            run: str = marker.group(1)
            if fence is None:
                fence, fence_length = run[0], len(run)
            elif (
                run[0] == fence
                and len(run) >= fence_length
                and not marker.group(2).strip()
            ):
                fence = None
            index += 1
            continue
        if fence is not None:
            index += 1
            continue
        atx: re.Match[str] | None = re.match(
            r"^ {0,3}(#{1,6})(?:[ \t]+(.*?)|[ \t]*)$", line
        )

        if atx is not None:
            title: str = re.sub(
                r"[ \t]+#+[ \t]*$", "", atx.group(2) or ""
            ).strip()
            found.append((title, len(atx.group(1)), index + 1))
        elif line.strip() and index + 1 < len(lines):
            underline: re.Match[str] | None = re.fullmatch(
                r" {0,3}(=+|-+)[ \t]*", lines[index + 1]
            )
            if underline is not None:
                found.append(
                    (
                        line.strip(),
                        1 if underline.group(1)[0] == "=" else 2,
                        index + 1,
                    )
                )
                index += 1
        index += 1

    headings: list[MarkdownHeading] = []
    counts: dict[str, int] = {}
    ancestors: list[tuple[int, str]] = []
    position: int
    title: str
    level: int
    start: int

    for position, (title, level, start) in enumerate(found):
        while ancestors and ancestors[-1][0] >= level:
            ancestors.pop()
        ancestors.append((level, title))
        slug: str = (
            re.sub(r"[^\w-]+", "-", title.casefold()).strip("-") or "section"
        )
        counts[slug] = counts.get(slug, 0) + 1
        end: int = next(
            (
                item[2] - 1
                for item in found[position + 1 :]
                if item[1] <= level
            ),
            len(lines),
        )
        headings.append(
            MarkdownHeading(
                identifier=f"{slug}:{counts[slug]}",
                title=title,
                level=level,
                start_line=start,
                end_line=end,
                path=tuple(item[1] for item in ancestors),
            )
        )

    return headings
