"""One-time interactive login; never prompts from the runtime service."""
import asyncio
from typing import Any

from dotenv import load_dotenv

from core.telegram.config import TelegramConfig


async def authorize() -> None:
    from telethon import TelegramClient

    load_dotenv()
    config: TelegramConfig = TelegramConfig.from_env()
    if config.api_id <= 0 or not config.api_hash or config.owner_id <= 0:
        raise ValueError("Fill TELEGRAM_API_ID, TELEGRAM_API_HASH and TELEGRAM_OWNER_ID first")
    config.prepare_directory()
    config.session_path.touch(mode=0o600, exist_ok=True)
    config.session_path.chmod(0o600)
    client: TelegramClient = TelegramClient(str(config.session_path), config.api_id, config.api_hash)
    try:
        await client.start()
        me: Any = await client.get_me()
        if me.bot or me.id != config.owner_id:
            await client.log_out()
            raise ValueError("Logged-in account does not match TELEGRAM_OWNER_ID; session revoked")
        print("Telegram account authorized. Enable TELEGRAM_ACCOUNT_ENABLED=true and restart Core.")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(authorize())
