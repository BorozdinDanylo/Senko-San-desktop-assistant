# Перевіряємо перетворення аргументів консолі на команди служб.

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from dbus_fast.errors import DBusError
from typer.testing import CliRunner, Result

from senko_client.senko_cli import app, invoke
from senko_protocol.enum import MicrophoneActions


class SenkoCliTests(unittest.TestCase):
    def test_send_preserves_text(self) -> None:
        text: str = 'Привіт! Поясни "цей текст".\nДругий рядок.'
        with patch(
            "senko_client.senko_cli.invoke", new_callable=AsyncMock
        ) as call:
            result: Result = CliRunner().invoke(app, ["send", text])

        self.assertEqual(result.exit_code, 0, result.output)
        call.assert_awaited_once_with("SubmitText", text)
        self.assertIn("Text sent", result.output)

    def test_send_requires_nonempty_text(self) -> None:
        for arguments in (["send"], ["send", ""], ["send", " \n\t"]):
            with (
                self.subTest(arguments=arguments),
                patch(
                    "senko_client.senko_cli.invoke",
                    new_callable=AsyncMock,
                ) as call,
            ):
                result: Result = CliRunner().invoke(app, arguments)
                self.assertNotEqual(result.exit_code, 0)
                call.assert_not_awaited()

    def test_send_failure(self) -> None:
        with patch(
            "senko_client.senko_cli.invoke",
            new_callable=AsyncMock,
            side_effect=TimeoutError("offline"),
        ):
            result: Result = CliRunner().invoke(app, ["send", "Привіт"])
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Cannot send text", result.output)

    def test_help_runs_without_credentials_from_another_directory(
        self,
    ) -> None:
        project: Path = Path(__file__).resolve().parents[1]
        environment: dict[str, str] = {
            key: value
            for key, value in os.environ.items()
            if key
            not in (
                "OPENAI_API_KEY",
                "SENKO_SAN_API_KEY",
                "SENKO_SAN_VOICE_ID",
                "SENKO_SOCKET_PATH",
            )
        }
        environment["PYTHONPATH"] = os.pathsep.join(
            (
                str(project / "client/src"),
                str(project / "protocol/src"),
                environment.get("PYTHONPATH", ""),
            )
        )

        with tempfile.TemporaryDirectory() as directory:
            result: subprocess.CompletedProcess[str] = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "senko_client.senko_cli",
                    "--help",
                ],
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("microphone", result.stdout)

    def test_status_checks_registered_core_procedure(self) -> None:
        with patch(
            "senko_client.senko_cli.invoke", new_callable=AsyncMock
        ) as call:
            result: Result = CliRunner().invoke(app, ["status"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Core is ready", result.output)
        call.assert_awaited_once_with("Status")

    def test_push_to_talk(self) -> None:
        recording: bool
        for recording in (True, False):
            with patch(
                "senko_client.senko_cli.invoke",
                new_callable=AsyncMock,
                return_value={"recording": recording},
            ) as call:
                result: Result = CliRunner().invoke(app, ["push-to-talk"])

            self.assertEqual(result.exit_code, 0, result.output)
            call.assert_awaited_once_with("TogglePushToTalk")
            self.assertIn(
                "started" if recording else "finished", result.output
            )

    def test_interrupt(self) -> None:
        with patch(
            "senko_client.senko_cli.invoke", new_callable=AsyncMock
        ) as call:
            result: Result = CliRunner().invoke(app, ["interrupt"])
        self.assertEqual(result.exit_code, 0, result.output)
        call.assert_awaited_once_with("Interrupt")
        self.assertIn("Playback interrupted", result.output)

    def test_interrupt_failure(self) -> None:
        with patch(
            "senko_client.senko_cli.invoke",
            new_callable=AsyncMock,
            side_effect=TimeoutError("offline"),
        ):
            result: Result = CliRunner().invoke(app, ["interrupt"])
        self.assertEqual(result.exit_code, 1, result.output)

    def test_microphone_actions_and_read(self) -> None:
        for action in MicrophoneActions:
            with (
                self.subTest(action=action),
                patch(
                    "senko_client.senko_cli.send_microphone_command",
                    new_callable=AsyncMock,
                    return_value={"enabled": True, "active": False},
                ) as send,
            ):
                result: Result = CliRunner().invoke(
                    app, ["microphone", action.name.lower()]
                )
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn("Microphone: on", result.output)
                send.assert_awaited_once_with(action)

        with patch(
            "senko_client.senko_cli.invoke",
            new_callable=AsyncMock,
            return_value={"enabled": False},
        ) as call:
            result = CliRunner().invoke(app, ["microphone"])
        self.assertEqual(result.exit_code, 0, result.output)
        call.assert_awaited_once_with("GetMicrophone")

    def test_failures_have_nonzero_exit(self) -> None:
        for error in (
            TimeoutError("offline"),
            DBusError("org.freedesktop.DBus.Error.ServiceUnknown", "offline"),
            RuntimeError("offline"),
        ):
            with (
                self.subTest(error=error),
                patch(
                    "senko_client.senko_cli.invoke",
                    new_callable=AsyncMock,
                    side_effect=error,
                ),
            ):
                result: Result = CliRunner().invoke(app, ["status"])
            self.assertEqual(result.exit_code, 1, result.output)
            self.assertIn("Cannot connect", result.output)


class InvocationLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_invocation_closes_after_readiness_failure(self) -> None:
        with patch("senko_client.senko_cli.BusClient") as factory:
            factory.return_value.wait_ready = AsyncMock(
                side_effect=TimeoutError("offline")
            )
            factory.return_value.stop = AsyncMock()
            with self.assertRaises(TimeoutError):
                await invoke("Status")

        factory.return_value.stop.assert_awaited_once()
