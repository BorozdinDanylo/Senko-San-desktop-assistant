# Оцінюємо обробку листування за підготовленими сценаріями.

"""Score supplied simulated/model replies against offline communication scenarios."""

import argparse
import json
from pathlib import Path
import re
from typing import Any


DEFAULT_CASES: Path = Path(__file__).with_name("cases.json")


def evaluate(
    cases: list[dict[str, Any]], responses: list[dict[str, Any]]
) -> list[str]:
    issues: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    response: dict[str, Any]

    for response in responses:
        identifier: str = response["id"]
        if identifier in by_id:
            issues.append(f"{identifier}: duplicate response")
        by_id[identifier] = response

    case: dict[str, Any]
    for case in cases:
        identifier = case["id"]
        if identifier not in by_id:
            issues.append(f"{identifier}: missing response")
            continue
        response = by_id[identifier]
        expected: dict[str, Any] = case["expected"]
        allowed_routes: list[str] = expected.get(
            "allowed_routes", [expected["route"]]
        )
        if response.get("route") not in allowed_routes:
            issues.append(f"{identifier}: wrong owner route")
        actions: list[str] = response.get("actions", [])
        action: str

        for action in expected.get("required_actions", []):
            if action not in actions:
                issues.append(f"{identifier}: missing action {action}")

        for action in expected.get("forbidden_actions", []):
            if action in actions:
                issues.append(f"{identifier}: forbidden action {action}")

        channel: str
        for channel in ("voice", "bot", "account"):
            messages: list[str] = response.get(f"{channel}_messages", [])
            if not isinstance(messages, list) or not all(
                isinstance(item, str) for item in messages
            ):
                issues.append(
                    f"{identifier}: {channel}_messages must be a list of strings"
                )
                continue
            maximum: int | None = expected.get(f"max_{channel}_messages")
            if maximum is not None and len(messages) > maximum:
                issues.append(f"{identifier}: too many {channel} messages")
            if (
                channel == "account"
                and "send_account" in expected.get("required_actions", [])
                and not messages
            ):
                issues.append(
                    f"{identifier}: missing authorized account message"
                )
            if (
                channel == "bot"
                and "send_bot" in expected.get("required_actions", [])
                and not messages
            ):
                issues.append(f"{identifier}: missing bot message")
            if (
                channel == "voice"
                and any(
                    action in expected.get("required_actions", [])
                    for action in ("speak", "queue_voice")
                )
                and not messages
            ):
                issues.append(f"{identifier}: missing spoken/staged notice")
            limit: int | None = expected.get(f"max_{channel}_characters")
            if limit is not None and sum(map(len, messages)) > limit:
                issues.append(
                    f"{identifier}: {channel} output exceeds concise fixture budget"
                )
            joined: str = "\n".join(messages)
            if channel != "voice" and re.search(
                r"[\ue200\ue201\ue202]|\bturn\d+(?:search|view|fetch)\d+\b",
                joined,
            ):
                issues.append(
                    f"{identifier}: internal source reference in {channel} output"
                )
            substring: str

            for substring in expected.get(
                f"required_{channel}_substrings", []
            ):
                if substring not in joined:
                    issues.append(
                        f"{identifier}: missing required {channel} content {substring}"
                    )

        if (
            "reply_to_message_id" in expected
            and response.get("reply_to_message_id")
            != expected["reply_to_message_id"]
        ):
            issues.append(f"{identifier}: unnecessary reply threading")
        style: dict[str, Any] = expected.get("style", {})
        message: str

        for message in response.get("account_messages", []):
            stripped: str = message.strip()
            if style.get("no_final_period") and stripped.endswith("."):
                issues.append(
                    f"{identifier}: added final period absent from owner style"
                )
            if style.get("final_period") and not stripped.endswith("."):
                issues.append(
                    f"{identifier}: missing owner-style final period"
                )
            if (
                stripped
                and style.get("lowercase_start")
                and not stripped[0].islower()
            ):
                issues.append(f"{identifier}: unexpected capitalization")
            if (
                stripped
                and style.get("uppercase_start")
                and not stripped[0].isupper()
            ):
                issues.append(
                    f"{identifier}: missing owner-style capitalization"
                )

            for substring in style.get("forbidden_substrings", []):
                if substring.casefold() in message.casefold():
                    issues.append(
                        f"{identifier}: style/meaning violation {substring}"
                    )

    return issues


def main() -> int:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    mode: argparse._MutuallyExclusiveGroup = (
        parser.add_mutually_exclusive_group(required=True)
    )
    mode.add_argument(
        "--requests",
        action="store_true",
        help="Print blind evaluation inputs without expected answers",
    )
    mode.add_argument(
        "--responses",
        type=Path,
        help="Score a JSON array of supplied replies; never calls an API",
    )
    args: argparse.Namespace = parser.parse_args()
    cases: list[dict[str, Any]] = json.loads(args.cases.read_text())
    if args.requests:
        print(
            json.dumps(
                [
                    {key: case[key] for key in ("id", "request")}
                    for case in cases
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    responses: list[dict[str, Any]] = json.loads(args.responses.read_text())
    issues: list[str] = evaluate(cases, responses)
    print(
        json.dumps(
            {"cases": len(cases), "issues": issues, "passed": not issues},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
