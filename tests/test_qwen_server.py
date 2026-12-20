"""Use ephemeral loopback sockets to check supervised model restarts."""
import socket
import unittest

from deployment.qwen import check_port


class QwenServerTests(unittest.TestCase):
    def test_quick_restart_accepts_closed_connections_but_rejects_live_listener(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(2)
            port: int = listener.getsockname()[1]
            with self.assertRaises(OSError):
                check_port(port)
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                # Close the server end first so the port remains in TIME_WAIT.
                connection: socket.socket = listener.accept()[0]
                connection.close()
                self.assertEqual(client.recv(1), b"")
        check_port(port)

    def test_invalid_port_fails_before_loading_model(self) -> None:
        port: int
        for port in (-1, 0, 65536):
            with self.assertRaises(ValueError):
                check_port(port)
