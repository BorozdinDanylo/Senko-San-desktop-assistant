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


def rule(chat: int, sender: int | None) -> Rule:
    try:
        scopes: dict[str, Any] = json.loads(os.getenv("SENKO_MCP_RULES", "{}"))
        group: dict[str, Any] = scopes.get(str(chat), {})
        specific: dict[str, Any] = group.get("senders", {}).get(str(sender), {})
        active: dict[str, Any] = specific or group
        reply: str = active.get("reply", "")
        if not isinstance(reply, str) or set(active) - {"ignore", "notify", "reply", "senders"}:
            return Rule()
        notify: bool = active.get("notify") is True
        ignore: bool = active.get("ignore") is True and not notify and not reply
        if not sender and group.get("senders"):
            return Rule()
        return Rule(ignore, notify, reply)
    except (ValueError, AttributeError, TypeError):
        logging.getLogger(__name__).warning("Invalid SENKO_MCP_RULES, evaluating without grants")
        return Rule()
