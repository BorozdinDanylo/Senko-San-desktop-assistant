# Відтворюємо встановлення та оновлення в ізольованій файловій системі.

import contextlib
import io
from pathlib import Path
import pwd
import grp
import subprocess
import tempfile
import unittest
from typing import Any
from unittest.mock import patch

from deployment.install import (
    CLIENT_UNIT,
    KEYS,
    TELEGRAM_CREDENTIAL_KEYS,
    Layout,
    collect_credentials,
    configure_telegram,
    credential_text,
    environment_values,
    install,
    main,
    preflight,
    runtime_settings,
)


class InstallerTests(unittest.TestCase):
    def test_local_provider_needs_no_fish_credentials(self) -> None:
        values: dict[str, str] = {
            "OPENAI_API_KEY": "example",
            "SENKO_TTS_PROVIDER": "voicestudio",
        }
        self.assertIn("voicestudio", credential_text(values))
        values["SENKO_TTS_PROVIDER"] = "fish"

        with self.assertRaises(ValueError):
            credential_text(values)

    def test_credentials_preserve_literals_and_reject_multiline(self) -> None:
        values: dict[str, str] = dict.fromkeys(KEYS, 'example')
        values['OPENAI_API_KEY'] = 'a"b\\c$HOME`command`'
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / 'core.env'
            path.write_text(credential_text(values))
            self.assertEqual(environment_values(path), values)

        for invalid in (
            '',
            ' ',
            'secret\nINJECT=value',
            'secret\r',
            'secret\0',
        ):
            values['OPENAI_API_KEY'] = invalid
            with self.assertRaises(ValueError):
                credential_text(values)

    def test_hidden_defaults_precedence_and_per_key_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            layout: Layout = Layout(
                Path(directory), Path(directory) / 'source'
            )
            for path, text in (
                (
                    layout.source / '.env',
                    'OPENAI_API_KEY=checkout\nSENKO_SAN_API_KEY=fish\nSENKO_SAN_VOICE_ID=voice\nTELEGRAM_BOT_TOKEN=checkout-bot\nTELEGRAM_OWNER_ID=42\nLOG_DIR=logs\nSENKO_SOCKET_PATH=/tmp/dev.sock\n',
                ),
                (layout.target / '.env', 'OPENAI_API_KEY=installed-dotenv\n'),
                (
                    layout.path('/etc/senka/core.env'),
                    'OPENAI_API_KEY="protected"\nTELEGRAM_BOT_TOKEN="protected-bot"\nEXTRA="keep$literal"\n',
                ),
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)

            with patch(
                'deployment.install.getpass.getpass',
                side_effect=['', 'new-fish', '', '', '', '', ''],
            ) as prompt:
                result: str = collect_credentials(layout)
            output: Path = Path(directory) / 'result'
            output.write_text(result)
            self.assertEqual(
                environment_values(output),
                runtime_settings(
                    {
                        'OPENAI_API_KEY': 'protected',
                        'SENKO_SAN_API_KEY': 'new-fish',
                        'SENKO_SAN_VOICE_ID': 'voice',
                        'EXTRA': 'keep$literal',
                        'TELEGRAM_BOT_TOKEN': 'protected-bot',
                        'TELEGRAM_OWNER_ID': '42',
                    }
                ),
            )
            prompts: str = str(prompt.call_args_list)
            self.assertIn('press Enter to keep', prompts)

            for secret in (
                'protected',
                'installed-dotenv',
                'checkout',
                'new-fish',
            ):
                self.assertNotIn(secret, prompts)
            self.assertIn(
                'installed-dotenv', (layout.target / '.env').read_text()
            )

    def test_telegram_prompts_keep_existing_values_and_enable_personal_account(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            layout: Layout = Layout(
                Path(directory), Path(directory) / 'source'
            )
            config: Path = layout.path('/etc/senka/core.env')
            config.parent.mkdir(parents=True)
            values: dict[str, str] = {
                **dict.fromkeys(KEYS, 'existing-core'),
                'TELEGRAM_BOT_TOKEN': 'existing-bot-secret',
                'TELEGRAM_OWNER_ID': '42',
                'TELEGRAM_API_ID': '123',
                'TELEGRAM_API_HASH': 'existing-app-secret',
                'TELEGRAM_ACCOUNT_ENABLED': 'false',
                'TELEGRAM_ACCOUNT_CHAT_IDS': '-100,42',
                'TELEGRAM_STATE_DIR': '/home/Senka/private-telegram',
            }
            config.write_text(credential_text(values))

            with patch(
                'deployment.install.getpass.getpass',
                side_effect=[
                    '',
                    '',
                    '',
                    '',
                    '',
                    '',
                    'replacement-app-secret',
                ],
            ) as prompts:
                result: str = collect_credentials(layout)

            output: Path = Path(directory) / 'result'
            output.write_text(result)
            self.assertEqual(
                environment_values(output),
                runtime_settings(
                    {
                        **values,
                        'TELEGRAM_API_HASH': 'replacement-app-secret',
                        'TELEGRAM_ACCOUNT_ENABLED': 'true',
                    }
                ),
            )

            for key in (*KEYS, *TELEGRAM_CREDENTIAL_KEYS):
                self.assertTrue(
                    any(
                        call.args[0].startswith(key + ' ')
                        for call in prompts.call_args_list
                    )
                )
            for secret in (
                'existing-core',
                'existing-bot-secret',
                'existing-app-secret',
                'replacement-app-secret',
            ):
                self.assertNotIn(secret, str(prompts.call_args_list))

            self.assertEqual(environment_values(config), values)

    def test_empty_telegram_fields_keep_both_integrations_optional(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            layout: Layout = Layout(
                Path(directory), Path(directory) / 'source'
            )
            with patch(
                'deployment.install.getpass.getpass',
                side_effect=[
                    'openai',
                    'fish',
                    'voice',
                    '',
                    '',
                    '',
                    '',
                ],
            ):
                result: str = collect_credentials(layout)

            output: Path = Path(directory) / 'result'
            output.write_text(result)
            self.assertEqual(
                environment_values(output),
                runtime_settings(dict(zip(KEYS, ('openai', 'fish', 'voice')))),
            )

    def test_partial_or_invalid_telegram_configuration_is_rejected_without_values(
        self,
    ) -> None:
        invalid: dict[str, str]
        for invalid in (
            {'TELEGRAM_BOT_TOKEN': 'secret-bot'},
            {'TELEGRAM_API_ID': '123', 'TELEGRAM_OWNER_ID': '42'},
            {'TELEGRAM_API_HASH': 'secret-hash', 'TELEGRAM_OWNER_ID': '42'},
            {'TELEGRAM_OWNER_ID': 'secret-invalid'},
            {
                'TELEGRAM_API_ID': '-123',
                'TELEGRAM_API_HASH': 'secret-hash',
                'TELEGRAM_OWNER_ID': '42',
            },
            {'TELEGRAM_ACCOUNT_ENABLED': 'true'},
        ):
            with self.subTest(keys=list(invalid)):
                with self.assertRaises(ValueError) as caught:
                    credential_text(
                        {**dict.fromkeys(KEYS, 'example'), **invalid}
                    )
                self.assertNotIn('secret', str(caught.exception))

    def test_env_parser_does_not_execute_or_expand_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path: Path = Path(directory) / '.env'
            path.write_text(
                '# comment\nexport ONE=plain # comment\nTWO=\'${HOME}$(touch nope)`id`\'\nTHREE="a\\"b\\\\c" # comment\n'
            )
            self.assertEqual(
                environment_values(path),
                {
                    'ONE': 'plain',
                    'TWO': '${HOME}$(touch nope)`id`',
                    'THREE': 'a"b\\c',
                },
            )
            path.write_text('KEY="private-unclosed\n')

            with self.assertRaisesRegex(ValueError, 'values hidden') as caught:
                environment_values(path)
            self.assertNotIn('private-unclosed', str(caught.exception))

    def test_preview_never_installs_or_prompts_for_keys(self) -> None:
        with (
            patch('sys.argv', ['install', '--desktop-user', 'desktop']),
            patch('deployment.install.preflight') as check,
            patch('deployment.install.install') as apply,
            patch('deployment.install.getpass.getpass') as prompt,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main()
            check.assert_called_once()
            apply.assert_not_called()
            prompt.assert_not_called()

    def test_apply_requires_root_and_private_terminal_before_prompt(
        self,
    ) -> None:
        for uid, terminal, error in (
            (1000, True, 'requires sudo'),
            (0, False, 'interactive terminal'),
        ):
            with (
                self.subTest(uid=uid),
                patch(
                    'sys.argv',
                    ['install', '--desktop-user', 'desktop', '--apply'],
                ),
                patch('deployment.install.preflight'),
                patch('deployment.install.os.geteuid', return_value=uid),
                patch(
                    'deployment.install.sys.stdin.isatty',
                    return_value=terminal,
                ),
                patch('deployment.install.getpass.getpass') as prompt,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaisesRegex(SystemExit, error):
                    main()
                prompt.assert_not_called()

    def test_runtime_settings_defaults_cpu_paths_and_validation(self) -> None:
        self.assertEqual(
            runtime_settings({})["SENKO_TIMEZONE"], "Europe/Berlin"
        )
        self.assertEqual(
            runtime_settings({"SENKO_TIMEZONE": ""})["SENKO_TIMEZONE"],
            "Europe/Berlin",
        )
        self.assertEqual(
            runtime_settings({"SENKO_TIMEZONE": "UTC"})["SENKO_TIMEZONE"],
            "UTC",
        )
        values: dict[str, str] = runtime_settings(
            {
                'SENKO_WHISPER_DEVICE': 'cpu',
                'SENKO_WHISPER_TIMEOUT': '2.5',
                'SENKO_MEMORY_ROOT': '~/private-memory',
                'SENKO_MEMORY_MODEL': '~/models/embeddings',
                'SENKO_WHISPER_MODEL': '~/models/whisper',
                'SENKO_TIMEZONE': 'Europe/Berlin',
            }
        )
        self.assertEqual(values['SENKO_WHISPER_COMPUTE_TYPE'], 'int8')
        self.assertEqual(
            values['SENKO_MEMORY_ROOT'], '/home/Senka/private-memory'
        )
        self.assertEqual(
            values['SENKO_MEMORY_DATABASE'],
            '/home/Senka/private-memory/semantic.sqlite3',
        )
        self.assertEqual(
            values['SENKO_SCHEDULER_DB'],
            '/home/Senka/private-memory/scheduler.db',
        )
        self.assertEqual(
            values['SENKO_WHISPER_MODEL'], '/home/Senka/models/whisper'
        )
        self.assertEqual(
            runtime_settings({'SENKO_WHISPER_DEVICE': 'auto'})[
                'SENKO_WHISPER_COMPUTE_TYPE'
            ],
            'int8',
        )
        invalid: dict[str, str]

        for invalid in (
            {
                'SENKO_WHISPER_DEVICE': 'cpu',
                'SENKO_WHISPER_COMPUTE_TYPE': 'float16',
            },
            {
                'SENKO_WHISPER_DEVICE': 'auto',
                'SENKO_WHISPER_COMPUTE_TYPE': 'float16',
            },
            {'SENKO_WHISPER_CPU_THREADS': '0'},
            {'SENKO_WHISPER_TIMEOUT': 'nan'},
            {'SENKO_WHISPER_TIMEOUT': '-1'},
            {'SENKO_MEMORY_ROOT': 'relative'},
            {'SENKO_WHISPER_COMPUTE_TYPE': 'invalid-private-setting'},
            {'SENKO_MCP_DAILY_TOKENS': '-1'},
            {'SENKO_USD_PER_EUR': '0'},
            {'SENKO_MCP_RULES': '[]'},
            {'SENKO_MONTHLY_EUR': 'nan'},
            {'SENKO_MEMORY_DEVICE': 'invalid'},
            {'SENKO_MEMORY_TIMEOUT': '0'},
        ):
            with self.subTest(keys=invalid), self.assertRaises(ValueError):
                runtime_settings(invalid)

    def test_protected_runtime_choices_override_checkout_defaults(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            layout: Layout = Layout(
                Path(directory), Path(directory) / 'source'
            )
            layout.source.mkdir()
            (layout.source / '.env').write_text(
                'SENKO_WHISPER_DEVICE=cuda\nSENKO_WHISPER_COMPUTE_TYPE=float16\n'
                'SENKO_MEMORY_ROOT=/old\nSENKO_MEMORY_DATABASE=/old/semantic.sqlite3\n'
                'SENKO_SOCKET_PATH=/tmp/development.sock\nPYTHONPATH=/untrusted\n'
            )
            config: Path = layout.path('/etc/senka/core.env')
            config.parent.mkdir(parents=True)
            config.write_text(
                credential_text(
                    {
                        **dict.fromkeys(KEYS, 'existing'),
                        'SENKO_WHISPER_DEVICE': 'cpu',
                        'SENKO_MEMORY_ROOT': '/new',
                        'SENKO_TIMEZONE': 'Europe/Berlin',
                        'CUSTOM': 'keep',
                    }
                )
            )

            with patch('deployment.install.getpass.getpass', return_value=''):
                from deployment.install import parse_environment

                values: dict[str, str] = parse_environment(
                    collect_credentials(layout)
                )

            self.assertEqual(values['SENKO_WHISPER_DEVICE'], 'cpu')
            self.assertEqual(values['SENKO_WHISPER_COMPUTE_TYPE'], 'int8')
            self.assertEqual(
                values['SENKO_MEMORY_DATABASE'], '/new/semantic.sqlite3'
            )
            self.assertEqual(values['SENKO_TIMEZONE'], 'Europe/Berlin')
            self.assertEqual(values['CUSTOM'], 'keep')
            self.assertNotIn('SENKO_SOCKET_PATH', values)
            self.assertNotIn('PYTHONPATH', values)


class SimulatedInstallTests(unittest.TestCase):
    """Use a real temporary filesystem, fake account database and recorded system commands."""

    def setUp(self) -> None:
        self.temporary: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.temporary.cleanup)
        root: Path = Path(self.temporary.name)
        self.layout: Layout = Layout(root, Path(__file__).resolve().parents[1])
        self.desktop_home: Path = root / 'home/desktop'
        self.desktop_home.mkdir(parents=True)
        self.accounts: dict[str, pwd.struct_passwd] = {
            'desktop': pwd.struct_passwd(
                (
                    'desktop',
                    'x',
                    1000,
                    1000,
                    '',
                    str(self.desktop_home),
                    '/bin/bash',
                )
            ),
        }
        self.groups: dict[str, grp.struct_group] = {}
        self.commands: list[list[str]] = []
        self.layout.path('/run/systemd/system').mkdir(parents=True)

        for target, replacement in (
            ('pwd.getpwnam', self.account),
            ('grp.getgrnam', self.group),
            ('grp.getgrgid', self.group_by_id),
            ('run', self.command),
        ):
            self.enterContext(
                patch(f'deployment.install.{target}', side_effect=replacement)
            )

        self.enterContext(
            patch(
                'deployment.install.shutil.which', return_value='/usr/bin/tool'
            )
        )
        self.enterContext(patch('deployment.install.os.chown'))
        self.enterContext(patch('deployment.install.os.lchown'))
        self.output: io.StringIO = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        self.credentials: str = credential_text(
            dict.fromkeys(KEYS, 'private-example')
        )

    def account(self, name: str) -> pwd.struct_passwd:
        return self.accounts[name]

    def group(self, name: str) -> grp.struct_group:
        return self.groups[name]

    def group_by_id(self, gid: int) -> grp.struct_group:
        return next(
            group for group in self.groups.values() if group.gr_gid == gid
        )

    def command(
        self, arguments: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(arguments)
        if arguments[0] == 'groupadd':
            self.groups['senko-ipc'] = grp.struct_group(
                ('senko-ipc', 'x', 800, [])
            )

        if arguments[0] == 'useradd':
            name: str = arguments[-1]
            uid: int = 801 if name == 'Senka' else 802
            home: str = '/home/Senka' if name == 'Senka' else '/nonexistent'
            self.accounts[name] = pwd.struct_passwd(
                (name, 'x', uid, uid, '', home, '/usr/sbin/nologin')
            )
            self.groups[name.lower()] = grp.struct_group(
                (name.lower(), 'x', uid, [])
            )
            if name == 'Senka':
                self.layout.path(home).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(arguments, 0)

    def qwen_assets(self) -> None:
        server: Path = self.layout.path('/usr/lib/ollama/llama-server')
        server.parent.mkdir(parents=True)
        server.write_bytes(b'server')
        server.chmod(0o755)
        model: Path = self.layout.path(
            '/opt/senko-models/Qwen3.5-9B-Q4_K_M.gguf'
        )
        model.parent.mkdir(parents=True)
        model.write_bytes(b'GGUF')

    def test_hybrid_upgrade_reuses_key_and_permissions_and_rolls_back(
        self,
    ) -> None:
        self.qwen_assets()
        config: Path = self.layout.path('/etc/senka/qwen.env')
        key: Path = self.layout.path('/etc/senka-qwen/qwen.key')
        install('desktop', self.credentials, self.layout)
        self.assertFalse(config.exists())
        self.assertFalse(key.exists())
        start: list[str] = [
            'systemctl',
            'enable',
            '--now',
            'senka-qwen.service',
        ]
        self.assertNotIn(start, self.commands)
        self.commands.clear()
        install('desktop', self.credentials, self.layout, hybrid=True)
        secret: str = key.read_text().strip()
        self.assertEqual(len(secret), 64)
        self.assertEqual(key.stat().st_mode & 0o777, 0o640)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        settings: dict[str, str] = environment_values(config)
        self.assertEqual(settings['SENKO_LOCAL_TOOLS'], 'read')
        self.assertEqual(settings['SENKO_ACCOUNT_SEND'], '0')
        self.assertEqual(settings['SENKO_HYBRID'], '1')
        self.assertNotIn(
            secret,
            self.output.getvalue() + str(self.commands) + config.read_text(),
        )
        self.assertNotIn('private-example', config.read_text())
        self.assertLess(
            self.commands.index(start),
            self.commands.index(
                [
                    'systemctl',
                    'enable',
                    '--now',
                    'senko-bus.service',
                    'senka-core.service',
                ]
            ),
        )
        install(
            'desktop',
            self.credentials,
            self.layout,
            hybrid=True,
            tools='write',
        )
        install('desktop', self.credentials, self.layout)
        self.assertEqual(
            environment_values(config)['SENKO_LOCAL_TOOLS'], 'write'
        )
        self.assertEqual(self.commands.count(start), 3)
        install('desktop', self.credentials, self.layout, hybrid=False)
        self.assertIn(
            ['systemctl', 'disable', '--now', 'senka-qwen.service'],
            self.commands,
        )
        self.assertEqual(environment_values(config)['SENKO_HYBRID'], '0')
        self.assertEqual(key.read_text().strip(), secret)

    def test_missing_model_and_redirected_key_fail_before_stopping_services(
        self,
    ) -> None:
        with self.assertRaises(ValueError):
            install('desktop', self.credentials, self.layout, hybrid=True)
        self.qwen_assets()
        key: Path = self.layout.path('/etc/senka-qwen/qwen.key')
        key.parent.mkdir(parents=True)
        key.symlink_to(self.layout.path('/unrelated'))

        with self.assertRaises(ValueError):
            install('desktop', self.credentials, self.layout, hybrid=True)
        self.assertFalse(self.commands)

    def test_keep_credentials_does_not_prompt_or_reenable_telegram(
        self,
    ) -> None:
        config: Path = self.layout.path('/etc/senka/core.env')
        config.parent.mkdir(parents=True)
        config.write_text(
            credential_text(
                {
                    **dict.fromkeys(KEYS, 'existing'),
                    'TELEGRAM_ACCOUNT_ENABLED': 'false',
                    'SENKO_TIMEZONE': 'Europe/Kyiv',
                    'TELEGRAM_API_ID': '123',
                    'TELEGRAM_API_HASH': 'private',
                    'TELEGRAM_OWNER_ID': '42',
                }
            )
        )

        with (
            patch(
                'sys.argv',
                [
                    'install',
                    '--apply',
                    '--desktop-user',
                    'desktop',
                    '--keep-credentials',
                    '--timezone',
                    'Europe/Berlin',
                ],
            ),
            patch('deployment.install.Layout', return_value=self.layout),
            patch('deployment.install.os.geteuid', return_value=0),
            patch('deployment.install.sys.stdin.isatty', return_value=True),
            patch(
                'deployment.install.getpass.getpass',
                side_effect=AssertionError(),
            ),
        ):
            main()

        self.assertEqual(
            environment_values(config)['TELEGRAM_ACCOUNT_ENABLED'], 'false'
        )
        self.assertEqual(
            environment_values(config)['SENKO_TIMEZONE'], 'Europe/Berlin'
        )
        self.assertFalse(
            any(
                'core.telegram.authorize' in command
                for command in self.commands
            )
        )

    def test_upgrade_archives_edits_through_default_skills_link(self) -> None:
        install('desktop', self.credentials, self.layout)
        skills: Path = self.layout.path('/home/Senka/skills')
        self.assertTrue(skills.is_symlink())
        skill: Path = skills / 'memory/SKILL.md'
        skill.write_text('local edit')
        custom: Path = skills / 'memory/notes.md'
        custom.write_text('keep')
        install('desktop', self.credentials, self.layout)
        self.assertEqual(
            skill.read_bytes(),
            (self.layout.source / 'skills/memory/SKILL.md').read_bytes(),
        )
        self.assertEqual(custom.read_text(), 'keep')
        archives: list[Path] = list(
            self.layout.path('/var/backups/senko').glob(
                '*/opt/senko/skills/memory/SKILL.md'
            )
        )
        self.assertEqual(
            [path.read_text() for path in archives], ['local edit']
        )
        self.assertEqual(archives[0].stat().st_mode & 0o777, 0o600)

    def test_fresh_install_then_update_preserves_data_and_starts_services(
        self,
    ) -> None:
        bus: Path = self.layout.path('/run/user/1000/bus')
        bus.parent.mkdir(parents=True)
        bus.touch()
        install('desktop', self.credentials, self.layout)
        memory: Path = self.layout.path('/home/Senka/memory/history.db')
        memory.write_bytes(b'conversation history')
        cache: Path = self.layout.path('/home/Senka/.cache/model')
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b'cached model')
        dotenv: Path = self.layout.target / '.env'
        dotenv.write_text('EXISTING=keep\n')
        venv: Path = self.layout.target / '.venv/marker'
        venv.parent.mkdir()
        venv.write_text('existing environment')
        installed_prompt: Path = self.layout.target / 'senko_prompt.md'
        installed_prompt.write_text('outdated application file')
        updated: str = credential_text(dict.fromkeys(KEYS, 'replacement'))
        self.commands.clear()
        install('desktop', updated, self.layout)
        self.assertEqual(memory.read_bytes(), b'conversation history')
        self.assertEqual(cache.read_bytes(), b'cached model')
        self.assertEqual(dotenv.read_text(), 'EXISTING=keep\n')
        self.assertEqual(venv.read_text(), 'existing environment')
        self.assertEqual(
            installed_prompt.read_text(),
            (self.layout.source / 'senko_prompt.md').read_text(),
        )
        secret: Path = self.layout.path('/etc/senka/core.env')
        self.assertEqual(
            environment_values(secret),
            runtime_settings(dict.fromkeys(KEYS, 'replacement')),
        )
        self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
        self.assertTrue(
            any(
                environment_values(path)
                == runtime_settings(dict.fromkeys(KEYS, 'private-example'))
                for path in self.layout.path('/var/backups/senko').rglob(
                    'core.env'
                )
            )
        )
        self.assertFalse(
            any(
                command[0] in ('useradd', 'groupadd')
                for command in self.commands
            )
        )
        self.assertTrue(
            any(command[:2] == ['uv', 'sync'] for command in self.commands)
        )
        sync_command: list[str] = next(
            command for command in self.commands if command[0] == 'uv'
        )
        self.assertIn('memory', sync_command)
        model_setup: list[str] = next(
            command
            for command in self.commands
            if 'deployment.prepare_models' in command
        )
        self.assertEqual(model_setup[:4], ['runuser', '-u', 'Senka', '--'])
        self.assertLess(
            self.commands.index(model_setup),
            self.commands.index(
                [
                    'systemctl',
                    'enable',
                    '--now',
                    'senko-bus.service',
                    'senka-core.service',
                ]
            ),
        )
        self.assertTrue(
            (self.layout.target / 'docs/release-0.5.0.md').is_file()
        )
        launcher: Path = self.desktop_home / '.local/bin/senko'
        self.assertEqual(
            launcher.resolve(), self.layout.target / 'scripts/senko'
        )
        self.assertEqual(
            (
                self.desktop_home
                / '.config/systemd/user/default.target.wants'
                / CLIENT_UNIT
            ).resolve(),
            self.layout.path(f'/etc/systemd/user/{CLIENT_UNIT}'),
        )
        self.assertIn(
            [
                'systemctl',
                'enable',
                '--now',
                'senko-bus.service',
                'senka-core.service',
            ],
            self.commands,
        )
        self.assertTrue(
            any(
                command[-3:] == ['enable', '--now', CLIENT_UNIT]
                for command in self.commands
            )
        )
        stops: int = self.commands.index(
            ['systemctl', 'stop', 'senka-core.service']
        )
        sync: int = next(
            index
            for index, command in enumerate(self.commands)
            if command[0] == 'uv'
        )
        self.assertLess(stops, sync)
        self.assertNotIn('private-example', self.output.getvalue())
        self.assertNotIn('replacement', self.output.getvalue())

    def test_telegram_login_uses_core_environment_and_preserves_session_before_starting_core(
        self,
    ) -> None:
        values: dict[str, str] = {
            **dict.fromkeys(KEYS, 'private-core-secret'),
            'TELEGRAM_BOT_TOKEN': 'private-bot-secret',
            'TELEGRAM_OWNER_ID': '42',
            'TELEGRAM_API_ID': '123',
            'TELEGRAM_API_HASH': 'private-app-secret',
            'TELEGRAM_ACCOUNT_ENABLED': 'true',
        }
        state: Path = self.layout.path(
            '/home/Senka/.local/share/senko/telegram'
        )
        state.mkdir(parents=True)
        session: Path = state / 'account.session'
        session.write_bytes(b'preserved existing authorization')

        with patch(
            'deployment.install.run', side_effect=self.command
        ) as runner:
            install('desktop', credential_text(values), self.layout)
        authorization: list[str] = [
            'runuser',
            '-u',
            'Senka',
            '--',
            str(self.layout.target / '.venv/bin/python'),
            '-m',
            'core.telegram.authorize',
            '--qr',
        ]
        login: Any = next(
            call
            for call in runner.call_args_list
            if call.args[0] == authorization
        )
        self.assertEqual(login.kwargs['cwd'], self.layout.target)
        environment: dict[str, str] = login.kwargs['env']
        self.assertEqual(
            environment['HOME'], str(self.layout.path('/home/Senka'))
        )
        self.assertEqual(environment['TELEGRAM_STATE_DIR'], str(state))

        for key in TELEGRAM_CREDENTIAL_KEYS:
            self.assertEqual(environment[key], values[key])
        self.assertEqual(
            session.read_bytes(), b'preserved existing authorization'
        )
        self.assertLess(
            self.commands.index(authorization),
            self.commands.index(
                [
                    'systemctl',
                    'enable',
                    '--now',
                    'senko-bus.service',
                    'senka-core.service',
                ]
            ),
        )

        for secret in (
            'private-core-secret',
            'private-bot-secret',
            'private-app-secret',
        ):
            self.assertNotIn(secret, str(self.commands))
            self.assertNotIn(secret, self.output.getvalue())

    def test_account_login_uses_configured_state_directory_in_core_working_directory(
        self,
    ) -> None:
        core: pwd.struct_passwd = pwd.struct_passwd(
            ('Senka', 'x', 801, 801, '', '/home/Senka', '/usr/sbin/nologin')
        )
        configured: str
        expected: Path

        for configured, expected in (
            ('~/telegram-data', self.layout.path('/home/Senka/telegram-data')),
            ('relative-telegram', self.layout.target / 'relative-telegram'),
            (
                '/var/lib/senko/telegram',
                self.layout.path('/var/lib/senko/telegram'),
            ),
        ):
            with self.subTest(path=configured):
                values: dict[str, str] = {
                    **dict.fromkeys(KEYS, 'private-example'),
                    'TELEGRAM_OWNER_ID': '42',
                    'TELEGRAM_API_ID': '123',
                    'TELEGRAM_API_HASH': 'private-app-secret',
                    'TELEGRAM_ACCOUNT_ENABLED': 'true',
                    'TELEGRAM_STATE_DIR': configured,
                }
                config: Path = self.layout.path('/etc/senka/core.env')
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(credential_text(values))

                with patch('deployment.install.run') as runner:
                    configure_telegram(self.layout, core)
                runner.assert_called_once()
                self.assertEqual(
                    runner.call_args.kwargs['env']['TELEGRAM_STATE_DIR'],
                    str(expected),
                )
                self.assertEqual(
                    runner.call_args.kwargs['cwd'], self.layout.target
                )
                self.assertTrue(expected.is_dir())
                self.assertEqual(expected.stat().st_mode & 0o777, 0o700)

    def test_bot_only_install_does_not_request_account_login(self) -> None:
        values: dict[str, str] = {
            **dict.fromkeys(KEYS, 'private-example'),
            'TELEGRAM_BOT_TOKEN': 'private-bot-secret',
            'TELEGRAM_OWNER_ID': '42',
        }
        install('desktop', credential_text(values), self.layout)
        self.assertFalse(
            any(
                'core.telegram.authorize' in command
                for command in self.commands
            )
        )
        self.assertEqual(
            environment_values(self.layout.path('/etc/senka/core.env')),
            runtime_settings(values),
        )

    def test_failed_telegram_login_does_not_start_services(self) -> None:
        def fail_login(
            arguments: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if 'core.telegram.authorize' in arguments:
                raise subprocess.CalledProcessError(1, arguments)
            return self.command(arguments, **kwargs)

        values: dict[str, str] = {
            **dict.fromkeys(KEYS, 'private-example'),
            'TELEGRAM_OWNER_ID': '42',
            'TELEGRAM_API_ID': '123',
            'TELEGRAM_API_HASH': 'private-app-secret',
            'TELEGRAM_ACCOUNT_ENABLED': 'true',
        }

        with patch('deployment.install.run', side_effect=fail_login):
            with self.assertRaises(subprocess.CalledProcessError):
                install('desktop', credential_text(values), self.layout)

        self.assertFalse(
            any(
                'enable' in command or 'restart' in command
                for command in self.commands
            )
        )
        self.assertTrue(self.layout.path('/etc/senka/core.env').exists())

    def test_offline_desktop_is_enabled_for_next_login(self) -> None:
        install('desktop', self.credentials, self.layout)
        # Повторний запуск зі встановленої копії не повинен копіювати
        # файли самі в себе.
        installed_layout: Layout = Layout(self.layout.root, self.layout.target)
        install('desktop', self.credentials, installed_layout)
        self.assertFalse(any('--user' in command for command in self.commands))
        self.assertTrue(
            (
                self.desktop_home
                / '.config/systemd/user/default.target.wants'
                / CLIENT_UNIT
            ).is_symlink()
        )
        self.assertIn('next login', self.output.getvalue())

    def test_existing_authorized_desktop_is_preserved(self) -> None:
        from deployment.configure_dbus import bus_config

        policy: Path = self.layout.path('/etc/senko-bus/bus.conf')
        policy.parent.mkdir(parents=True)
        policy.write_text(
            bus_config(801, [1001], Path('/run/senko/senko.sock'))
        )
        install('desktop', self.credentials, self.layout)
        self.assertIn('org.senko.Desktop.u1001', policy.read_text())
        self.assertIn('org.senko.Desktop.u1000', policy.read_text())

    def test_failed_dependency_sync_can_be_retried_without_recreating_accounts(
        self,
    ) -> None:
        def fail_sync(
            arguments: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if arguments[0] == 'uv':
                raise subprocess.CalledProcessError(1, arguments)
            return self.command(arguments, **kwargs)

        with patch('deployment.install.run', side_effect=fail_sync):
            with self.assertRaises(subprocess.CalledProcessError):
                install('desktop', self.credentials, self.layout)

        self.assertFalse(any('enable' in command for command in self.commands))
        self.commands.clear()
        install('desktop', self.credentials, self.layout)
        self.assertFalse(
            any(
                command[0] in ('useradd', 'groupadd')
                for command in self.commands
            )
        )
        self.assertTrue(self.layout.path('/etc/senka/core.env').exists())

    def test_unrelated_launcher_is_preserved_before_stopping_any_service(
        self,
    ) -> None:
        launcher: Path = self.desktop_home / '.local/bin/senko'
        launcher.parent.mkdir(parents=True)
        launcher.write_text('my command')

        with self.assertRaisesRegex(ValueError, 'unrelated file'):
            install('desktop', self.credentials, self.layout)
        self.assertEqual(launcher.read_text(), 'my command')
        self.assertEqual(self.commands, [])

    def test_rejects_redirected_application_before_commands(self) -> None:
        self.layout.target.mkdir(parents=True)
        victim: Path = self.layout.path('/preserve')
        victim.mkdir()
        (self.layout.target / 'core').symlink_to(
            victim, target_is_directory=True
        )

        with self.assertRaisesRegex(ValueError, 'redirected application'):
            install('desktop', self.credentials, self.layout)
        self.assertEqual(self.commands, [])
        self.assertEqual(list(victim.iterdir()), [])

    def test_upgrade_repairs_missing_cudnn_without_enabling_network(
        self,
    ) -> None:
        install('desktop', self.credentials, self.layout)
        packages: Path = (
            self.layout.target / '.venv/lib/python3.14/site-packages'
        )
        (packages / 'nvidia_cudnn_cu12-9.24.dist-info').mkdir(parents=True)
        self.commands.clear()

        install('desktop', self.credentials, self.layout, offline=True)

        commands: list[list[str]] = [
            command for command in self.commands if command[0] == 'uv'
        ]
        self.assertIn('--offline', commands[0])
        self.assertEqual(
            commands[1],
            [*commands[0], '--reinstall-package', 'nvidia-cudnn-cu12'],
        )

    def test_existing_empty_opt_directory_is_allowed_in_preview(self) -> None:
        self.layout.target.mkdir(parents=True)
        preflight('desktop', self.layout)
        self.assertEqual(self.commands, [])
        self.assertEqual(list(self.layout.target.iterdir()), [])

    def test_offline_provisioning_is_cache_only_and_model_environment_has_no_secrets(
        self,
    ) -> None:
        with patch(
            'deployment.install.run', side_effect=self.command
        ) as runner:
            install('desktop', self.credentials, self.layout, offline=True)
        sync: list[str] = next(
            command for command in self.commands if command[0] == 'uv'
        )
        self.assertIn('--extra', sync)
        self.assertIn('memory', sync)
        self.assertIn('--offline', sync)
        self.assertIn('--no-python-downloads', sync)
        call: Any = next(
            call
            for call in runner.call_args_list
            if 'deployment.prepare_models' in call.args[0]
        )
        self.assertIn('--offline', call.args[0])
        environment: dict[str, str] = call.kwargs['env']
        self.assertEqual(
            environment['HOME'], str(self.layout.path('/home/Senka'))
        )
        self.assertEqual(environment['CUDA_VISIBLE_DEVICES'], '')
        self.assertEqual(
            environment['SENKO_MEMORY_MODEL'],
            str(self.layout.path('/home/Senka/models/memory-embedding')),
        )

        for key in (*KEYS, 'PYTHONPATH', 'HF_TOKEN', 'TELEGRAM_API_HASH'):
            self.assertNotIn(key, environment)

    def test_failed_model_preparation_never_starts_services_and_can_retry(
        self,
    ) -> None:
        def fail_models(
            arguments: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if 'deployment.prepare_models' in arguments:
                raise subprocess.CalledProcessError(1, arguments)
            return self.command(arguments, **kwargs)

        with (
            patch('deployment.install.run', side_effect=fail_models),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            install('desktop', self.credentials, self.layout)
        self.assertFalse(
            any(
                'enable' in command or 'restart' in command
                for command in self.commands
            )
        )
        self.commands.clear()
        install('desktop', self.credentials, self.layout)
        self.assertTrue(any('restart' in command for command in self.commands))
        self.assertFalse(
            any(
                command[0] in ('useradd', 'groupadd')
                for command in self.commands
            )
        )

    def test_real_skill_directory_updates_are_unprivileged_and_collisions_preflighted(
        self,
    ) -> None:
        skills: Path = self.layout.path('/home/Senka/skills')
        skills.mkdir(parents=True)
        (skills / 'my-custom').mkdir()
        (skills / 'my-custom/SKILL.md').write_text('custom')

        with patch(
            'deployment.install.run', side_effect=self.command
        ) as runner:
            install('desktop', self.credentials, self.layout)
        call: Any = next(
            call
            for call in runner.call_args_list
            if 'deployment.prepare_skills' in call.args[0]
        )
        self.assertEqual(call.args[0][:4], ['runuser', '-u', 'Senka', '--'])
        self.assertIn(str(skills), call.args[0])
        self.assertEqual((skills / 'my-custom/SKILL.md').read_text(), 'custom')
        (skills / 'communication').symlink_to(
            skills / 'my-custom', target_is_directory=True
        )
        self.commands.clear()

        with self.assertRaisesRegex(
            ValueError, 'symlink|redirected bundled skill'
        ):
            install('desktop', self.credentials, self.layout)
        self.assertEqual(self.commands, [])

    def test_invalid_runtime_configuration_fails_before_host_commands(
        self,
    ) -> None:
        invalid: str = credential_text(
            {
                **dict.fromkeys(KEYS, 'secret'),
                'SENKO_WHISPER_DEVICE': 'cpu',
                'SENKO_WHISPER_COMPUTE_TYPE': 'float16',
            }
        )
        with self.assertRaisesRegex(ValueError, 'CPU/auto'):
            install('desktop', invalid, self.layout)

        self.assertEqual(self.commands, [])
        self.assertFalse(self.layout.target.exists())
