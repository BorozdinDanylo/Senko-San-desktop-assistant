"""Build bounded requests from complete turns without mutating the local history."""

import json
import os
import re
from dataclasses import dataclass
from time import monotonic
from typing import Any

import tiktoken
from openai.types.responses import ResponseInputParam

from core import meter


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
        # Byte-level BPE cannot produce more ordinary tokens than UTF-8 bytes.
        # If the bound is too conservative, count all included parts exactly
        # before dropping anything. Keep the same margin for Qwen as before.
        if self.pending is not None:
            size: int = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
            if size + reserve <= self.remaining:
                self.remaining -= size
                self.pending.append(value)
                return True
            self.remaining = self.limit - sum(tokens(item) for item in self.pending)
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
        if cached is None or not usage.input_tokens:
            return

        self.ratio = cached / usage.input_tokens
        if self.interval is None or meter.current.get() is None:
            return

        with meter.database() as db:
            db.execute("INSERT INTO reuse VALUES(?,?)", (self.interval, self.ratio))
            if os.getenv("SENKO_CACHE_PAUSE"):
                return

            row: tuple[float | None] = db.execute("""
                SELECT max(bucket) FROM (
                    SELECT min(1800, 60*(1+cast(gap/60 AS INTEGER))) bucket
                    FROM (SELECT * FROM reuse ORDER BY rowid DESC LIMIT 1000)
                    GROUP BY bucket HAVING count(*)>=20 AND avg(ratio)>=0.25
                )""").fetchone()
            if row[0]:
                self.pause = row[0]

    def block(self, chunk: ResponseInputParam) -> Block:
        # History only appends. Its owner replaces this cache on reload/compaction.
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
        result: Block = Block(len(chunk), tokens(chunk), excerpt, terms(" ".join(texts)[:4096]))
        self.blocks[id(chunk)] = result
        return result

    @staticmethod
    def _include_tool_pairs(history: list[ResponseInputParam], selected: set[int]) -> None:
        # A legacy call and its output can straddle two stored chunks.
        pairs: dict[str, set[int]] = {}
        index: int
        chunk: ResponseInputParam
        item: Any
        for index, chunk in enumerate(history):
            for item in chunk:
                if item.get("type") in {"function_call", "function_call_output"}:
                    pairs.setdefault(item["call_id"], set()).add(index)

        # Adding one chunk can expose another call whose output is still missing.
        previous_size: int = 0
        indices: set[int]
        while previous_size != len(selected):
            previous_size = len(selected)
            for indices in pairs.values():
                if not selected.isdisjoint(indices):
                    selected.update(indices)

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
            self.schema = (list(schemas), tokens([*schemas, {"type": "web_search"}]))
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
        if self.anchor is not None and not paused and not low and recent is None:
            prefix: int = sum(block.count for block in blocks[self.anchor :])
            if prefix <= min(16000, maximum - fixed):
                start, used = self.anchor, prefix
                target = used
                reuse = True
        while start > 1 and used + blocks[start - 1].count <= min(target, maximum - fixed):
            start -= 1
            used += blocks[start].count
        self.last = now
        self.anchor = start

        selected: set[int] = set(range(start, len(history)))
        if start > 1:
            if reuse:
                selected.update(self.pinned)
                used += sum(blocks[i].count for i in self.pinned)
            query: set[str] = blocks[-1].keys
            ranked: list[int] = sorted(
                range(1, start), key=lambda i: (len(query & blocks[i].keys), i), reverse=True
            )
            for i in ranked[:2]:
                if (
                    i not in selected
                    and query & blocks[i].keys
                    and fixed + used + blocks[i].count <= min(maximum, fixed + 24000)
                ):
                    selected.add(i)
                    used += blocks[i].count
            # Keep the preceding task when a short follow-up has no keywords.
            if start == len(history) - 1:
                selected.add(start - 1)
            if history[1] and history[1][0].get("role") == "assistant":
                selected.add(1)
            self._include_tool_pairs(history, selected)

        used = sum(blocks[i].count for i in selected)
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
            # Keep current and immediately preceding results verbatim. Only trim
            # old output in the outgoing view, never in the archive or local DB.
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
