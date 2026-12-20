# Облік пов’язує витрати окремих запитів із денним бюджетом.

"""Local metadata only. Each attempted request gets a row even if usage never arrives."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
import os
import logging
from calendar import monthrange
from pathlib import Path
import sqlite3
from time import monotonic
from typing import Any, Iterator
from uuid import uuid4

from core.clock import owner_now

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
    phase: str = ""
    round: int = 0
    reply_to: str | None = None


class ResponseId(str):
    """Keep the request route with queued speech without changing the wire ID."""

    reply_to: str | None

    def __new__(cls, trace: Trace | None) -> ResponseId:
        item: ResponseId = super().__new__(cls, uuid4().hex)
        item.reply_to = trace.reply_to if trace else None
        return item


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
    path: Path = Path(
        os.getenv(
            "SENKO_USAGE_DB", str(Path.home() / ".local/state/senko/usage.db")
        )
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS calls(
              day TEXT,event TEXT,source TEXT,kind TEXT,round INTEGER,model TEXT,retry INTEGER,
              input INTEGER,cached INTEGER,output INTEGER,reasoning INTEGER,searches INTEGER,
              usd REAL,eur REAL,held INTEGER DEFAULT 0,risk REAL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS call_day ON calls(day);
            CREATE TABLE IF NOT EXISTS reuse(gap REAL, ratio REAL);
            CREATE TABLE IF NOT EXISTS writes(call INTEGER PRIMARY KEY,short INTEGER,long INTEGER);
            CREATE TABLE IF NOT EXISTS notices(day TEXT,reason TEXT,PRIMARY KEY(day,reason));
            CREATE TABLE IF NOT EXISTS playback(response TEXT PRIMARY KEY,event TEXT,start REAL);
            CREATE TABLE IF NOT EXISTS delays(
              day TEXT,event TEXT,source TEXT,phase TEXT,stage TEXT,ms REAL,
              PRIMARY KEY(event,stage));
        """)
        yield db


def activate(trace: Trace) -> None:
    global phase
    if not trace.phase:
        trace.phase = phase
        phase = "active"
    current.set(trace)


def mark(stage: str, since: float | None = None) -> None:
    trace: Trace | None = current.get()
    if trace is None:
        return
    elapsed: float = monotonic() - (trace.start if since is None else since)

    with database() as db:
        db.execute(
            "INSERT OR IGNORE INTO delays VALUES(?,?,?,?,?,?)",
            (
                today().isoformat(),
                trace.event,
                trace.source,
                trace.phase,
                stage,
                elapsed * 1000,
            ),
        )


def cost(
    model: str,
    tokens: int,
    cached: int,
    output: int,
    searches: int,
    short: int = 0,
    long: int = 0,
) -> float:
    full: float
    hit: float
    generated: float
    full, hit, generated = RATES[model]
    return (
        (tokens - cached + 0.25 * short + 1.5 * long) * full
        + cached * hit
        + output * generated
    ) / 1e6 + searches * 0.01


def euros(usd: float) -> float:
    return usd / float(os.getenv("SENKO_USD_PER_EUR", "1.0820"))


class BudgetExceeded(ValueError):
    """The next paid background request cannot be reserved."""


def today() -> date:
    return owner_now().date()


def remaining(db: sqlite3.Connection, day: date) -> tuple[float, int]:
    month: str = day.replace(day=1).isoformat()
    prior: float = db.execute(
        "SELECT coalesce(sum(coalesce(eur,risk)),0) FROM calls WHERE day>=? AND day<?",
        (month, day.isoformat()),
    ).fetchone()[0]
    spent: float
    used: int
    spent, used = db.execute(
        """
        SELECT coalesce(sum(coalesce(eur,risk)),0),
               coalesce(sum(CASE WHEN source='account' THEN coalesce(input+output,held) ELSE 0 END),0)
        FROM calls WHERE day=?""",
        (day.isoformat(),),
    ).fetchone()
    days: int = monthrange(day.year, day.month)[1] - day.day + 1
    daily: float = (
        max(0.0, float(os.getenv("SENKO_MONTHLY_EUR", "10")) - prior) / days
    )
    balance: float = daily - spent
    # Навіть відповідь без кешування має вміститися в залишок спільного
    # бюджету.
    tokens: int = int(balance * 1e6 / euros(max(RATES["gpt-6-luna"])))
    return balance, min(
        tokens, int(os.getenv("SENKO_MCP_DAILY_TOKENS", "600000")) - used
    )


def warn(db: sqlite3.Connection, day: date, reason: str) -> None:
    if db.execute(
        "INSERT OR IGNORE INTO notices VALUES(?,?)", (day.isoformat(), reason)
    ).rowcount:
        from core.components.mode import ModeState

        notice: str = (
            f"Вичерпано денний бюджет {reason}. Прямі запити доступні."
        )
        logging.getLogger(__name__).warning(notice)
        ModeState.set_work(goal=notice)


def allowed(
    source: str,
    tokens: int = 1,
    risk: float = 0.0,
    *,
    db: sqlite3.Connection | None = None,
) -> bool:
    if source in {"text", "voice", "bot"}:
        return True
    if db is None:
        with database() as connection:
            return allowed(source, tokens, risk, db=connection)
    day: date = today()
    balance: float
    left: int
    balance, left = remaining(db, day)
    if balance <= 0 or risk > balance:
        warn(db, day, "фону")
        return False
    if source == "account" and left < tokens:
        warn(db, day, "Telegram MCP")
        return False
    return True


def begin(
    kind: str,
    model: str,
    retry: int = 0,
    *,
    inputs: int = 0,
    outputs: int = 0,
    searches: int = 0,
) -> None:
    trace: Trace = current.get() or Trace("background")
    held: int = inputs + outputs
    risk: float = euros(
        cost(model, inputs, 0, outputs, searches, short=inputs)
    )

    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not allowed(trace.source, max(1, held), risk, db=db):
            db.commit()
            raise BudgetExceeded("Background budget unavailable")
        row: sqlite3.Cursor = db.execute(
            "INSERT INTO calls(day,event,source,kind,round,model,retry,held,risk) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                today().isoformat(),
                trace.event,
                trace.source,
                kind,
                trace.round,
                model,
                retry,
                held,
                risk,
            ),
        )
        attempt.set(row.lastrowid)
        reservation.set((kind, model, inputs, outputs, searches))


reservation: ContextVar[tuple[str, str, int, int, int] | None] = ContextVar(
    "reservation", default=None
)


async def on_request(request: Any) -> None:
    retry: int = int(request.headers.get("x-stainless-retry-count", 0))
    previous: tuple[str, str, int, int, int] | None = reservation.get()
    if retry and previous:
        begin(
            previous[0],
            previous[1],
            retry,
            inputs=previous[2],
            outputs=previous[3],
            searches=previous[4],
        )


def finish(response: Any) -> None:
    usage: Any = getattr(response, "usage", None)
    if usage is None:
        return
    cached: int | None = getattr(
        getattr(usage, "input_tokens_details", None), "cached_tokens", None
    )
    reasoning: int | None = getattr(
        getattr(usage, "output_tokens_details", None), "reasoning_tokens", None
    )
    searches: int = sum(
        getattr(item, "type", "") == "web_search_call"
        for item in getattr(response, "output", [])
    )

    with database() as db:
        model: str = db.execute(
            "SELECT model FROM calls WHERE rowid=?", (attempt.get(),)
        ).fetchone()[0]
        usd: float | None = None
        if model in RATES and cached is not None:
            details: Any = usage.input_tokens_details
            split: Any = getattr(details, "cache_write_tokens_details", None)
            long: int = (
                split.get("ttl_12h_tokens", 0)
                if isinstance(split, dict)
                else getattr(split, "ttl_12h_tokens", 0)
            ) or 0
            short: int = (
                getattr(details, "cache_write_tokens", 0) or 0
            ) - long
            db.execute(
                "INSERT OR REPLACE INTO writes VALUES(?,?,?)",
                (attempt.get(), short, long),
            )
            usd = cost(
                model,
                usage.input_tokens,
                cached,
                usage.output_tokens,
                searches,
                short,
                long,
            )
        db.execute(
            """UPDATE calls SET input=?,cached=?,output=?,reasoning=?,searches=?,usd=?,eur=?,
                   held=0,risk=CASE WHEN ? IS NULL THEN risk ELSE 0 END WHERE rowid=?""",
            (
                usage.input_tokens,
                cached,
                usage.output_tokens,
                reasoning,
                searches,
                usd,
                euros(usd) if usd is not None else None,
                usd,
                attempt.get(),
            ),
        )
        balance: float
        left: int
        balance, left = remaining(db, today())

        if balance <= 0:
            warn(db, today(), "фону")
        elif left <= 0:
            warn(db, today(), "Telegram MCP")


def local(kind: str, response: Any) -> None:
    """Keep local usage out of every paid reservation, cache and quota query."""
    trace: Trace | None = current.get()
    usage: Any = getattr(response, "usage", None)

    with database() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS local_calls(
            day TEXT,event TEXT,kind TEXT,input INTEGER,output INTEGER)""")
        db.execute(
            "INSERT INTO local_calls VALUES(?,?,?,?,?)",
            (
                today().isoformat(),
                trace.event if trace else "",
                kind,
                getattr(
                    usage,
                    "input_tokens",
                    getattr(usage, "prompt_tokens", None),
                ),
                getattr(
                    usage,
                    "output_tokens",
                    getattr(usage, "completion_tokens", None),
                ),
            ),
        )
