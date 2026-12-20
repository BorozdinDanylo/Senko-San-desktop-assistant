# Перевіряємо конфігурацію й права доступу приватної шини.

import os
import asyncio
from pathlib import Path
import shutil
import subprocess
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from deployment.configure_dbus import bus_config, generate
from dbus_support import PrivateDaemon


class DbusPolicyTests(unittest.TestCase):
    def test_uid_scoped_names_and_no_network_or_anonymous_endpoint(
        self,
    ) -> None:
        config: str = bus_config(
            501, [1000, 1001], Path("/run/senko/senko.sock")
        )
        root: ET.Element = ET.fromstring(config)
        self.assertEqual(
            [entry.text for entry in root.findall("listen")],
            ["unix:path=/run/senko/senko.sock"],
        )
        self.assertEqual(
            [entry.text for entry in root.findall("auth")], ["EXTERNAL"]
        )
        self.assertEqual(
            root.find("limit[@name='max_message_size']").text,
            str(32 * 1024 * 1024),
        )

        for uid in (1000, 1001):
            policy: ET.Element = root.find(f"policy[@user='{uid}']")
            owns: list[str] = [
                entry.attrib["own"]
                for entry in policy.findall("allow")
                if "own" in entry.attrib
            ]
            self.assertEqual(owns, [f"org.senko.Desktop.u{uid}"])
            destinations: list[str] = [
                entry.attrib["send_destination"]
                for entry in policy.findall("allow")
                if "send_destination" in entry.attrib
            ]
            self.assertEqual(
                set(destinations),
                {"org.senko.Core", f"org.senko.Desktop.u{uid}"},
            )

    def test_generation_is_private_and_never_overwrites_or_follows_symlinks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            destination: Path = root / "policy"

            def user(name: str) -> object:
                from types import SimpleNamespace

                return SimpleNamespace(pw_uid=501 if name == "core" else 1000)

            with patch(
                "deployment.configure_dbus.pwd.getpwnam", side_effect=user
            ):
                generate(
                    destination,
                    "core",
                    ["desktop"],
                    Path("/run/senko/senko.sock"),
                )
                self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
                for name in ("bus.conf", "core.env"):
                    self.assertEqual(
                        (destination / name).stat().st_mode & 0o777, 0o600
                    )

                self.assertEqual(
                    (destination / "core.env").read_text(),
                    "SENKO_SOCKET_PATH=/run/senko/senko.sock\n",
                )
                previous: bytes = (destination / "bus.conf").read_bytes()
                with self.assertRaises(FileExistsError):
                    generate(
                        destination,
                        "core",
                        ["desktop"],
                        Path("/run/senko/senko.sock"),
                    )

                self.assertEqual(
                    (destination / "bus.conf").read_bytes(), previous
                )
                link: Path = root / "link"
                link.symlink_to(destination, target_is_directory=True)

                with self.assertRaises(FileExistsError):
                    generate(
                        link,
                        "core",
                        ["desktop"],
                        Path("/run/senko/senko.sock"),
                    )
                with self.assertRaises(ValueError):
                    generate(
                        root / "bad",
                        "core",
                        ["core"],
                        Path("/run/senko/senko.sock"),
                    )

    @unittest.skipUnless(
        sys.platform == "linux"
        and shutil.which("unshare")
        and shutil.which("newuidmap"),
        "Requires rootless multi-UID namespaces",
    )
    def test_real_distinct_uids_cannot_impersonate_or_control_each_other(
        self,
    ) -> None:
        project: Path = Path(__file__).resolve().parents[1]
        result: subprocess.CompletedProcess[str] = subprocess.run(
            [
                "unshare",
                "--user",
                "--map-auto",
                "--map-root-user",
                sys.executable,
                str(project / "tests/dbus_uid_check.py"),
            ],
            cwd=project,
            env={**os.environ, "PYTHONPATH": str(project / "protocol/src")},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS: distinct UID ownership", result.stdout)


class DbusReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_notify_readiness_and_socket_permissions(
        self,
    ) -> None:
        daemon: PrivateDaemon = PrivateDaemon()
        self.addAsyncCleanup(daemon.close)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
            path: Path = daemon.root / "notify.sock"
            notify.bind(str(path))
            notify.setblocking(False)
            await daemon.start(path)
            message: bytes = await asyncio.wait_for(
                asyncio.get_running_loop().sock_recv(notify, 4096), 2
            )
            self.assertIn(b"READY=1", message)
            self.assertEqual(daemon.socket.stat().st_mode & 0o777, 0o660)
