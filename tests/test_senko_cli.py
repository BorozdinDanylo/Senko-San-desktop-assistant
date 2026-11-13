import unittest
from unittest.mock import AsyncMock, patch

from typer.testing import CliRunner, Result
from senko_client.senko_cli import app
from senko_protocol.enum import DataType, MicrophoneActions, Version
from senko_protocol.model import Header, Response, ResponseBody


class SenkoCliTests(unittest.TestCase):
    def test_microphone_actions_are_sent(self) -> None:
        runner: CliRunner = CliRunner()
        response: Response = Response(
            header=Header(version=Version.V2, type=DataType.RESPONSE, body_length=2),
            body=ResponseBody(status_code=200, message="Command forwarded"),
        )

        for action in MicrophoneActions:
            with self.subTest(action=action), patch(
                "senko_client.senko_cli.send_microphone_command",
                new_callable=AsyncMock,
                return_value=response,
            ) as send:
                result: Result = runner.invoke(app, ["microphone", action.name.lower()])
                self.assertEqual(result.exit_code, 0, result.output)
                send.assert_awaited_once_with(action)

    def test_unavailable_server_returns_error(self) -> None:
        runner: CliRunner = CliRunner()

        with patch(
            "senko_client.senko_cli.send_microphone_command",
            new_callable=AsyncMock,
            side_effect=TimeoutError("Server unavailable"),
        ):
            result: Result = runner.invoke(app, ["microphone", "off"])

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Cannot connect", result.output)
