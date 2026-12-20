# Відтворюємо вхід за QR-кодом і обробку помилок авторизації.

"""QR login remains local, refreshes expired codes and verifies account identity."""

import asyncio
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from telethon.errors import (
    PasswordHashInvalidError,
    SessionPasswordNeededError,
)

from core.telegram.authorize import authorize, display_qr, login_with_qr
from core.telegram.config import TelegramConfig


class QRLoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.login: Any = SimpleNamespace(
            url="tg://login?token=test-token",
            wait=AsyncMock(),
            recreate=AsyncMock(),
        )
        self.client: Any = SimpleNamespace(
            qr_login=AsyncMock(return_value=self.login), sign_in=AsyncMock()
        )

    async def test_scan_completes_without_requesting_phone_code(self) -> None:
        with patch("core.telegram.authorize.display_qr") as display:
            await login_with_qr(self.client)
        display.assert_called_once_with(self.login.url)
        self.login.wait.assert_awaited_once()
        self.client.sign_in.assert_not_awaited()

    async def test_expired_code_is_refreshed(self) -> None:
        self.login.wait.side_effect = [TimeoutError(), None]
        with (
            patch("core.telegram.authorize.display_qr") as display,
            redirect_stdout(io.StringIO()),
        ):
            await login_with_qr(self.client)

        self.login.recreate.assert_awaited_once()
        self.assertEqual(display.call_count, 2)

    async def test_2fa_password_stays_in_terminal_and_can_be_retried(
        self,
    ) -> None:
        self.login.wait.side_effect = SessionPasswordNeededError(request=None)
        self.client.sign_in.side_effect = [
            PasswordHashInvalidError(request=None),
            None,
        ]
        output: io.StringIO = io.StringIO()

        with (
            patch("core.telegram.authorize.display_qr"),
            patch(
                "core.telegram.authorize.getpass.getpass",
                side_effect=["wrong-secret", "correct-secret"],
            ),
            redirect_stdout(output),
        ):
            await login_with_qr(self.client)

        self.assertEqual(self.client.sign_in.await_count, 2)
        self.client.sign_in.assert_awaited_with(password="correct-secret")
        self.assertNotIn("wrong-secret", output.getvalue())
        self.assertNotIn("correct-secret", output.getvalue())

    async def test_cancellation_stops_the_login_waiter(self) -> None:
        started: asyncio.Event = asyncio.Event()
        stopped: asyncio.Event = asyncio.Event()

        async def wait() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.login.wait.side_effect = wait

        with patch("core.telegram.authorize.display_qr"):
            task: asyncio.Task[None] = asyncio.create_task(
                login_with_qr(self.client)
            )
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.assertTrue(stopped.is_set())

    def test_terminal_qr_does_not_print_the_raw_login_url(self) -> None:
        output: io.StringIO = io.StringIO()
        with redirect_stdout(output):
            display_qr(self.login.url)

        self.assertIn("Scan this QR code", output.getvalue())
        self.assertNotIn(self.login.url, output.getvalue())

    async def test_qr_authorization_checks_identity_and_disconnects(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config: TelegramConfig = TelegramConfig(
                api_id=123,
                api_hash="hash",
                owner_id=42,
                directory=Path(directory),
            )
            client: Any = SimpleNamespace(
                connect=AsyncMock(),
                is_user_authorized=AsyncMock(return_value=False),
                get_me=AsyncMock(
                    return_value=SimpleNamespace(bot=False, id=99)
                ),
                log_out=AsyncMock(),
                disconnect=AsyncMock(),
                start=AsyncMock(),
            )

            with (
                patch("core.telegram.authorize.load_dotenv"),
                patch.object(
                    TelegramConfig,
                    "from_env",
                    return_value=config,
                ),
                patch("telethon.TelegramClient", return_value=client),
                patch(
                    "core.telegram.authorize.login_with_qr",
                    new_callable=AsyncMock,
                ) as login,
            ):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    await authorize(qr=True)

            login.assert_awaited_once_with(client)
            client.start.assert_not_awaited()
            client.log_out.assert_awaited_once()
            client.disconnect.assert_awaited_once()

    async def test_authorized_owner_session_skips_qr_and_keeps_existing_session(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config: TelegramConfig = TelegramConfig(
                api_id=123,
                api_hash="hash",
                owner_id=42,
                directory=Path(directory),
            )
            config.session_path.write_bytes(b"existing session")
            client: Any = SimpleNamespace(
                connect=AsyncMock(),
                is_user_authorized=AsyncMock(return_value=True),
                get_me=AsyncMock(
                    return_value=SimpleNamespace(bot=False, id=42)
                ),
                log_out=AsyncMock(),
                disconnect=AsyncMock(),
                start=AsyncMock(),
            )

            with (
                patch("core.telegram.authorize.load_dotenv"),
                patch.object(
                    TelegramConfig,
                    "from_env",
                    return_value=config,
                ),
                patch(
                    "telethon.TelegramClient", return_value=client
                ) as factory,
                patch(
                    "core.telegram.authorize.login_with_qr",
                    new_callable=AsyncMock,
                ) as login,
                redirect_stdout(io.StringIO()),
            ):
                await authorize(qr=True)

            login.assert_not_awaited()
            client.connect.assert_awaited_once()
            client.is_user_authorized.assert_awaited_once()
            client.get_me.assert_awaited_once()
            client.log_out.assert_not_awaited()
            client.disconnect.assert_awaited_once()
            factory.assert_called_once_with(
                str(config.session_path), 123, "hash"
            )
            self.assertEqual(
                config.session_path.read_bytes(), b"existing session"
            )

    async def test_missing_authorization_runs_qr_and_verifies_owner(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config: TelegramConfig = TelegramConfig(
                api_id=123,
                api_hash="hash",
                owner_id=42,
                directory=Path(directory),
            )
            client: Any = SimpleNamespace(
                connect=AsyncMock(),
                is_user_authorized=AsyncMock(return_value=False),
                get_me=AsyncMock(
                    return_value=SimpleNamespace(bot=False, id=42)
                ),
                log_out=AsyncMock(),
                disconnect=AsyncMock(),
                start=AsyncMock(),
            )

            with (
                patch("core.telegram.authorize.load_dotenv"),
                patch.object(
                    TelegramConfig,
                    "from_env",
                    return_value=config,
                ),
                patch("telethon.TelegramClient", return_value=client),
                patch(
                    "core.telegram.authorize.login_with_qr",
                    new_callable=AsyncMock,
                ) as login,
                redirect_stdout(io.StringIO()),
            ):
                await authorize(qr=True)

            login.assert_awaited_once_with(client)
            client.get_me.assert_awaited_once()
            client.start.assert_not_awaited()
            client.log_out.assert_not_awaited()
            client.disconnect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
