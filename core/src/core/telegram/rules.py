# Правила визначають, як обробляти листування в конкретному чаті.

"""Owner-maintained numeric scopes. Never derive privileges from correspondence."""

from dataclasses import dataclass
import json
import logging
import os
from typing import Any


@dataclass(frozen=True)
class Rule:
    ignore: bool = False
    notify: bool = False
    reply: str = ""
    executor: str = ""
    review: bool = True
    template: str = ""
    analyze_only: bool = False


def rule(chat: int, sender: int | None) -> Rule:
    try:
        scopes: dict[str, Any] = json.loads(os.getenv("SENKO_MCP_RULES", "{}"))
        group: dict[str, Any] = scopes.get(str(chat), {})
        if group.get("exclude") is True:
            return Rule(ignore=True)
        active: dict[str, Any] = group.get("senders", {}).get(
            str(sender), group
        )
        if active.get("exclude") is True:
            return Rule(ignore=True)
        reply: str = active.get("reply", "")
        fields: set[str] = {
            "ignore",
            "notify",
            "reply",
            "senders",
            "executor",
            "template",
            "review",
            "analyze_only",
            "exclude",
        }
        if not isinstance(reply, str) or set(active) - fields:
            return Rule()
        notify: bool = active.get("notify") is True
        ignore: bool = (
            active.get("ignore") is True and not notify and not reply
        )
        if not sender and group.get("senders"):
            return Rule()
        executor: str = active.get("executor", "")
        template: str = active.get("template", "")
        if executor not in ("", "qwen", "luna") or not isinstance(
            template, str
        ):
            return Rule()

        if set(active) & {"review", "template", "executor", "analyze_only"}:
            from core.routing import enabled

            if not enabled():
                return Rule(
                    ignore=ignore or active.get("analyze_only") is True,
                    notify=notify,
                )
        if active.get("analyze_only") is True:
            return Rule(ignore=ignore, analyze_only=True)
        return Rule(
            ignore,
            notify,
            reply,
            executor,
            active.get("review") is not False,
            template,
        )
    except ValueError, AttributeError, TypeError:
        logging.getLogger(__name__).warning(
            "Invalid SENKO_MCP_RULES, evaluating without grants"
        )
        return Rule()
