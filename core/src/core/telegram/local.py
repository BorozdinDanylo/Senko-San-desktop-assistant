# Для особистого листування перевіряємо повноваження за даними каналу
# зв’язку.

"""Isolated correspondence processing. Actions use transport identities and fixed owner grants."""

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from core import meter
from core.clock import owner_now
from core.components.mode import ModeState
from core.components.window import tokens
from core.memory.service import MemoryService
from core.routing import OFF, Qwen
from core.telegram import notes
from core.telegram.rules import Rule, rule
from core.telegram.service import TelegramService
from core.telegram.triage import Delivery, POLICY, bounded
from tools.local import todo


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    notice: str
    observation: str
    matches_task: bool


def signature(scope: Rule) -> str:
    return hashlib.sha256(
        json.dumps(asdict(scope), sort_keys=True).encode()
    ).hexdigest()


def authorized(
    row: dict[str, Any], scope: Rule, service: TelegramService
) -> bool:
    chat: int = row["chat_id"]
    sender: int | None = row.get("sender_id")
    return (
        row["owner_id"] == service.config.owner_id
        and service.config.account_enabled
        and service.account.eligible(chat, sender)
        and scope == rule(chat, sender)
        and not scope.ignore
        and not scope.analyze_only
    )


async def reply(
    service: TelegramService, row: dict[str, Any], scope: Rule
) -> None:
    if (
        not authorized(row, scope, service)
        or not scope.reply
        or scope.executor not in {"qwen", "luna"}
        or scope.review
        or not scope.template
        or row["chat_type"] == "channel"
        or os.getenv("SENKO_ACCOUNT_SEND") != "1"
    ):
        return
    if service.inbox.claim([row], "reply"):
        sent: int = await service.account.send(row["chat_id"], scope.template)
        service.inbox.confirm([row], "reply", sent)


def assessment_input(content: dict[str, Any], limit: int) -> tuple[str, bool]:
    """Preserve the latest follow-up even when the first message fills the context."""
    data: dict[str, Any] = dict(content)
    if tokens(data) <= limit:
        return json.dumps(data, ensure_ascii=False), True
    data.pop("references", None)
    data.pop("notes", None)
    if tokens(data) <= limit:
        return json.dumps(data, ensure_ascii=False), True

    data["abridged"] = True
    messages: list[dict[str, Any]] = content["messages"]
    # За великого потоку повідомлень самі повтори даних відправника
    # можуть заповнити контекст. Стискаємо їх, зберігаючи порядок і межі
    # повідомлень.
    minimum: list[dict[str, Any]] = [
        {"sender_id": row["sender_id"], "text": ""} for row in messages
    ]
    compact: bool = tokens(minimum) > limit // 2
    single: bool = all(
        row["sender_id"] == messages[0]["sender_id"] for row in messages
    )

    if compact:
        if single:
            data["sender_id"] = messages[0]["sender_id"]
        else:
            data["message_fields"] = ["sender_id", "text"]

    width: int = max(1, max(len(row["text"]) for row in messages))

    while width:
        texts: list[str] = [
            row["text"]
            if len(row["text"]) <= width
            else row["text"][:width] + "…"
            for row in messages
        ]
        if compact:
            data["messages"] = (
                texts
                if single
                else [
                    [row["sender_id"], text]
                    for row, text in zip(messages, texts, strict=True)
                ]
            )
        else:
            data["messages"] = [
                {"sender_id": row["sender_id"], "text": text}
                for row, text in zip(messages, texts, strict=True)
            ]
        if tokens(data) <= limit:
            return json.dumps(data, ensure_ascii=False), False
        width = min(width // 2, max(1, limit * 4 // len(messages)))

    raise ValueError("Too many unread messages for one local assessment")


async def process(
    local: Qwen, memory: MemoryService, delivery: Delivery
) -> None:
    service: TelegramService | None = TelegramService.current
    if not service:
        raise ValueError("Missing Telegram transport")
    rows: list[dict[str, Any]] = delivery.payload.get(
        "messages", [delivery.payload]
    )
    # Після збою позначка про сповіщення могла зберегтися до
    # підтвердження вхідних даних. Вона не повинна поглинути нове
    # повідомлення з наступної групи.
    rows = [
        entry
        for entry in rows
        if service.inbox.outcome(entry, "notice") is None
    ]
    if not rows:
        return
    row: dict[str, Any] = rows[0]
    chat: int = row["chat_id"]
    scopes: list[Rule] = [rule(chat, entry.get("sender_id")) for entry in rows]

    if any(scope.ignore for scope in scopes) or any(
        entry.get("owner_id") != service.config.owner_id
        or entry["chat_id"] != chat
        or not service.account.eligible(chat, entry.get("sender_id"))
        for entry in rows
    ):
        return
    channel: bool = row["chat_type"] == "channel"
    scope: Rule = scopes[0] if len(rows) == 1 and not channel else Rule()
    files: dict[str, Path] = notes.paths(memory.root, chat, row["message_id"])
    text: str = "\n".join(entry["text"] for entry in rows)
    matches: list[dict[str, Any]] = await memory.search(
        f"chat_id {chat} {text[:4000]}"
    )
    matches = [
        match
        for match in matches
        if Path(match.get("path", "")).parent.name
        not in {"telegram-chats", "telegram-style"}
        or Path(match["path"]).stem == str(chat)
    ]
    content: dict[str, Any] = {
        "chat": chat,
        "name": row.get("chat_title"),
        "time": owner_now().isoformat(),
        "messages": [
            {
                k: entry.get(k)
                for k in ("sender_id", "sender_name", "sent_at", "text")
            }
            for entry in rows
        ],
        "notes": bounded(notes.read_notes(files), 220),
        "references": bounded(matches, 220),
    }
    prompt: str
    complete: bool
    prompt, complete = assessment_input(content, min(1400, local.context // 3))
    instructions: str = (
        POLICY
        + (notes.RESEARCH[:750] if channel else notes.IMPORTANCE[:750])
        + "\nNo browsing. Empty notice for greetings. For long low priority messages use one short Ukrainian "
        "sentence with whether action is needed. Important: who, what, action and deadline, never invent a date. "
        "Allow travel and preparation (calls 5–10 min, documents 15–30 min, preparation 1–2 hours). "
        "Notice must be shorter than original. Observation: useful durable facts only or empty. For technology "
        "include problem, use, keywords. No private references in observations. matches_task is true only for "
        "an exact match to the following owner-authorized task: "
        + (scope.reply or "NONE")
        + f". Mandatory owner notice: {any(s.notify for s in scopes)}. Return JSON."
    )

    async def infer() -> Any:
        return await local.client.chat.completions.create(
            model=local.model,
            temperature=0,
            max_tokens=384,
            extra_body=OFF,
            messages=[
                {"role": "system", "content": instructions},
                {"role": "user", "content": prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "assessment",
                    "strict": True,
                    "schema": Decision.model_json_schema(),
                },
            },
        )

    response: Any = await local.background(infer)
    meter.local("account", response)
    if response.choices[0].finish_reason != "stop":
        raise ValueError("Incomplete assessment")
    decision: Decision = Decision.model_validate_json(
        response.choices[0].message.content
    )
    if any(
        rule(chat, entry.get("sender_id")) != grant
        for entry, grant in zip(rows, scopes)
    ):
        return

    if complete and decision.observation:
        origin: str = f"{chat}/{row['message_id']} {row.get('sent_at', '')}"
        if channel:
            link: re.Match[str] | None = re.search(r"https?://[^\s<>]+", text)
            if link:
                url: str = link.group().rstrip(".,)")
                key: str = hashlib.sha256(url.encode()).hexdigest()
                files["technology"] = files["technology"].with_name(
                    key + ".md"
                )
                if not files["technology"].exists():
                    notes.save_note(
                        files,
                        "technology",
                        f"Unverified · {url}\n{decision.observation}",
                        origin,
                    )
        else:
            notes.save_note(files, "context", decision.observation, origin)
    if any(s.analyze_only for s in scopes):
        return
    notice: str = decision.notice.strip()

    if (
        complete
        and scope.reply
        and decision.matches_task
        and authorized(row, scope, service)
    ):
        if (
            scope.executor == "luna"
            and os.getenv("SENKO_ACCOUNT_TASKS") == "1"
        ):
            key = f"{row['owner_id']}:{chat}:{row['message_id']}"
            task: dict[str, Any] = await todo(
                "add",
                description=f"Telegram draft for owner review {key}",
                priority="high",
                effort="unknown",
                notes=f"telegram-review {key} {signature(scope)}",
            )
            if task.get("id") or task.get("duplicate"):
                ModeState.review_pending = True
                ModeState.wake_for_event()
        elif scope.executor == "qwen":
            if scope.review and scope.template:
                notice += f" Чернетка для перевірки: {scope.template}"
            else:
                await reply(service, row, scope)
    if not notice and any(s.notify for s in scopes):
        notice = f"Нове повідомлення від {row.get('sender_name') or row.get('chat_title')}."
    if notice:
        await delivery.notify(rows, notice)


async def review(client: Any, task_id: str, marker: str) -> None:
    """Luna receives only the explicitly scoped text, never an attachment or the general tool registry."""
    from senko import SENKO_MODEL_NAME, SENKO_REASONING_MODE

    service: TelegramService | None = TelegramService.current
    if not service:
        return
    _, key, digest = marker.split()
    row: dict[str, Any] | None = service.inbox.account_row(key)
    if not row:
        raise ValueError("Missing Telegram source")
    scope: Rule = rule(row["chat_id"], row.get("sender_id"))

    if (
        signature(scope) != digest
        or scope.executor != "luna"
        or not scope.reply
        or not authorized(row, scope, service)
        or os.getenv("SENKO_ACCOUNT_TASKS") != "1"
    ):
        await todo(
            "update",
            id=task_id,
            status="blocked",
            reason="Telegram grant changed",
        )
        return
    outcome: tuple[str | None] | None = service.inbox.outcome(row, "draft")

    if outcome is None:
        instructions: str = (
            POLICY
            + "Prepare a Ukrainian draft for the owner to review. Respect preparation "
            "time, flag expired deadlines and missing facts. Do not claim delivery. Task: "
            + scope.reply
            + " Template: "
            + scope.template
        )
        prompt: str = bounded(
            {
                "sent": row.get("sent_at"),
                "now": owner_now().isoformat(),
                "text": row["text"],
            },
            1800,
        )
        meter.activate(meter.Trace("account"))
        meter.begin(
            "telegram_review",
            SENKO_MODEL_NAME,
            inputs=2000 + len(instructions),
            outputs=2048,
        )
        response: Any = await client.responses.create(
            model=SENKO_MODEL_NAME,
            reasoning=SENKO_REASONING_MODE,
            instructions=instructions,
            input=prompt,
            max_output_tokens=2048,
        )
        meter.finish(response)
        if response.status != "completed" or not response.output_text.strip():
            raise ValueError("Missing draft")
        if (
            not authorized(row, scope, service)
            or os.getenv("SENKO_ACCOUNT_TASKS") != "1"
        ):
            await todo(
                "update",
                id=task_id,
                status="blocked",
                reason="Telegram grant revoked",
            )
            return
        if service.inbox.claim([row], "draft"):
            ids: list[int] = await service.bot.send(
                "Чернетка для перевірки\n" + response.output_text, None
            )
            service.inbox.confirm([row], "draft", ids)
    elif outcome[0] is None:
        await todo(
            "update",
            id=task_id,
            status="blocked",
            reason="Check ambiguous Telegram delivery",
        )
        return
    await reply(service, row, scope)
    sent: tuple[str | None] | None = service.inbox.outcome(row, "reply")
    if sent is not None and sent[0] is None:
        await todo(
            "update",
            id=task_id,
            status="blocked",
            reason="Check ambiguous Telegram reply",
        )
        return
    await todo("update", id=task_id, status="completed")
