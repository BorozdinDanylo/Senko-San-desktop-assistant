# Під час входу пов’язуємо сеанс Telegram з обліковим записом власника.

"""One-time interactive login; never prompts from the runtime service."""

import asyncio
import argparse
import getpass
from typing import Any, TYPE_CHECKING

from dotenv import load_dotenv

from core.telegram.config import TelegramConfig

if TYPE_CHECKING:
    from telethon import TelegramClient


def display_qr(url: str) -> None:
    import qrcode

    code: qrcode.QRCode = qrcode.QRCode(border=4)
    code.add_data(url)
    print(
        "Telegram on your phone: Settings > Devices > Link Desktop Device. Scan this QR code:",
        flush=True,
    )
    code.print_ascii(invert=True)
    print(
        "Waiting for confirmation on your phone; Ctrl+C cancels.", flush=True
    )


async def login_with_qr(client: TelegramClient) -> None:
    from telethon.errors import (
        PasswordHashInvalidError,
        SessionPasswordNeededError,
    )
    from telethon.tl.custom import QRLogin

    login: QRLogin = await client.qr_login()

    while True:
        waiting: asyncio.Task[Any] = asyncio.create_task(login.wait())
        try:
            # Підписуємося на подію входу до показу QR-коду, щоб не
            # пропустити швидке сканування.
            await asyncio.sleep(0)
            display_qr(login.url)
            await waiting
            return
        except TimeoutError:
            print("QR code expired; generating a new one.", flush=True)
            await login.recreate()
        except SessionPasswordNeededError:
            while True:
                password: str = await asyncio.to_thread(
                    getpass.getpass, "Telegram 2FA password: "
                )
                try:
                    await client.sign_in(password=password)
                    return
                except PasswordHashInvalidError:
                    print("Incorrect 2FA password; try again.", flush=True)
                finally:
                    del password
        finally:
            if not waiting.done():
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)


async def authorize(*, qr: bool = False) -> None:
    from telethon import TelegramClient

    load_dotenv()
    config: TelegramConfig = TelegramConfig.from_env()
    if config.api_id <= 0 or not config.api_hash or config.owner_id <= 0:
        raise ValueError(
            "Fill TELEGRAM_API_ID, TELEGRAM_API_HASH and TELEGRAM_OWNER_ID first"
        )
    config.prepare_directory()
    config.session_path.touch(mode=0o600, exist_ok=True)
    config.session_path.chmod(0o600)
    client: TelegramClient = TelegramClient(
        str(config.session_path), config.api_id, config.api_hash
    )

    try:
        if qr:
            await client.connect()
            if not await client.is_user_authorized():
                await login_with_qr(client)
        else:
            await client.start()
        me: Any = await client.get_me()
        if me.bot or me.id != config.owner_id:
            await client.log_out()
            raise ValueError(
                "Logged-in account does not match TELEGRAM_OWNER_ID; session revoked"
            )
        print("Telegram account authorized.")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument(
        "--qr",
        action="store_true",
        help="Log in by scanning a terminal QR code instead of requesting a phone code",
    )
    arguments: argparse.Namespace = parser.parse_args()
    asyncio.run(authorize(qr=arguments.qr))
