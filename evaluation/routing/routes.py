# Зіставляємо очікувані й фактичні маршрути запитів на синтетичних
# прикладах.

"""Synthetic loopback diagnostic. Run with a disposable SENKO_USAGE_DB."""

import argparse
import asyncio
from collections import Counter
import math
from pathlib import Path
from time import perf_counter
from typing import Any

from core.routing import OFF, Qwen, Route


async def main(cases: Path) -> None:
    local: Qwen = Qwen()
    counts: Counter[tuple[Route, Route]] = Counter()
    latency: list[float] = []
    first: list[float] = []
    lengths: list[int] = []
    line: str

    async with local.client:
        for line in cases.read_text().splitlines():
            expected: str
            text: str
            expected, text = line.split("\t")
            start: float = perf_counter()
            route: Route = await local.classify(text)
            latency.append(1000 * (perf_counter() - start))
            counts[Route(expected), route] += 1
            if expected != route:
                print(expected, route, text)

            if route == Route.LOCAL and expected == Route.LOCAL:
                stream: Any = await local.client.responses.create(
                    model=local.model,
                    input=[
                        {
                            "role": "system",
                            "content": Path("local_prompt.md").read_text(),
                        },
                        {"role": "user", "content": text},
                    ],
                    temperature=0,
                    extra_body=OFF,
                    stream=True,
                    max_output_tokens=256,
                )
                answer: str = ""
                event: Any

                async for event in stream:
                    if (
                        event.type == "response.output_text.delta"
                        and event.delta
                    ):
                        if not answer:
                            first.append(1000 * (perf_counter() - start))
                        answer += event.delta

                assert answer and "<think>" not in answer
                lengths.append(len(answer))

    row: Route
    for row in Route:
        print(row, [counts[row, col] for col in Route])

    print(
        "false local",
        sum(counts[r, Route.LOCAL] for r in Route if r != Route.LOCAL),
        "extra paid",
        sum(counts[Route.LOCAL, r] for r in Route if r != Route.LOCAL),
    )
    values: list[float] | list[int]

    for values in (latency, first, lengths):
        print(
            "first sample, p50, p95",
            values[0],
            *(
                sorted(values)[math.ceil(len(values) * p) - 1]
                for p in (0.5, 0.95)
            ),
        )


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "cases",
        nargs="?",
        type=Path,
        default=Path(__file__).with_suffix(".tsv"),
    )
    asyncio.run(main(parser.parse_args().cases))
