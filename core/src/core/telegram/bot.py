# Бот приймає запити власника й надсилає текстові та графічні відповіді.

import asyncio
from collections.abc import Awaitable, Callable
import io
import json
import logging
from pathlib import Path
from typing import Any, BinaryIO

import httpx

from core.telegram.config import TelegramConfig
from core.telegram.inbox import TelegramInbox
from core.telegram.media import MAX_VOICE_BYTES


logger: logging.Logger = logging.getLogger(__name__)


class TelegramBot:
    def __init__(
        self,
        config: TelegramConfig,
        inbox: TelegramInbox,
        transcribe: Callable[[bytes], Awaitable[str]],
    ) -> None:
        self.config: TelegramConfig = config
        self.inbox: TelegramInbox = inbox
        self.transcribe: Callable[[bytes], Awaitable[str]] = transcribe
        self.http: httpx.AsyncClient = httpx.AsyncClient(timeout=45)
        self.bot_id: int | None = None
        self.identity: str = config.bot_token.partition(":")[0]
        self.offset_key: str = f"bot_offset:{self.identity}"

    async def call(self, method: str, **parameters: Any) -> Any:
        try:
            response: httpx.Response = await self.http.post(
                f"https://api.telegram.org/bot{self.config.bot_token}/{method}",
                json=parameters,
            )
            data: dict[str, Any] = response.json()
            if not response.is_success or not data.get("ok"):
                raise RuntimeError(
                    f"Telegram Bot API {method} failed (status {response.status_code})"
                )
            return data["result"]
        except httpx.HTTPError:
            # Текст винятку HTTPX містить URL із токеном бота.
            raise RuntimeError(
                f"Telegram Bot API {method} connection failed"
            ) from None

    def authorized(self, message: dict[str, Any]) -> bool:
        return (
            message.get("from", {}).get("id") == self.config.owner_id
            and message.get("chat", {}).get("type") == "private"
            and message.get("chat", {}).get("id") == self.config.owner_id
        )

    def receive(self, update: dict[str, Any]) -> None:
        offset: int = update["update_id"] + 1
        message: dict[str, Any] = update.get("message", {})
        if self.authorized(message):
            self.inbox.add(
                "bot",
                f"{self.identity}:{update['update_id']}",
                {**message, "_bot_id": self.identity},
                offset,
                self.offset_key,
            )
        else:
            self.inbox.set_offset(offset, self.offset_key)

    async def run(self) -> None:
        while True:
            try:
                if self.bot_id is None:
                    self.bot_id = (await self.call("getMe"))["id"]
                updates: list[dict[str, Any]] = await self.call(
                    "getUpdates",
                    offset=self.inbox.offset(self.offset_key),
                    timeout=30,
                    allowed_updates=["message"],
                )

                for update in updates:
                    self.receive(update)
            except Exception as error:
                logger.warning(
                    "Telegram bot polling failed (%s); retrying",
                    type(error).__name__,
                )
                await asyncio.sleep(5)

    async def voice_text(self, voice: dict[str, Any]) -> str:
        if voice.get("file_size", 0) > MAX_VOICE_BYTES:
            return "[Voice message exceeds the 20 MiB download limit.]"
        file: dict[str, Any] = await self.call(
            "getFile", file_id=voice["file_id"]
        )
        audio: io.BytesIO = io.BytesIO()

        try:
            async with self.http.stream(
                "GET",
                f"https://api.telegram.org/file/bot{self.config.bot_token}/{file['file_path']}",
            ) as response:
                if not response.is_success:
                    raise RuntimeError("Telegram voice download failed")
                async for chunk in response.aiter_bytes():
                    if audio.tell() + len(chunk) > MAX_VOICE_BYTES:
                        return "[Voice message exceeds the 20 MiB download limit.]"
                    audio.write(chunk)
        except httpx.HTTPError:
            raise RuntimeError(
                "Telegram voice download connection failed"
            ) from None

        return await self.transcribe(audio.getvalue())

    async def image(self, message: dict[str, Any]) -> bytes | None:
        from core.telegram.media import MAX_IMAGE_BYTES

        photos: list[dict[str, Any]] = message.get("photo", [])
        sticker: dict[str, Any] = message.get("sticker", {})
        attachment: dict[str, Any] = (
            photos[-1]
            if photos
            else (
                sticker.get("thumbnail", {})
                if sticker.get("is_animated") or sticker.get("is_video")
                else sticker
            )
        )
        if not attachment:
            return None
        if attachment.get("file_size", 0) > MAX_IMAGE_BYTES:
            raise ValueError("Telegram image exceeds the 20 MiB limit")
        file: dict[str, Any] = await self.call(
            "getFile", file_id=attachment["file_id"]
        )
        data: bytearray = bytearray()

        try:
            async with self.http.stream(
                "GET",
                f"https://api.telegram.org/file/bot{self.config.bot_token}/{file['file_path']}",
            ) as response:
                if not response.is_success:
                    raise RuntimeError("Telegram image download failed")
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                        raise ValueError(
                            "Telegram image exceeds the 20 MiB limit"
                        )
                    data.extend(chunk)
        except httpx.HTTPError:
            raise RuntimeError(
                "Telegram image download connection failed"
            ) from None

        return bytes(data)

    async def text(self, message: dict[str, Any]) -> str:
        content: str = message.get("text") or message.get("caption") or ""
        if "voice" in message:
            content = "[Voice transcription]\n" + await self.voice_text(
                message["voice"]
            )
        if not content:
            content = "[Non-text attachment received; this attachment type is not decoded.]"
        return content

    async def send(
        self, text: str, reply_to_message_id: int | None = None
    ) -> list[int]:
        from core.telegram.citations import render_links

        if not self.config.bot_enabled:
            raise RuntimeError("Telegram bot is not configured")
        text = render_links(text)
        if not text.strip():
            raise ValueError("Message text must not be empty")
        ids: list[int] = []
        # Навіть якщо кожен символ займає дві кодові одиниці UTF-16,
        # 2000 символів укладаються в ліміт 4096.
        for start in range(0, len(text), 2000):
            parameters: dict[str, Any] = {
                "chat_id": self.config.owner_id,
                "text": text[start : start + 2000],
            }
            if reply_to_message_id is not None:
                parameters["reply_parameters"] = {
                    "message_id": reply_to_message_id
                }
            result: dict[str, Any] = await self.call(
                "sendMessage", **parameters
            )
            ids.append(result["message_id"])

        return ids

    async def send_photo(
        self,
        path: str,
        caption: str = "",
        reply_to_message_id: int | None = None,
    ) -> int:
        from core.telegram.citations import render_links
        from core.telegram.media import validate_photo

        if not self.config.bot_enabled:
            raise RuntimeError("Telegram bot is not configured")
        caption = render_links(caption)
        photo: Path = Path(path).expanduser()
        if not photo.is_file():
            raise ValueError("Photo upload must be a regular local file")
        parameters: dict[str, str] = {
            "chat_id": str(self.config.owner_id),
            "caption": caption,
        }
        if reply_to_message_id is not None:
            parameters["reply_parameters"] = json.dumps(
                {"message_id": reply_to_message_id}
            )
        file: BinaryIO

        try:
            with photo.open("rb") as file:
                validate_photo(file, caption)
                response: httpx.Response = await self.http.post(
                    f"https://api.telegram.org/bot{self.config.bot_token}/sendPhoto",
                    data=parameters,
                    files={"photo": (photo.name, file)},
                )

            data: dict[str, Any] = response.json()
            if not response.is_success or not data.get("ok"):
                raise RuntimeError(
                    f"Telegram Bot API sendPhoto failed (status {response.status_code})"
                )
            return data["result"]["message_id"]
        except httpx.HTTPError:
            raise RuntimeError(
                "Telegram Bot API sendPhoto connection failed"
            ) from None

    async def close(self) -> None:
        await self.http.aclose()
