# Зіставляємо явний намір власника з фактичним результатом локальної
# дії.

"""Recognize narrow, explicit owner requests and check local results independently of model prose."""

from datetime import datetime, timedelta
import json
import re
from typing import Any
from zoneinfo import ZoneInfo

from core.clock import default_timezone, owner_now
from senko.phrases import spoken_number


_PREFIX: re.Pattern[str] = re.compile(
    r"^(?:(?:сен[ь]?ко|сенка)[, ]+)?(?:будь ласка[, ]+)?"
)
_OPERATORS: dict[str, str] = {
    "помножити на": "*",
    "поділити на": "/",
    "плюс": "+",
    "мінус": "-",
    "×": "*",
    "÷": "/",
}
_NUMBER: str = r"-?\d+(?:[.,]\d+)?"
_EXPRESSION: re.Pattern[str] = re.compile(
    rf"(?:скільки (?:буде|це)|порахуй|обчисли)?\s*({_NUMBER})\s*"
    rf"([+*/×÷-]|помножити на|поділити на|плюс|мінус)\s*({_NUMBER})[?!.]*"
)
_WRITES: tuple[tuple[str, str], ...] = (
    (
        "time_create_timer",
        r"(?:постав|встанови|запусти|увімкни|створи) таймер\b(?: на\b)?|нагадай (?:мені )?через\b",
    ),
    (
        "time_create_alarm",
        r"(?:постав|встанови|створи) будильник\b(?: на\b)?|нагадай (?:мені )?(?:на )?(?:завтра|сьогодні)\b",
    ),
    (
        "todo_create",
        r"(?:додай|запиши|створи|постав) (?:мені )?(?:(?:у|в|до) спис(?:ок|ку) )?(?:завдання|завдань|задачу|справ)\b",
    ),
    ("memory_create", r"запам[’'ʼ]?ятай\b"),
)
UNCONFIRMED: str = (
    "Не отримала підтвердження дії. Перед повтором варто перевірити результат."
)


def request_body(text: str) -> str:
    return _PREFIX.sub("", " ".join(text.casefold().split()))


def simple_expression(text: str) -> str | None:
    match: re.Match[str] | None = _EXPRESSION.fullmatch(request_body(text))
    if not match:
        return None
    operator: str = _OPERATORS.get(match[2], match[2])
    return f"{match[1]} {operator} {match[3]}".replace(",", ".")


def requested_write(text: str) -> str:
    body: str = request_body(text)
    name: str
    pattern: str

    for name, pattern in _WRITES:
        if re.match(pattern, body):
            return name

    return ""


def missing_details(text: str) -> bool:
    body: str = request_body(text)
    name: str
    pattern: str

    for name, pattern in _WRITES:
        match: re.Match[str] | None = re.match(pattern, body)
        if match:
            details: str = body[match.end() :].strip(" ,.!?:…")
            if any(
                requested_write(part)
                for part in re.split(r"(?:[.!;]| (?:і|та|потім))\s+", details)[
                    1:
                ]
            ):
                return True

            if name == "time_create_alarm" and not re.search(
                r"\b(?:об? \w+|\d{1,2}:\d{2}|опівдні|опівночі|пів (?:на|після) \w+|\w+ (?:ранку|вечора|дня|ночі))\b",
                details,
            ):
                return True
            return details in {
                "",
                "це",
                "те",
                "ось це",
                "той",
                "той там",
                "щось",
                "будь ласка",
            }

    return True


def calendar_hint(now: datetime) -> str:
    tomorrow: str = (now.date() + timedelta(days=1)).isoformat()
    return (
        f"\nLocal time {now.isoformat(timespec='minutes')}. Tomorrow {tomorrow}. "
        "Use local ISO time and zone=null unless the owner requested another timezone."
    )


_DURATIONS: dict[str, int] = {spoken_number(str(i)): i for i in range(1, 61)}
_DURATIONS.update({"одну": 1, "одна": 1, "дві": 2})
_HOURS: tuple[str, ...] = (
    "нульовій",
    "першій",
    "другій",
    "третій",
    "четвертій",
    "п’ятій",
    "шостій",
    "сьомій",
    "восьмій",
    "дев’ятій",
    "десятій",
    "одинадцятій",
    "дванадцятій",
)
_ALARM_HOURS: tuple[str, ...] = (
    "нульову",
    "першу",
    "другу",
    "третю",
    "четверту",
    "п’яту",
    "шосту",
    "сьому",
    "восьму",
    "дев’яту",
    "десяту",
    "одинадцяту",
    "дванадцяту",
)


def _timer_seconds(body: str) -> int | None:
    match: re.Match[str] | None = re.search(
        r"(?:таймер на|через) ([\w’]+(?: [\w’]+)?) (секунд|хвилин|годин)[ауи]?\b",
        body,
    )
    if not match or re.search(
        r"секунд|хвилин|годин|половин", body[match.end() :]
    ):
        return None
    count: int | None = (
        int(match[1]) if match[1].isdecimal() else _DURATIONS.get(match[1])
    )
    return (
        count * {"секунд": 1, "хвилин": 60, "годин": 3600}[match[2]]
        if count is not None
        else None
    )


def _wall_clock(body: str) -> tuple[int, int] | None:
    if "опівдні" in body:
        return 12, 0
    if "опівночі" in body:
        return 0, 0
    numeric: re.Match[str] | None = re.search(
        r"\b(?:об?|на|завтра|сьогодні) (\d{1,2}):(\d{2})\b", body
    )
    if numeric:
        return int(numeric[1]), int(numeric[2])
    spoken: re.Match[str] | None = re.search(
        r"\b(?:об?|на) ([\w’]+) (ранку|дня|вечора|ночі)\b", body
    )
    if not spoken:
        return None
    hour: int

    if spoken[1].isdecimal() and len(spoken[1]) <= 2:
        hour = int(spoken[1])
    elif spoken[1] in _HOURS:
        hour = _HOURS.index(spoken[1])
    elif spoken[1] in _ALARM_HOURS:
        hour = _ALARM_HOURS.index(spoken[1])
    else:
        return None
    if hour > 12:
        raise ValueError("Invalid 12-hour time")
    return hour % 12 + (12 if spoken[2] in {"дня", "вечора"} else 0), 0


def check_schedule(
    text: str, name: str, args: dict[str, Any], now: datetime
) -> None:
    """Do not silently turn a one-off request into a repeated or expired event."""
    body: str = request_body(text).replace("'", "’").replace("ʼ", "’")
    if (
        args.get("repeat") or args.get("repeat_seconds") is not None
    ) and not re.search(
        r"щодн|щоде|кожн|щотиж|повтор|щогод|щохвил|щопонед|щовівтор|щосеред|щочетвер|щоп[’ʼ]?ятниц|щосубот|щонеділ",
        body,
    ):
        raise ValueError("No requested recurrence")

    if name == "time_create_timer":
        seconds: int | None = _timer_seconds(body)
        if seconds is not None and seconds != args["seconds"]:
            raise ValueError("Timer duration differs from the request")
        return
    owner_zone: str = default_timezone()
    zone: str = args.get("zone") or owner_zone

    if re.search(r"київськ\w* час|за києвом|europe/(?:kiev|kyiv)", body):
        if zone not in {"Europe/Kyiv", "Europe/Kiev"}:
            raise ValueError("Expected Kyiv time")
    elif re.search(r"берлінськ\w* час|за берліном|europe/berlin", body):
        if zone != "Europe/Berlin":
            raise ValueError("Expected Berlin time")
    elif re.search(r"\butc\b", body):
        if zone not in {"UTC", "Etc/UTC"}:
            raise ValueError("Expected UTC")
    elif (
        zone != owner_zone
        and zone.casefold() not in body
        and not re.search(
            r"за \w+ часом|часов\w* пояс|за часом \w+",
            body,
        )
    ):
        raise ValueError("Unexpected timezone")
    at: datetime = datetime.fromisoformat(args["at"])
    if at.tzinfo is None:
        at = at.replace(tzinfo=ZoneInfo(zone))
    # Порівнюємо моменти часу, адже вказане зміщення може відрізнятися
    # від часового поясу системи.
    if at.timestamp() <= owner_now().timestamp():
        raise ValueError("Alarm is already in the past")
    wall: datetime = at.astimezone(ZoneInfo(zone))
    clock: tuple[int, int] | None = _wall_clock(body)
    if clock and (wall.hour, wall.minute) != clock:
        raise ValueError("Alarm time differs from the requested time")
    day: re.Match[str] | None = re.search(r"\b(сьогодні|завтра)\b", body)

    if day:
        expected: datetime = now.astimezone(ZoneInfo(zone)) + timedelta(
            days=int(day[1] == "завтра")
        )
        if wall.date() != expected.date():
            raise ValueError("Alarm day differs from the requested day")


def confirmed_action(name: str, output: str) -> str:
    result: dict[str, Any] = json.loads(output)
    if result.get("success") is not True:
        return UNCONFIRMED
    value: str = result["result"]

    if name == "memory_create":
        if value.startswith("Already stored in "):
            return "Цей запис уже є в пам’яті."
        return (
            "Запам’ятала."
            if re.fullmatch("[0-9a-f]{64}", value)
            else UNCONFIRMED
        )
    details: dict[str, Any] = json.loads(value)

    if name == "todo_create":
        if details.get("duplicate"):
            return "Таке завдання вже є у списку."
        return (
            "Додала завдання до списку."
            if details.get("id") and details.get("task")
            else UNCONFIRMED
        )
    if not details.get("schedule_id"):
        return UNCONFIRMED
    return (
        "Таймер запущено."
        if name == "time_create_timer"
        else "Нагадування встановлено."
    )
