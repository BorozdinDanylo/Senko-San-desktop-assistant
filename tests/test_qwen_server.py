# Перевіряємо готовність локального сервера на тимчасових портах.

"""Use ephemeral loopback sockets to check supervised model restarts."""

import socket
import unittest

from unittest.mock import Mock, patch
from deployment.qwen import check_port, wait_ready


class QwenServerTests(unittest.TestCase):
    def test_wait_for_weights_before_starting_core(self) -> None:
        with (
            patch("deployment.qwen.HTTPConnection") as factory,
            patch("deployment.qwen.sleep"),
        ):
            connection: Mock = factory.return_value
            connection.getresponse.side_effect = [
                ConnectionRefusedError(),
                Mock(status=503),
                Mock(status=200),
            ]
            wait_ready(18089)
            factory.assert_called_with("127.0.0.1", 18089, timeout=2)
            connection.request.assert_called_with("GET", "/health")
            self.assertEqual(connection.close.call_count, 3)

            with self.assertRaises(TimeoutError):
                wait_ready(18089, timeout=0)

    def test_quick_restart_accepts_closed_connections_but_rejects_live_listener(
        self,
    ) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(2)
            port: int = listener.getsockname()[1]
            with self.assertRaises(OSError):
                check_port(port)

            with socket.create_connection(
                ("127.0.0.1", port), timeout=2
            ) as client:
                # Спочатку закриваємо серверний кінець, щоб порт
                # залишився у стані TIME_WAIT.
                connection: socket.socket = listener.accept()[0]
                connection.close()
                self.assertEqual(client.recv(1), b"")

        check_port(port)

    def test_invalid_port_fails_before_loading_model(self) -> None:
        port: int
        for port in (-1, 0, 65536):
            with self.assertRaises(ValueError):
                check_port(port)
