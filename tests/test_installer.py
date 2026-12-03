import os
from pathlib import Path
import pwd
import tempfile
import unittest
from unittest.mock import patch

from deployment.install import credential_text, main, preflight


class InstallerTests(unittest.TestCase):
    def test_credentials_preserve_literals_and_reject_multiline(self) -> None:
        values: dict[str, str] = {
            'OPENAI_API_KEY': 'a"b\\c$HOME`command`',
            'SENKO_SAN_API_KEY': 'fish',
            'SENKO_SAN_VOICE_ID': 'voice',
        }
        self.assertIn('OPENAI_API_KEY="a\\"b\\\\c$HOME`command`"', credential_text(values))
        for invalid in ('', ' ', 'secret\nINJECT=value', 'secret\r', 'secret\0'):
            with self.subTest(invalid=invalid):
                values['OPENAI_API_KEY'] = invalid
                with self.assertRaises(ValueError):
                    credential_text(values)

    def test_existing_install_is_rejected_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target: Path = Path(directory)
            marker: Path = target / 'history.db'
            marker.write_bytes(b'preserve existing data')
            with (
                patch('deployment.install.TARGET', target),
                patch('deployment.install.Path.is_dir', return_value=True),
                patch('deployment.install.shutil.which', return_value='/usr/bin/tool'),
            ):
                with self.assertRaisesRegex(ValueError, 'Existing installation'):
                    preflight(pwd.getpwuid(os.getuid()).pw_name if os.getuid() != 0 else 'nobody')
            self.assertEqual(marker.read_bytes(), b'preserve existing data')
            self.assertEqual(list(target.iterdir()), [marker])

    def test_preview_never_installs_or_prompts_for_keys(self) -> None:
        with (
            patch('sys.argv', ['install', '--desktop-user', 'desktop']),
            patch('deployment.install.preflight') as check,
            patch('deployment.install.install') as apply,
            patch('deployment.install.getpass.getpass') as prompt,
        ):
            main()
            check.assert_called_once_with('desktop')
            apply.assert_not_called()
            prompt.assert_not_called()

    def test_apply_refuses_noninteractive_secret_input(self) -> None:
        with (
            patch('sys.argv', ['install', '--desktop-user', 'desktop', '--apply']),
            patch('deployment.install.preflight'),
            patch('deployment.install.os.geteuid', return_value=0),
            patch('deployment.install.sys.stdin.isatty', return_value=False),
            patch('deployment.install.getpass.getpass') as prompt,
        ):
            with self.assertRaisesRegex(SystemExit, 'interactive terminal'):
                main()
            prompt.assert_not_called()

    def test_apply_requires_root_before_asking_for_secrets(self) -> None:
        with (
            patch('sys.argv', ['install', '--desktop-user', 'desktop', '--apply']),
            patch('deployment.install.preflight'),
            patch('deployment.install.os.geteuid', return_value=1000),
            patch('deployment.install.getpass.getpass') as prompt,
        ):
            with self.assertRaisesRegex(SystemExit, 'requires sudo'):
                main()
            prompt.assert_not_called()
