# Реєстр зіставляє позначки джерел у відповіді з посиланнями для
# Telegram.

"""Convert model citation markers to public links before external delivery."""

from contextvars import ContextVar
from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import urlsplit


REFERENCE: re.Pattern[str] = re.compile(
    r"\bturn\d+(?:search|view|fetch|news|image)\d+\b"
)
MARKER: re.Pattern[str] = re.compile("\ue200[^\ue201]*\ue201")


@dataclass
class CitationRegistry:
    """Keep a bounded set of exact reference-to-URL mappings for one dialogue."""

    links: dict[str, list[str]] = field(default_factory=dict)

    def remember(self, text: str, annotations: list[Any]) -> None:
        annotation: Any
        for annotation in annotations:
            if getattr(annotation, "type", None) != "url_citation":
                continue
            url: str = getattr(annotation, "url", "")
            parsed: Any = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                continue
            start: int = getattr(annotation, "start_index", 0)
            end: int = getattr(annotation, "end_index", 0)
            span: str = text[start:end]
            # Зіставляємо джерело лише за точною анотацією фрагмента.
            # Здогадка за невідомим ID може прив’язати до твердження
            # стороннє посилання.
            key: str

            for key in [*REFERENCE.findall(span), *MARKER.findall(span)]:
                urls: list[str] = self.links.setdefault(key, [])
                if url not in urls:
                    urls.append(url)

            while len(self.links) > 256:
                del self.links[next(iter(self.links))]

    def remember_item(self, item: Any) -> None:
        if getattr(item, "type", None) != "message":
            return
        content: Any

        for content in getattr(item, "content", []):
            if getattr(content, "type", None) == "output_text":
                self.remember(
                    content.text, getattr(content, "annotations", [])
                )

    def render(self, text: str) -> str:
        def replace_marker(match: re.Match[str]) -> str:
            marker: str = match.group()
            if marker in self.links:
                return " ".join(self.links[marker])
            references: list[str] = REFERENCE.findall(marker)
            if not references or any(
                reference not in self.links for reference in references
            ):
                raise ValueError(
                    "Unresolved internal citation: supply an explicit public https:// source URL before sending"
                )
            reference: str
            url: str
            return " ".join(
                dict.fromkeys(
                    url
                    for reference in references
                    for url in self.links[reference]
                )
            )

        rendered: str = MARKER.sub(replace_marker, text)

        def replace_reference(match: re.Match[str]) -> str:
            reference: str = match.group()
            if reference not in self.links:
                raise ValueError(
                    "Unresolved internal source ID: supply an explicit public https:// URL before sending"
                )
            return " ".join(self.links[reference])

        # Усередині URL може трапитися послідовність, схожа на ID
        # джерела. Зберігаємо посилання цілими й замінюємо лише окремі
        # ID.
        parts: list[str] = re.split(r"(https?://[^\s<>]+)", rendered)
        rendered_parts: list[str] = []
        index: int
        part: str

        for index, part in enumerate(parts):
            rendered_parts.append(
                part if index % 2 else REFERENCE.sub(replace_reference, part)
            )
        rendered = "".join(rendered_parts)
        if (
            "\ue200" in rendered
            or "\ue201" in rendered
            or "\ue202" in rendered
        ):
            raise ValueError(
                "Incomplete internal citation: supply an explicit public source URL before sending"
            )
        return rendered


current_citations: ContextVar[CitationRegistry | None] = ContextVar(
    "telegram_citations", default=None
)


def render_links(text: str) -> str:
    registry: CitationRegistry = current_citations.get() or CitationRegistry()
    return registry.render(text)
