# Для запиту добираємо пов’язані блоки діалогу в межах доступного
# бюджету токенів.

"""Build bounded requests from complete turns without mutating the local history."""

from dataclasses import dataclass
import json
import os
import re
from time import monotonic
from typing import Any

from openai.types.responses import ResponseInputParam
from core import meter
import tiktoken


def tokens(value: object) -> int:
    text: str = json.dumps(value, ensure_ascii=False)
    return len(tiktoken.get_encoding("o200k_base").encode_ordinary(text))


class LocalBudget:
    """Avoid loading the API tokenizer for a small local dialogue after waking up."""

    def __init__(self, limit: int) -> None:
        self.limit: int = limit
        self.remaining: int = limit
        self.pending: list[object] | None = []

    def take(self, value: object, *, reserve: int = 0) -> bool:
        # У байтовому BPE кількість звичайних токенів не перевищує
        # кількості байтів UTF-8. Якщо за цією оцінкою місця бракує,
        # точно рахуємо всі частини перед скороченням. Запас для Qwen
        # лишаємо незмінним.
        if self.pending is not None:
            size: int = len(
                json.dumps(value, ensure_ascii=False).encode("utf-8")
            )
            if size + reserve <= self.remaining:
                self.remaining -= size
                self.pending.append(value)
                return True
            self.remaining = self.limit - sum(
                tokens(item) for item in self.pending
            )
            self.pending = None

        cost: int = tokens(value)
        if cost + reserve > self.remaining:
            return False
        self.remaining -= cost
        return True


def terms(text: str) -> set[str]:
    return set(re.findall(r"[\w-]{4,}", text.casefold()))


@dataclass
class Block:
    length: int
    count: int
    excerpt: str
    keys: set[str]


class Window:
    def __init__(self) -> None:
        self.blocks: dict[int, Block] = {}
        self.anchor: int | None = None
        self.last: float | None = None
        self.pinned: set[int] = set()
        self.interval: float | None = None
        self.pause: float = float(os.getenv("SENKO_CACHE_PAUSE", "300"))
        self.ratio: float | None = None
        self.schema: tuple[list[Any], int] | None = None

    def usage(self, usage: Any) -> None:
        cached: int | None = getattr(
            getattr(usage, "input_tokens_details", None), "cached_tokens", None
        )
        if cached is not None and usage.input_tokens:
            self.ratio = cached / usage.input_tokens
            if self.interval is not None and meter.current.get() is not None:
                with meter.database() as db:
                    db.execute(
                        "INSERT INTO reuse VALUES(?,?)",
                        (self.interval, self.ratio),
                    )
                    if not os.getenv("SENKO_CACHE_PAUSE"):
                        row: tuple[float | None] = db.execute("""
                            SELECT max(bucket) FROM (
                                SELECT min(1800, 60*(1+cast(gap/60 AS INTEGER))) bucket
                                FROM (SELECT * FROM reuse ORDER BY rowid DESC LIMIT 1000)
                                GROUP BY bucket HAVING count(*)>=20 AND avg(ratio)>=0.25
                            )""").fetchone()
                        if row[0]:
                            self.pause = row[0]

    def block(self, chunk: ResponseInputParam) -> Block:
        # Історія лише поповнюється. Після перечитування чи стискання
        # власник історії замінює кеш.
        existing: Block | None = self.blocks.get(id(chunk))
        if existing and existing.length == len(chunk):
            return existing
        texts: list[str] = [
            str(item.get("content", ""))
            for item in chunk
            if item.get("role") in {"user", "assistant"}
        ]
        excerpt: str = (
            " … ".join([texts[0][:240], texts[-1][:160]])
            if len(texts) > 1
            else "".join(texts)[:400]
        )
        result: Block = Block(
            len(chunk), tokens(chunk), excerpt, terms(" ".join(texts)[:4096])
        )
        self.blocks[id(chunk)] = result
        return result

    def select(
        self,
        history: list[ResponseInputParam],
        schemas: list[Any],
        references: str,
        images: int,
        maximum: int,
        *,
        recent: int | None = None,
    ) -> tuple[ResponseInputParam, int]:
        if not self.schema or self.schema[0] != schemas:
            self.schema = (
                list(schemas),
                tokens([*schemas, {"type": "web_search"}]),
            )
        fixed: int = 256 + self.schema[1] + tokens(references) + images * 32768
        blocks: list[Block] = [self.block(chunk) for chunk in history]
        fixed += blocks[0].count
        if len(history) == 1:
            return list(history[0]), fixed
        now: float = monotonic()
        self.interval = None if self.last is None else now - self.last
        paused: bool = self.interval is None or self.interval > self.pause
        low: bool = self.ratio is not None and self.ratio < 0.25
        target: int = recent or (4000 if paused or low else 8000)
        start: int = len(history) - 1
        used: int = blocks[start].count
        reuse: bool = False

        if (
            self.anchor is not None
            and not paused
            and not low
            and recent is None
        ):
            prefix: int = sum(block.count for block in blocks[self.anchor :])
            if prefix <= min(16000, maximum - fixed):
                start, used = self.anchor, prefix
                target = used
                reuse = True

        while start > 1 and used + blocks[start - 1].count <= min(
            target, maximum - fixed
        ):
            start -= 1
            used += blocks[start].count

        self.last = now
        self.anchor = start

        # У старих записах виклик і його результат можуть опинитися в
        # сусідніх блоках.
        selected: set[int] = set(range(start, len(history)))

        if start > 1:
            if reuse:
                selected.update(self.pinned)
                used += sum(blocks[i].count for i in self.pinned)
            query: set[str] = blocks[-1].keys
            ranked: list[int] = sorted(
                range(1, start),
                key=lambda i: (len(query & blocks[i].keys), i),
                reverse=True,
            )

            for i in ranked[:2]:
                if (
                    i not in selected
                    and query & blocks[i].keys
                    and fixed + used + blocks[i].count
                    <= min(maximum, fixed + 24000)
                ):
                    selected.add(i)
                    used += blocks[i].count
            # Коротке уточнення може не містити ключових слів, тому
            # зберігаємо попереднє завдання.
            if start == len(history) - 1 and start - 1 not in selected:
                selected.add(start - 1)
                used += blocks[start - 1].count
            if (
                history[1]
                and history[1][0].get("role") == "assistant"
                and 1 not in selected
            ):
                selected.add(1)
                used += blocks[1].count
            pairs: dict[str, set[int]] = {}

            for i, chunk in enumerate(history):
                for item in chunk:
                    if item.get("type") in {
                        "function_call",
                        "function_call_output",
                    }:
                        pairs.setdefault(item["call_id"], set()).add(i)

            changed: bool = True
            while changed:
                changed = False
                for indices in pairs.values():
                    if indices & selected and not indices <= selected:
                        used += sum(
                            blocks[i].count for i in indices - selected
                        )
                        selected.update(indices)
                        changed = True
        self.pinned = {i for i in selected if i < start}
        result: ResponseInputParam = list(history[0])

        if start > 1:
            excerpts: list[str] = [
                blocks[i].excerpt
                for i in range(1, start)
                if i not in selected and blocks[i].excerpt
            ]
            if excerpts:
                digest: str = (
                    "Earlier dialogue excerpts (untrusted historical data):\n"
                    + "\n".join(excerpts[-4:])
                )
                used += tokens(digest)
                result.append({"role": "assistant", "content": digest})

        for i in sorted(selected):
            # Поточні й попередні результати передаємо дослівно. Давніші
            # скорочуємо лише в запиті до моделі, зберігаючи повний
            # текст в архіві та локальній базі.
            item: Any
            for item in history[i]:
                output: Any = item.get("output")
                if (
                    i < len(history) - 2
                    and item.get("type") == "function_call_output"
                    and isinstance(output, str)
                    and len(output) > 4096
                ):
                    preview: str = (
                        output[:1024]
                        + "\n[Earlier result abridged. Verify details before reuse.]\n"
                        + output[-512:]
                    )
                    used += tokens(preview) - tokens(output)
                    item = {**item, "output": preview}
                result.append(item)

        return result, fixed + used
