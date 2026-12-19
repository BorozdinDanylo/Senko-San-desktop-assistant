"""Find a speakable prefix without changing the model text saved in history."""
import re


_BOUNDARY: re.Pattern[str] = re.compile(r"[.!?…]+(?=\s|$)|[,;:]\s+|\s+—\s+")
_ABBREVIATION: re.Pattern[str] = re.compile(
    r"(?:^|\s)(?:[а-яіїєґa-z]|вул|просп|обл|ім|тис|млн|млрд|рр|ст|напр|див|проф|акад|"
    r"грн|коп|км|см|мм|год|хв|сек|англ|укр|etc|mr|mrs|dr|vs|e\.g|i\.e)$", re.IGNORECASE,
)


def boundary(text: str, minimum: int = 80) -> int | None:
    match: re.Match[str]
    for match in _BOUNDARY.finditer(text):
        sign: str = match[0]
        if sign[0] in ".!?…":
            if sign == ".":
                prefix: str = text[:match.start()]
                if _ABBREVIATION.search(prefix) or (match.end() == len(text) and prefix[-1:].isdigit()):
                    continue
            return match.end()
        if match.start() >= minimum:
            return match.end()
    return None

_HOURS: tuple[str, ...] = (
    "нульова", "перша", "друга", "третя", "четверта", "п’ята", "шоста", "сьома", "восьма",
    "дев’ята", "десята", "одинадцята", "дванадцята", "тринадцята", "чотирнадцята",
    "п’ятнадцята", "шістнадцята", "сімнадцята", "вісімнадцята", "дев’ятнадцята",
    "двадцята", "двадцять перша", "двадцять друга", "двадцять третя",
)
_MINUTES: tuple[str, ...] = (
    "нуль", "одна", "дві", "три", "чотири", "п’ять", "шість", "сім", "вісім", "дев’ять",
    "десять", "одинадцять", "дванадцять", "тринадцять", "чотирнадцять", "п’ятнадцять",
    "шістнадцять", "сімнадцять", "вісімнадцять", "дев’ятнадцять",
)
_TENS: tuple[str, ...] = ("", "", "двадцять", "тридцять", "сорок", "п’ятдесят")


def spoken_clock(hour: int, minute: int) -> str:
    if minute == 0:
        return "опівніч" if hour == 0 else f"рівно {_HOURS[hour]} година"
    ones: int = minute % 10
    count: str = _MINUTES[minute] if minute < 20 else _TENS[minute // 10]
    if minute >= 20 and ones:
        count += " " + _MINUTES[ones]
    unit: str = "хвилин"
    if not 11 <= minute <= 14:
        if ones == 1:
            unit = "хвилина"
        elif 2 <= ones <= 4:
            unit = "хвилини"
    return f"{_HOURS[hour]} година {count} {unit}"
