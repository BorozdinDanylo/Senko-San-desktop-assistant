import os
from pathlib import Path
import tempfile
import unittest

from deployment.generate_wamp_tickets import generate


class WampCredentialTests(unittest.TestCase):
    def test_role_credentials_are_distinct_private_and_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination: Path = Path(directory) / "credentials"
            generate(destination)
            self.assertEqual(destination.stat().st_mode & 0o777, 0o700)
            tickets: dict[str, str] = {}
            for identity in ("core", "desktop", "cli", "tray"):
                path: Path = destination / f"{identity}.ticket"
                tickets[identity] = path.read_text().strip()
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(len(bytes.fromhex(tickets[identity])), 32)
            self.assertEqual(len(set(tickets.values())), 4)
            environment: Path = destination / "tickets.env"
            self.assertEqual(environment.stat().st_mode & 0o777, 0o600)
            for identity, ticket in tickets.items():
                self.assertIn(f"SENKO_{identity.upper()}_TICKET={ticket}\n", environment.read_text())
            previous: bytes = environment.read_bytes()
            with self.assertRaises(FileExistsError):
                generate(destination)
            self.assertEqual(environment.read_bytes(), previous)

    def test_symlink_destination_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            link: Path = root / "link"
            link.symlink_to(root, target_is_directory=True)
            with self.assertRaises(FileExistsError):
                generate(link)
            self.assertEqual(set(os.listdir(root)), {"link"})


class VendorPatchTests(unittest.TestCase):
    def test_patches_preserve_cache_hardlinks_and_fail_closed(self) -> None:
        import runpy
        import sys
        from types import FunctionType
        from typing import Any, cast
        from unittest.mock import MagicMock, patch

        project: Path = Path(__file__).resolve().parents[1]
        for script, version in (
            (project / "deployment/patch_autobahn.py", "26.11.2"),
            (project / "deployment/router/patch_crossbar.py", "26.11.1"),
        ):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as directory:
                root: Path = Path(directory)
                namespace: dict[str, Any] = runpy.run_path(str(script))
                original: str = namespace["ORIGINAL"]
                cached: Path = root / "cached.py"
                cached.write_text(original)
                installed: Path = root / "installed.py"
                os.link(cached, installed)
                package: MagicMock = MagicMock()
                package.version = version
                package.locate_file.return_value = installed
                main: FunctionType = cast(FunctionType, namespace["main"])
                with patch.dict(main.__globals__, {"distribution": MagicMock(return_value=package)}), patch.object(sys, "prefix", str(root)):
                    main()
                    main()
                    self.assertEqual(installed.read_text(), namespace["FIXED"])
                    self.assertEqual(cached.read_text(), original)
                    self.assertNotEqual(cached.stat().st_ino, installed.stat().st_ino)
                    self.assertEqual(cached.stat().st_mode, installed.stat().st_mode)
                    package.version = "unexpected"
                    with self.assertRaises(RuntimeError):
                        main()
