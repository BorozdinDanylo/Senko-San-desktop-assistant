# Вимірюємо час до першої природної межі фрази.

"""Measure natural clause boundaries without changing Senko's delivery policy."""

import argparse
import asyncio
from time import monotonic

from dotenv import dotenv_values
from fishaudio.client import AsyncFishAudio
from senko.phrases import boundary


def first_clause(text: str, minimum: int = 80) -> str:
    return text[: boundary(text, minimum)]


async def main() -> None:
    config: dict[str, str | None] = dotenv_values(".env")
    voice: AsyncFishAudio = AsyncFishAudio(api_key=config["SENKO_SAN_API_KEY"])
    text: str = (
        "У м. Київ о 12:45 температура становила 23,5 градуса, а відстань до наступної станції була 3.14 км, "
        "тому для подорожі можна вибрати ранковий потяг і залишити трохи більше часу на прогулянку "
        "містом перед зустріччю з друзями у парку біля вокзалу."
    )

    try:
        phrase: str
        for phrase in [text, first_clause(text), first_clause(text), text]:
            start: float = monotonic()
            await voice.tts.convert(
                text=phrase,
                reference_id=config["SENKO_SAN_VOICE_ID"],
                model="s2.1-pro-free",
                format="wav",
            )
            print(
                "characters",
                len(phrase),
                "seconds",
                round(monotonic() - start, 3),
                flush=True,
            )
    finally:
        await voice.close()


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Send four artificial phrases to Fish Audio",
    )
    parser.parse_args()
    asyncio.run(main())
