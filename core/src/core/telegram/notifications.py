# Сповіщення про непрочитані повідомлення групуємо за чатами.

from datetime import datetime, timezone
from time import monotonic
from typing import Any

from telethon import TelegramClient, functions, types, utils


class TelegramNotifications:
    def __init__(self, client: TelegramClient) -> None:
        self.client: TelegramClient = client
        self.expires: float = 0
        self.settings: dict[int | str, datetime | None] = {}
        self.folders: list[Any] | None = None

    async def invalidate(self, update: Any) -> None:
        self.expires = 0

    async def delay(self, event: Any) -> int | None:
        if monotonic() >= self.expires:
            self.settings.clear()
            self.folders = None
            self.expires = monotonic() + 60

        chat_id: int = event.chat_id
        category: str = (
            "groups"
            if event.is_group
            else "broadcasts"
            if event.is_channel
            else "users"
        )

        if chat_id not in self.settings:
            peer: Any = await event.get_input_chat()
            settings: Any = await self.client(
                functions.account.GetNotifySettingsRequest(
                    types.InputNotifyPeer(peer)
                )
            )
            self.settings[chat_id] = settings.mute_until

        until: datetime | None = self.settings[chat_id]

        if until is None:
            if category not in self.settings:
                default: Any = {
                    "groups": types.InputNotifyChats,
                    "broadcasts": types.InputNotifyBroadcasts,
                    "users": types.InputNotifyUsers,
                }[category]()
                settings = await self.client(
                    functions.account.GetNotifySettingsRequest(default)
                )
                self.settings[category] = settings.mute_until
            until = self.settings[category]

        muted: bool = until is not None and until > datetime.now(timezone.utc)
        priority: int = 0 if category == "broadcasts" else 60

        if self.folders is None:
            result: Any = await self.client(
                functions.messages.GetDialogFiltersRequest()
            )
            self.folders = [
                folder
                for folder in result.filters
                if getattr(getattr(folder, "title", None), "text", None)
                == "Senko"
            ]

        folder: Any

        for folder in self.folders:
            if any(
                utils.get_peer_id(item) == chat_id
                for item in getattr(folder, "exclude_peers", [])
            ):
                continue
            if any(
                utils.get_peer_id(item) == chat_id
                for item in folder.pinned_peers + folder.include_peers
            ):
                return priority
            if not isinstance(folder, types.DialogFilter) or (
                muted and folder.exclude_muted
            ):
                continue

            kind: str = category
            if category == "users":
                user: Any = await event.get_chat()
                kind = (
                    "bots"
                    if user.bot
                    else "contacts"
                    if user.contact
                    else "non_contacts"
                )
            if not getattr(folder, kind):
                continue

            if folder.exclude_archived or folder.exclude_read:
                peer = await event.get_input_chat()
                response: Any = await self.client(
                    functions.messages.GetPeerDialogsRequest(
                        [types.InputDialogPeer(peer)]
                    )
                )
                dialog: Any = response.dialogs[0]
                if folder.exclude_archived and dialog.folder_id == 1:
                    continue
                if folder.exclude_read and not (
                    dialog.unread_count or dialog.unread_mark
                ):
                    continue
            return priority

        return None if muted or category == "broadcasts" else 300
