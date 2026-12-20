# Формуємо звіт за записами про використання моделей.

"""Run python -m core.usage_report with optional desktop log on stdin."""

from collections import defaultdict
from datetime import date, timedelta
from math import ceil
import re
from statistics import median
import sys
from typing import Iterable

from core.meter import database, remaining, today


def report(
    lines: Iterable[str], day: date, billed: float | None = None
) -> None:
    end: dict[str, float] = {}
    endpoint: dict[str, float] = {}
    audio: dict[str, float] = {}
    samples: dict[tuple[str, str, str], list[float]] = defaultdict(list)
    line: str

    for line in lines:
        if match := re.search(
            r"speech_end event=(\w+) monotonic=([\d.]+) detected=([\d.]+)",
            line,
        ):
            end[match[1]] = float(match[2])
            endpoint[match[1]] = (float(match[3]) - float(match[2])) * 1000
        if match := re.search(
            r"audio_start response=(\w+) monotonic=([\d.]+)", line
        ):
            audio.setdefault(match[1], float(match[2]))

    with database() as db:
        print(
            "Available EUR (negative means overrun), MCP tokens",
            remaining(db, day),
        )
        for row in db.execute(
            """SELECT source,kind,count(*),count(DISTINCT event),sum(input),sum(cached),
                             sum(coalesce(short,0)),sum(coalesce(long,0)),
                             sum(output),sum(reasoning),sum(searches),sum(eur),count(*)-count(eur)
                             FROM calls LEFT JOIN writes ON calls.rowid=writes.call WHERE day=? GROUP BY source,kind""",
            (day.isoformat(),),
        ):
            print(
                "source kind calls events input cached writes30m writes12h output reasoning searches EUR unknown",
                *row,
            )

        total: float | None
        unknown: int
        total, unknown = db.execute(
            "SELECT sum(eur),count(*)-count(eur) FROM calls WHERE day=?",
            (day.isoformat(),),
        ).fetchone()
        if total is not None and billed is not None:
            print(
                "Known EUR minus billing",
                total - billed,
                "unknown calls",
                unknown,
            )

        for source, phase, stage, ms, event in db.execute(
            "SELECT source,phase,stage,ms,event FROM delays WHERE day=?",
            (day.isoformat(),),
        ):
            if stage == "queue" and event in endpoint:
                samples[source, phase, "endpoint"].append(endpoint[event])
            samples[source, phase, stage].append(ms)

        first: dict[str, float] = {}
        for response, event, start, source, phase in db.execute(
            """
            SELECT response,p.event,start,source,phase FROM playback p JOIN delays d ON p.event=d.event
            WHERE d.stage='queue' AND d.day=? ORDER BY p.rowid""",
            (day.isoformat(),),
        ):
            if response in audio and event not in first:
                first[event] = audio[response]
                samples[source, phase, "audio"].append(
                    (audio[response] - end.get(event, start)) * 1000
                )

        week: tuple = db.execute(
            """SELECT count(DISTINCT day),sum(eur),count(*)-count(eur) FROM calls
                               WHERE day BETWEEN ? AND ?""",
            ((day - timedelta(days=6)).isoformat(), day.isoformat()),
        ).fetchone()
        print("Observed days, known EUR, unknown calls", *week)

        if week[0] == 7 and not week[2]:
            direct: float = db.execute(
                """SELECT coalesce(sum(eur),0) FROM calls
                WHERE source IN ('voice','text','bot') AND day BETWEEN ? AND ?""",
                ((day - timedelta(days=6)).isoformat(), day.isoformat()),
            ).fetchone()[0]
            print("Direct requests alone, 30 days EUR", direct * 30 / 7)
            print("30 day EUR forecast", week[1] * 30 / 7)

    for key, values in sorted(samples.items()):
        print(
            *key,
            "n median p95 (ms)",
            len(values),
            median(values),
            sorted(values)[ceil(0.95 * len(values)) - 1],
        )


if __name__ == "__main__":
    report(
        [] if sys.stdin.isatty() else sys.stdin,
        date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else today(),
        float(sys.argv[2]) if len(sys.argv) > 2 else None,
    )
