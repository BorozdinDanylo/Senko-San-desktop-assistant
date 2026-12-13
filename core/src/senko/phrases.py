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
