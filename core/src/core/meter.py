"""Local metadata only. Each attempted request gets a row even if usage never arrives."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
import os
from pathlib import Path
import sqlite3
from time import monotonic
from typing import Any, Iterator
from uuid import uuid4

RATES: dict[str, tuple[float, float, float]] = {
    "gpt-6-luna": (0.10, 0.01, 0.50),
    "gpt-5.6-luna": (0.20, 0.02, 1.20),
}


@dataclass
class Trace:
    source: str
    event: str = field(default_factory=lambda: uuid4().hex)
    start: float = field(default_factory=monotonic)
    queued: float = field(default_factory=monotonic)
    phase: str = "active"
    round: int = 0


class Input(str):
    trace: Trace

    def __new__(cls, value: str, trace: Trace) -> Input:
        item: Input = super().__new__(cls, value)
        item.trace = trace
        return item


phase: str = "active"
current: ContextVar[Trace | None] = ContextVar("event", default=None)
attempt: ContextVar[int | None] = ContextVar("attempt", default=None)


@contextmanager
def database() -> Iterator[sqlite3.Connection]:
    path: Path = Path(os.getenv("SENKO_USAGE_DB", str(Path.home() / ".local/state/senko/usage.db")))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS calls(
              day TEXT,event TEXT,source TEXT,kind TEXT,round INTEGER,model TEXT,retry INTEGER,
              input INTEGER,cached INTEGER,output INTEGER,reasoning INTEGER,searches INTEGER,
              usd REAL,eur REAL,held INTEGER DEFAULT 0,risk REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS playback(response TEXT PRIMARY KEY,event TEXT,start REAL);
            CREATE TABLE IF NOT EXISTS delays(
              day TEXT,event TEXT,source TEXT,phase TEXT,stage TEXT,ms REAL,
              PRIMARY KEY(event,stage));
        """)
        yield db


def mark(stage: str, since: float | None = None) -> None:
    trace: Trace | None = current.get()
    if trace is None:
        return
    elapsed: float = monotonic() - (trace.start if since is None else since)
    with database() as db:
        db.execute("INSERT OR IGNORE INTO delays VALUES(?,?,?,?,?,?)",
                   (date.today().isoformat(), trace.event, trace.source, trace.phase, stage, elapsed * 1000))


def cost(model: str, tokens: int, cached: int, output: int, searches: int) -> float:
    full: float
    hit: float
    generated: float
    full, hit, generated = RATES[model]
    return ((tokens - cached) * full + cached * hit + output * generated) / 1e6 + searches * .01


def euros(usd: float) -> float:
    return usd / float(os.getenv("SENKO_USD_PER_EUR", "1.0820"))


def begin(kind: str, model: str, retry: int = 0) -> None:
    trace: Trace = current.get() or Trace("background")
    with database() as db:
        row: sqlite3.Cursor = db.execute(
            "INSERT INTO calls(day,event,source,kind,round,model,retry) VALUES(?,?,?,?,?,?,?)",
            (date.today().isoformat(), trace.event, trace.source, kind, trace.round, model, retry))
        attempt.set(row.lastrowid)


async def on_request(request: Any) -> None:
    retry: int = int(request.headers.get("x-stainless-retry-count", 0))
    if retry and attempt.get() is not None:
        with database() as db:
            kind: str
            model: str
            kind, model = db.execute("SELECT kind,model FROM calls WHERE rowid=?", (attempt.get(),)).fetchone()
        begin(kind, model, retry)


def finish(response: Any) -> None:
    usage: Any = getattr(response, "usage", None)
    if usage is None:
        return
    cached: int | None = getattr(getattr(usage, "input_tokens_details", None), "cached_tokens", None)
    reasoning: int | None = getattr(getattr(usage, "output_tokens_details", None), "reasoning_tokens", None)
    searches: int = sum(getattr(item, "type", "") == "web_search_call" for item in getattr(response, "output", []))
    with database() as db:
        model: str = db.execute("SELECT model FROM calls WHERE rowid=?", (attempt.get(),)).fetchone()[0]
        usd: float | None = None
        if model in RATES and cached is not None:
            usd = cost(model, usage.input_tokens, cached, usage.output_tokens, searches)
        db.execute("""UPDATE calls SET input=?,cached=?,output=?,reasoning=?,searches=?,usd=?,eur=?,
                   held=0,risk=0 WHERE rowid=?""",
                   (usage.input_tokens, cached, usage.output_tokens, reasoning, searches, usd,
                    euros(usd) if usd is not None else None, attempt.get()))
