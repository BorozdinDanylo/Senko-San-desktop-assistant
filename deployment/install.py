# Інсталятор перевіряє систему, готує файли й налаштовує служби Core та
# Desktop.

"""Install or update a system instance; preview by default, --apply changes the host."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import getpass
import grp
import math
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from deployment.configure_dbus import bus_config


SOURCE: Path = Path(__file__).resolve().parents[1]
PAYLOAD: tuple[str, ...] = (
    'pyproject.toml',
    'uv.lock',
    'README.md',
    'core',
    'client',
    'protocol',
    'deployment',
    'skills',
    'scripts',
    'docs',
    'senko_prompt.md',
    'local_prompt.md',
)
KEYS: tuple[str, ...] = (
    'OPENAI_API_KEY',
    'SENKO_SAN_API_KEY',
    'SENKO_SAN_VOICE_ID',
)
TELEGRAM_CREDENTIAL_KEYS: tuple[str, ...] = (
    'TELEGRAM_BOT_TOKEN',
    'TELEGRAM_OWNER_ID',
    'TELEGRAM_API_ID',
    'TELEGRAM_API_HASH',
)
TELEGRAM_KEYS: tuple[str, ...] = (
    *TELEGRAM_CREDENTIAL_KEYS,
    'TELEGRAM_ACCOUNT_ENABLED',
    'TELEGRAM_ACCOUNT_CHAT_IDS',
    'TELEGRAM_STATE_DIR',
)
RUNTIME_KEYS: tuple[str, ...] = (
    'SENKO_TTS_PROVIDER',
    'SENKO_VS_RUNTIME_DIR',
    'SENKO_VS_PROFILE_ID',
    'SENKO_WHISPER_MODEL',
    'SENKO_WHISPER_DEVICE',
    'SENKO_WHISPER_COMPUTE_TYPE',
    'SENKO_WHISPER_CPU_THREADS',
    'SENKO_WHISPER_LANGUAGE',
    'SENKO_WHISPER_TIMEOUT',
    'SENKO_MEMORY_ROOT',
    'SENKO_MEMORY_MODEL',
    'SENKO_MEMORY_DATABASE',
    'SENKO_TIMEZONE',
    'SENKO_SCHEDULER_DB',
    'SENKO_MONTHLY_EUR',
    'SENKO_USD_PER_EUR',
    'SENKO_MCP_DAILY_TOKENS',
    'SENKO_MCP_RULES',
    'SENKO_USAGE_DB',
    'SENKO_CACHE_PAUSE',
    'SENKO_MEMORY_DEVICE',
    'SENKO_MEMORY_TIMEOUT',
    'SENKO_MEMORY_PYTHON',
)
SYSTEM_UNITS: tuple[str, ...] = ('senko-bus.service', 'senka-core.service')
QWEN_UNIT: str = 'senka-qwen.service'
QWEN_ENV: str = '/etc/senka/qwen.env'
QWEN_KEY: str = '/etc/senka-qwen/qwen.key'
QWEN_DEFAULTS: dict[str, str] = {
    'SENKO_SERVER': '/usr/lib/ollama/llama-server',
    'SENKO_GGUF': '/opt/senko-models/Qwen3.5-9B-Q4_K_M.gguf',
    'SENKO_PORT': '18089',
    'SENKO_ALIAS': 'senka',
    'SENKO_CONTEXT': '4096',
    'SENKO_LOCAL_TOOLS': 'read',
    'SENKO_KEY_FILE': QWEN_KEY,
    'SENKO_ACCOUNT_SEND': '0',
    'SENKO_ACCOUNT_TASKS': '0',
    'SENKO_CODEX_EDIT': '0',
}
CLIENT_UNIT: str = 'senka-client.service'


@dataclass(frozen=True)
class Layout:
    root: Path = Path('/')
    source: Path = SOURCE

    def path(self, absolute: str) -> Path:
        return self.root / absolute.lstrip('/')

    @property
    def target(self) -> Path:
        return self.path('/opt/senko')


def run(
    arguments: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(arguments, check=check, cwd=cwd, env=env, text=True)


def parse_environment(
    text: str, label: str = 'configuration'
) -> dict[str, str]:
    """Read single-line dotenv/systemd entries literally, without expansion or execution."""
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match: re.Match[str] | None = re.fullmatch(
            r'\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*', line
        )
        if match is None:
            raise ValueError(
                f'Unsupported environment syntax in {label}, line {number}; values hidden'
            )
        key: str = match[1]
        value: str = match[2]

        if value.startswith(('"', "'")):
            quoted: re.Match[str] | None = re.fullmatch(
                r'''("(?:[^"\\]|\\.)*"|'[^']*')\s*(?:#.*)?''', value
            )
            if quoted is None:
                raise ValueError(
                    f'Unsupported quoted value in {label}, line {number}; values hidden'
                )
            value = quoted[1][1:-1]
            if quoted[1].startswith('"'):
                value = re.sub(r'\\([\\"$`])', r'\1', value)
        else:
            value = re.split(r'\s+#', value, maxsplit=1)[0].rstrip()
        values[key] = value

    return values


def environment_values(source: Path) -> dict[str, str]:
    return (
        parse_environment(source.read_text(encoding='utf-8'), str(source))
        if source.exists()
        else {}
    )


def runtime_settings(values: dict[str, str]) -> dict[str, str]:
    """Preserve explicit settings and complete runtime defaults before changing services."""
    result: dict[str, str] = dict(values)
    defaults: dict[str, str] = {
        'SENKO_WHISPER_MODEL': 'large-v3',
        'SENKO_WHISPER_DEVICE': 'cuda',
        'SENKO_WHISPER_CPU_THREADS': '2',
        'SENKO_WHISPER_LANGUAGE': 'uk',
        'SENKO_WHISPER_TIMEOUT': '180',
        'SENKO_MEMORY_ROOT': '/home/Senka/memory',
        'SENKO_MEMORY_MODEL': '/home/Senka/models/memory-embedding',
    }
    key: str
    default: str

    for key, default in defaults.items():
        if not result.get(key, '').strip():
            result[key] = default

    for key in (
        'SENKO_MONTHLY_EUR',
        'SENKO_USD_PER_EUR',
        'SENKO_CACHE_PAUSE',
        'SENKO_MEMORY_TIMEOUT',
    ):
        if key in result:
            try:
                amount: float = float(result[key])
            except ValueError:
                raise ValueError(f'Invalid {key}, value hidden') from None

            if (
                not math.isfinite(amount)
                or amount < 0
                or (amount == 0 and key != 'SENKO_MONTHLY_EUR')
            ):
                raise ValueError(f'Invalid {key}, value hidden')

    if not result.get('SENKO_MCP_DAILY_TOKENS', '0').isdecimal():
        raise ValueError('Invalid SENKO_MCP_DAILY_TOKENS')
    if result.get('SENKO_MEMORY_DEVICE', 'cpu') not in {'cpu', 'cuda'}:
        raise ValueError('Invalid SENKO_MEMORY_DEVICE')

    for key in ('SENKO_MEMORY_PYTHON', 'SENKO_USAGE_DB'):
        if key in result and not Path(result[key]).is_absolute():
            raise ValueError(f'{key} requires an absolute path')

    if not isinstance(json.loads(result.get('SENKO_MCP_RULES', '{}')), dict):
        raise ValueError('SENKO_MCP_RULES requires a JSON object')
    device: str = result['SENKO_WHISPER_DEVICE']
    if device not in {'cpu', 'cuda', 'auto'}:
        raise ValueError('SENKO_WHISPER_DEVICE must be cpu, cuda or auto')
    if not result.get('SENKO_WHISPER_COMPUTE_TYPE', '').strip():
        result['SENKO_WHISPER_COMPUTE_TYPE'] = (
            'float16' if device == 'cuda' else 'int8'
        )

    if result['SENKO_WHISPER_COMPUTE_TYPE'] not in {
        'default',
        'auto',
        'int8',
        'int8_float32',
        'int8_float16',
        'int8_bfloat16',
        'int16',
        'float16',
        'float32',
        'bfloat16',
    }:
        raise ValueError(
            'Unsupported SENKO_WHISPER_COMPUTE_TYPE; value hidden'
        )
    if device in {'cpu', 'auto'} and result['SENKO_WHISPER_COMPUTE_TYPE'] in {
        'float16',
        'int8_float16',
    }:
        raise ValueError(
            'CPU/auto Whisper requires a CPU compute type such as int8 or float32'
        )

    for key in ('SENKO_WHISPER_CPU_THREADS',):
        if (
            not result[key].isascii()
            or not result[key].isdecimal()
            or int(result[key]) <= 0
        ):
            raise ValueError(f'{key} must be a positive integer; value hidden')

    try:
        timeout: float = float(result['SENKO_WHISPER_TIMEOUT'])
    except ValueError:
        raise ValueError(
            'SENKO_WHISPER_TIMEOUT must be a positive finite number; value hidden'
        ) from None

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError(
            'SENKO_WHISPER_TIMEOUT must be a positive finite number; value hidden'
        )
    if not re.fullmatch(r'[a-z]{2,3}', result['SENKO_WHISPER_LANGUAGE']):
        raise ValueError(
            'SENKO_WHISPER_LANGUAGE must be a two/three-letter language code'
        )

    for key in ('SENKO_MEMORY_DATABASE', 'SENKO_SCHEDULER_DB'):
        if not result.get(key, '').strip():
            result[key] = str(
                Path(result['SENKO_MEMORY_ROOT'])
                / (
                    'semantic.sqlite3'
                    if key == 'SENKO_MEMORY_DATABASE'
                    else 'scheduler.db'
                )
            )

    for key in (
        'SENKO_MEMORY_ROOT',
        'SENKO_MEMORY_MODEL',
        'SENKO_MEMORY_DATABASE',
        'SENKO_SCHEDULER_DB',
    ):
        if result[key] == '~' or result[key].startswith('~/'):
            result[key] = str(Path('/home/Senka') / result[key][2:])
        if not Path(result[key]).is_absolute():
            raise ValueError(f'{key} must be an absolute path; value hidden')

    if result['SENKO_WHISPER_MODEL'] == '~' or result[
        'SENKO_WHISPER_MODEL'
    ].startswith('~/'):
        result['SENKO_WHISPER_MODEL'] = str(
            Path('/home/Senka') / result['SENKO_WHISPER_MODEL'][2:]
        )
    if result.get('SENKO_TIMEZONE', '').strip():
        ZoneInfo(result['SENKO_TIMEZONE'])
    else:
        result['SENKO_TIMEZONE'] = 'Europe/Berlin'
    return result


def telegram_account_configured(values: dict[str, str]) -> bool:
    owner: str = values.get('TELEGRAM_OWNER_ID', '').strip()
    api_id: str = values.get('TELEGRAM_API_ID', '').strip()
    api_hash: str = values.get('TELEGRAM_API_HASH', '').strip()
    if values.get('TELEGRAM_BOT_TOKEN', '').strip() and not owner:
        raise ValueError('TELEGRAM_BOT_TOKEN requires TELEGRAM_OWNER_ID')
    enabled: bool = values.get(
        'TELEGRAM_ACCOUNT_ENABLED', ''
    ).strip().lower() in {'1', 'true', 'yes'}
    if (api_id or api_hash or enabled) and not (owner and api_id and api_hash):
        raise ValueError(
            'Telegram account requires TELEGRAM_OWNER_ID, TELEGRAM_API_ID and TELEGRAM_API_HASH'
        )

    for key in ('TELEGRAM_OWNER_ID', 'TELEGRAM_API_ID'):
        value: str = values.get(key, '').strip()
        if value and (
            not value.isascii() or not value.isdecimal() or int(value) <= 0
        ):
            raise ValueError(
                f'{key} must be a positive numeric ID; value hidden'
            )

    return bool(owner and api_id and api_hash)


def required_keys(values: dict[str, str]) -> tuple[str, ...]:
    provider: str = values.get("SENKO_TTS_PROVIDER", "fish")
    if provider not in ("fish", "voicestudio"):
        raise ValueError("Invalid SENKO_TTS_PROVIDER")
    return ("OPENAI_API_KEY",) if provider == "voicestudio" else KEYS


def credential_text(values: dict[str, str]) -> str:
    telegram_account_configured(values)
    if any(not values.get(key, '').strip() for key in required_keys(values)):
        raise ValueError(
            'Required Core credentials are missing; values hidden'
        )
    return environment_text(values)


def environment_text(values: dict[str, str]) -> str:
    lines: list[str] = []
    for key, value in values.items():
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
            raise ValueError('Invalid environment key; values hidden')
        if any(character in value for character in '\n\r\0'):
            raise ValueError(f'{key} must be a single-line value')
        escaped: str = value.replace('\\', '\\\\').replace('"', '\\"')
        lines.append(f'{key}="{escaped}"\n')

    return ''.join(lines)


def collect_credentials(layout: Layout) -> str:
    values: dict[str, str] = {}
    # Захищена конфігурація інсталяції має пріоритет над застарілими
    # параметрами та значеннями з репозиторію.
    for source in (layout.source / '.env', layout.target / '.env'):
        current: dict[str, str] = {
            key: value
            for key, value in environment_values(source).items()
            if key in (*KEYS, *TELEGRAM_KEYS, *RUNTIME_KEYS)
        }
        if (
            current.get('SENKO_WHISPER_DEVICE')
            and 'SENKO_WHISPER_COMPUTE_TYPE' not in current
        ):
            values.pop('SENKO_WHISPER_COMPUTE_TYPE', None)

        if current.get('SENKO_MEMORY_ROOT'):
            for key in ('SENKO_MEMORY_DATABASE', 'SENKO_SCHEDULER_DB'):
                if key not in current:
                    values.pop(key, None)
        values.update(current)

    protected: dict[str, str] = environment_values(
        layout.path('/etc/senka/core.env')
    )
    if (
        protected.get('SENKO_WHISPER_DEVICE')
        and 'SENKO_WHISPER_COMPUTE_TYPE' not in protected
    ):
        values.pop('SENKO_WHISPER_COMPUTE_TYPE', None)

    if protected.get('SENKO_MEMORY_ROOT'):
        for key in ('SENKO_MEMORY_DATABASE', 'SENKO_SCHEDULER_DB'):
            if key not in protected:
                values.pop(key, None)
    values.update(protected)
    print(
        'Telegram settings are optional; leave their fields empty to skip an unconfigured integration.'
    )

    for key in (*required_keys(values), *TELEGRAM_CREDENTIAL_KEYS):
        suffix: str = (
            ' (key detected in existing environment; press Enter to keep): '
            if values.get(key)
            else ': '
        )
        replacement: str = getpass.getpass(key + suffix)
        if replacement:
            values[key] = replacement

    if telegram_account_configured(values):
        values['TELEGRAM_ACCOUNT_ENABLED'] = 'true'
    return credential_text(runtime_settings(values))


def safe_directory(path: Path) -> None:
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError(f'Refusing symlink directory: {parent}')

    if path.exists() and not path.is_dir():
        raise ValueError(f'Expected a directory: {path}')


def preflight(desktop_user: str, layout: Layout) -> None:
    if (
        sys.platform != 'linux'
        or not layout.path('/run/systemd/system').is_dir()
    ):
        raise ValueError('This installer requires Linux booted with systemd')
    desktop: pwd.struct_passwd = pwd.getpwnam(desktop_user)
    if desktop.pw_uid == 0 or desktop_user in ('Senka', 'senko-bus'):
        raise ValueError(
            'Choose your regular desktop login, distinct from Core'
        )

    for command in (
        'uv',
        'dbus-daemon',
        'systemctl',
        'systemd-analyze',
        'useradd',
        'usermod',
        'groupadd',
        'runuser',
    ):
        if shutil.which(command) is None:
            raise ValueError(f'Missing system prerequisite: {command}')

    for path in (
        layout.target,
        layout.path('/etc/senko-bus'),
        layout.path('/etc/senka'),
        layout.path('/etc/systemd/system'),
        layout.path('/etc/systemd/user'),
        layout.path('/home/Senka'),
        Path(desktop.pw_dir) / '.local/bin',
        Path(desktop.pw_dir) / '.config/systemd/user/default.target.wants',
    ):
        safe_directory(path)

    for name in ('Senka', 'senko-bus'):
        try:
            account: pwd.struct_passwd = pwd.getpwnam(name)
        except KeyError:
            continue

        if account.pw_uid in (0, desktop.pw_uid):
            raise ValueError(f'Unsafe UID for service account {name}')
        if name == 'Senka' and account.pw_dir != '/home/Senka':
            raise ValueError(
                'Existing Senka account must have home /home/Senka'
            )

    for name in PAYLOAD:
        source: Path = layout.source / name
        if not source.exists():
            raise ValueError(
                f'Installation source is incomplete: missing {name}'
            )
    # До будь-якого запису від root відхиляємо шляхи, що перенаправляють
    # запис в інше місце.
    for name in PAYLOAD:
        destination: Path = layout.target / name
        if destination.is_symlink():
            raise ValueError(
                f'Refusing redirected application path: {destination}'
            )

        if destination.is_dir():
            for entry in destination.rglob('*'):
                if entry.is_symlink():
                    raise ValueError(
                        f'Refusing redirected application path: {entry}'
                    )

    for path in (
        layout.path('/etc/senka/core.env'),
        layout.path('/etc/senko-bus/bus.conf'),
        layout.path('/etc/senko-bus/core.env'),
        layout.path(QWEN_ENV),
        *[
            layout.path(f'/etc/systemd/system/{unit}')
            for unit in (*SYSTEM_UNITS, QWEN_UNIT)
        ],
        layout.path(f'/etc/systemd/user/{CLIENT_UNIT}'),
    ):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f'Refusing redirected configuration: {path}')

    wants: Path = (
        Path(desktop.pw_dir)
        / '.config/systemd/user/default.target.wants'
        / CLIENT_UNIT
    )
    if wants.exists() and not wants.is_symlink():
        raise ValueError(f'Refusing to overwrite an unrelated file: {wants}')
    skills: Path = layout.path('/home/Senka/skills')
    from deployment.prepare_skills import bundled_files

    managed: list[Path] = bundled_files(layout.source / 'skills')
    if (
        skills.is_symlink()
        and skills.resolve() != (layout.target / 'skills').resolve()
    ):
        raise ValueError(
            'Existing skills link points elsewhere; resolve the conflict before installing'
        )

    if skills.exists() and not skills.is_symlink():
        safe_directory(skills)
        for source in managed:
            destination: Path = skills / source.relative_to(
                layout.source / 'skills'
            )
            safe_directory(destination.parent)
            if destination.is_symlink():
                raise ValueError(
                    f'Refusing redirected bundled skill: {destination}'
                )
            if destination.exists() and not destination.is_file():
                raise ValueError(
                    f'Conflicting bundled skill path: {destination}'
                )


def user_command(
    desktop: pwd.struct_passwd, arguments: list[str], layout: Layout
) -> list[str]:
    runtime: Path = layout.path(f'/run/user/{desktop.pw_uid}')
    return [
        'runuser',
        '-u',
        desktop.pw_name,
        '--',
        'env',
        f'HOME={desktop.pw_dir}',
        f'XDG_RUNTIME_DIR={runtime}',
        f'DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus',
        'systemctl',
        '--user',
        *arguments,
    ]


def owned_directory(path: Path, uid: int, gid: int, mode: int = 0o755) -> None:
    safe_directory(path)
    if not path.exists():
        owned_directory(path.parent, uid, gid)
        path.mkdir(mode=mode)
        os.chown(path, uid, gid)


def replace_link(path: Path, destination: Path, uid: int, gid: int) -> None:
    if path.is_symlink() and path.readlink() == destination:
        return
    if path.exists() and not path.is_symlink():
        raise ValueError(f'Refusing to overwrite an unrelated file: {path}')
    temporary: Path = path.with_name(path.name + '.senko-new')
    if temporary.exists() or temporary.is_symlink():
        raise ValueError(
            f'Temporary launcher path already exists: {temporary}'
        )
    temporary.symlink_to(destination)
    os.lchown(temporary, uid, gid)
    temporary.replace(path)


def write_config(path: Path, content: str, gid: int, backup: Path) -> None:
    safe_directory(path.parent)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'Refusing redirected configuration: {path}')

    if path.exists():
        archived: Path = backup / str(path).lstrip('/')
        archived.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        shutil.copyfile(path, archived)
        archived.chmod(0o600)
    descriptor: int
    temporary_name: str
    descriptor, temporary_name = tempfile.mkstemp(
        prefix='.senko-', dir=path.parent
    )
    temporary: Path = Path(temporary_name)

    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

        os.chown(temporary, 0, gid)
        mode: int = (
            0o600
            if path.parent.name == 'senka'
            else 0o640
            if path.parent.name in {'senko-bus', 'senka-qwen'}
            else 0o644
        )
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def desktop_uids(layout: Layout, desktop_uid: int) -> list[int]:
    uids: set[int] = {desktop_uid}
    policy: Path = layout.path('/etc/senko-bus/bus.conf')
    if policy.exists():
        root: ET.Element = ET.fromstring(policy.read_text())
        for entry in root.findall('policy'):
            for allow in entry.findall('allow'):
                match: re.Match[str] | None = re.fullmatch(
                    r'org\.senko\.Desktop\.u(\d+)', allow.get('own', '')
                )
                if match and entry.get('user') == match[1]:
                    uids.add(int(match[1]))
    return sorted(uids)


def configure_telegram(layout: Layout, core: pwd.struct_passwd) -> None:
    values: dict[str, str] = environment_values(
        layout.path('/etc/senka/core.env')
    )
    enabled: bool = values.get(
        'TELEGRAM_ACCOUNT_ENABLED', 'true'
    ).strip().lower() in {'1', 'true', 'yes'}
    if not telegram_account_configured(values) or not enabled:
        return
    home: Path = layout.path('/home/Senka')
    configured: str = values.get('TELEGRAM_STATE_DIR', '').strip()
    directory: Path

    if not configured:
        directory = home / '.local/share/senko/telegram'
    elif configured == '~' or configured.startswith('~/'):
        directory = home / configured[2:]
    elif configured.startswith('~'):
        raise ValueError(
            'TELEGRAM_STATE_DIR must use an absolute path, a relative path, or ~/'
        )
    else:
        path: Path = Path(configured)
        directory = (
            layout.path(str(path))
            if path.is_absolute()
            else layout.target / path
        )
    owned_directory(directory, core.pw_uid, core.pw_gid, 0o700)
    environment: dict[str, str] = {
        **os.environ,
        **{key: values.get(key, '') for key in TELEGRAM_KEYS},
        'HOME': str(home),
        'TELEGRAM_STATE_DIR': str(directory),
    }
    print(
        'Checking Telegram account authorization as Senka; a QR code appears only if login is needed.'
    )
    run(
        [
            'runuser',
            '-u',
            'Senka',
            '--',
            str(layout.target / '.venv/bin/python'),
            '-m',
            'core.telegram.authorize',
            '--qr',
        ],
        env=environment,
        cwd=layout.target,
    )


def prepare_assets(
    layout: Layout,
    core: pwd.struct_passwd,
    values: dict[str, str],
    backup_stamp: str,
    *,
    offline: bool,
) -> None:
    home: Path = layout.path('/home/Senka')
    environment: dict[str, str] = {
        'PATH': os.environ.get('PATH', os.defpath),
        'HOME': str(home),
        'HF_HUB_DISABLE_TELEMETRY': '1',
        'CUDA_VISIBLE_DEVICES': '',
        **{
            key: values[key]
            for key in (*RUNTIME_KEYS, 'HF_HOME', 'HF_HUB_CACHE')
            if key in values
        },
    }
    # Підміна кореневих каталогів потрібна лише для імітації файлової
    # системи в тестах. Робочі шляхи незмінні.
    for key in (
        'SENKO_MEMORY_ROOT',
        'SENKO_MEMORY_MODEL',
        'SENKO_MEMORY_DATABASE',
        'SENKO_SCHEDULER_DB',
        'HF_HOME',
        'HF_HUB_CACHE',
    ):
        if key in environment and Path(environment[key]).is_absolute():
            environment[key] = str(layout.path(environment[key]))

    whisper: Path = Path(values['SENKO_WHISPER_MODEL'])
    if whisper.is_absolute():
        environment['SENKO_WHISPER_MODEL'] = str(layout.path(str(whisper)))

    for directory in (
        Path(environment['SENKO_MEMORY_ROOT']),
        Path(environment['SENKO_MEMORY_MODEL']).parent,
        Path(environment['SENKO_MEMORY_DATABASE']).parent,
        Path(environment['SENKO_SCHEDULER_DB']).parent,
    ):
        owned_directory(directory, core.pw_uid, core.pw_gid, 0o700)

    command: list[str] = [
        'runuser',
        '-u',
        'Senka',
        '--',
        str(layout.target / '.venv/bin/python'),
        '-m',
        'deployment.prepare_models',
    ]
    if offline:
        command.append('--offline')
    run(command, env=environment, cwd=layout.target)
    skills: Path = layout.path('/home/Senka/skills')

    if not skills.exists() and not skills.is_symlink():
        replace_link(
            skills, layout.target / 'skills', core.pw_uid, core.pw_gid
        )
    elif not skills.is_symlink():
        backups: Path = (
            home / '.local/state/senko/skill-backups' / backup_stamp
        )
        owned_directory(backups, core.pw_uid, core.pw_gid, 0o700)
        run(
            [
                'runuser',
                '-u',
                'Senka',
                '--',
                str(layout.target / '.venv/bin/python'),
                '-m',
                'deployment.prepare_skills',
                '--source',
                str(layout.target / 'skills'),
                '--target',
                str(skills),
                '--backup',
                str(backups),
            ],
            env=environment,
            cwd=layout.target,
        )
        print(f'Bundled skills updated; replaced files backed up in {backups}')


def qwen_settings(
    layout: Layout, hybrid: bool | None, tools: str | None
) -> dict[str, str]:
    existing: dict[str, str] = environment_values(layout.path(QWEN_ENV))
    if hybrid is False:
        return {**existing, 'SENKO_HYBRID': '0'}
    if hybrid is None and existing.get('SENKO_HYBRID') != '1':
        return existing
    settings: dict[str, str] = {
        **QWEN_DEFAULTS,
        **existing,
        'SENKO_HYBRID': '1',
    }
    if tools is not None:
        settings['SENKO_LOCAL_TOOLS'] = tools
    if settings['SENKO_LOCAL_TOOLS'] not in {'none', 'read', 'write'}:
        raise ValueError('Invalid SENKO_LOCAL_TOOLS')
    port: str = settings['SENKO_PORT']
    context: str = settings['SENKO_CONTEXT']
    if (
        not port.isdecimal()
        or not context.isdecimal()
        or not 1 <= int(port) <= 65535
        or int(context) < 2048
    ):
        raise ValueError('Check SENKO_PORT and SENKO_CONTEXT')
    field: str

    for field in ('SENKO_GGUF', 'SENKO_SERVER', 'SENKO_KEY_FILE'):
        if not Path(settings[field]).is_absolute():
            raise ValueError(f'{field} must be an absolute path')

    key: Path = layout.path(settings['SENKO_KEY_FILE'])
    safe_directory(key.parent)
    if key.is_symlink() or (
        key.exists()
        and (
            not key.is_file()
            or key.stat().st_mode & 0o037
            or not key.stat().st_size
        )
    ):
        raise ValueError('Expected a private nonempty Qwen key')
    if not key.exists() and settings['SENKO_KEY_FILE'] != QWEN_KEY:
        raise ValueError('Missing custom Qwen key')

    for field in ('SENKO_SERVER', 'SENKO_GGUF'):
        asset: Path = layout.path(settings[field])
        if (
            not asset.is_file()
            or not asset.stat().st_size
            or (field == 'SENKO_SERVER' and not os.access(asset, os.X_OK))
        ):
            raise ValueError(f'Check {field} before enabling Qwen')

    return settings


def check_qwen_access(layout: Layout, qwen: dict[str, str]) -> None:
    field: str
    for field in ('SENKO_SERVER', 'SENKO_GGUF', 'SENKO_KEY_FILE'):
        asset: Path = layout.path(qwen[field])
        if field == 'SENKO_KEY_FILE' and not asset.exists():
            continue
        run(
            [
                'runuser',
                '-u',
                'Senka',
                '--',
                'test',
                '-x' if field == 'SENKO_SERVER' else '-r',
                str(asset),
            ]
        )


def install(
    desktop_user: str,
    credentials: str,
    layout: Layout,
    *,
    offline: bool = False,
    hybrid: bool | None = None,
    tools: str | None = None,
) -> None:
    values: dict[str, str] = runtime_settings(parse_environment(credentials))
    credentials = credential_text(values)
    preflight(desktop_user, layout)
    qwen: dict[str, str] = qwen_settings(layout, hybrid, tools)
    enabled: bool = qwen.get('SENKO_HYBRID') == '1'
    check_after_creation: bool = False

    if enabled:
        try:
            pwd.getpwnam('Senka')
        except KeyError:
            check_after_creation = True
        else:
            check_qwen_access(layout, qwen)

    # Перевіряємо шлях запуску в домашньому каталозі, поки служби ще
    # працюють.
    desktop: pwd.struct_passwd = pwd.getpwnam(desktop_user)
    uids: list[int] = desktop_uids(layout, desktop.pw_uid)
    launcher: Path = Path(desktop.pw_dir) / '.local/bin/senko'
    if launcher.exists() and not launcher.is_symlink():
        raise ValueError(f'Launcher path is an unrelated file: {launcher}')
    user_available: bool = layout.path(
        f'/run/user/{desktop.pw_uid}/bus'
    ).exists()
    if user_available:
        run(user_command(desktop, ['stop', CLIENT_UNIT], layout), check=False)

    for unit in reversed(SYSTEM_UNITS):
        if layout.path(f'/etc/systemd/system/{unit}').exists():
            run(['systemctl', 'stop', unit])

    if (enabled or hybrid is False) and layout.path(
        f'/etc/systemd/system/{QWEN_UNIT}'
    ).exists():
        run(['systemctl', 'stop', QWEN_UNIT])

    # Для кожного встановлення створюємо окремий каталог резервних копій
    # із часовою міткою UTC.
    layout.target.mkdir(mode=0o755, parents=True, exist_ok=True)
    stamp: str = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup: Path = layout.path('/var/backups/senko') / stamp
    safe_directory(backup.parent)
    backup.mkdir(mode=0o700, parents=True)

    if layout.source.resolve() != layout.target.resolve():
        from deployment.prepare_skills import bundled_files

        skill: Path
        for skill in bundled_files(layout.source / 'skills'):
            relative: Path = skill.relative_to(layout.source)
            installed: Path = layout.target / relative
            if (
                installed.is_file()
                and installed.read_bytes() != skill.read_bytes()
            ):
                archived: Path = backup / 'opt/senko' / relative
                archived.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(installed, archived)
                archived.chmod(0o600)

        for name in PAYLOAD:
            source: Path = layout.source / name
            destination: Path = layout.target / name
            if source.is_dir():
                shutil.copytree(
                    source,
                    destination,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(
                        '__pycache__',
                        '.venv',
                        '*.pyc',
                        '.env',
                        '.git',
                    ),
                )
            else:
                shutil.copy2(source, destination)

    try:
        grp.getgrnam('senko-ipc')
    except KeyError:
        run(['groupadd', '--system', 'senko-ipc'])

    for name, arguments in (
        (
            'Senka',
            ['--user-group', '--create-home', '--home-dir', '/home/Senka'],
        ),
        (
            'senko-bus',
            [
                '--gid',
                'senko-ipc',
                '--home-dir',
                '/nonexistent',
                '--no-create-home',
            ],
        ),
    ):
        try:
            pwd.getpwnam(name)
        except KeyError:
            run(
                [
                    'useradd',
                    '--system',
                    *arguments,
                    '--shell',
                    '/usr/sbin/nologin',
                    name,
                ]
            )

    for user in ('Senka', desktop_user):
        run(['usermod', '-aG', 'senko-ipc', user])
    if check_after_creation:
        check_qwen_access(layout, qwen)
    environment: dict[str, str] = {
        **os.environ,
        'UV_PYTHON_INSTALL_DIR': str(layout.target / 'python'),
    }
    sync: list[str] = [
        'uv',
        'sync',
        '--locked',
        '--all-packages',
        '--extra',
        'memory',
        '--python',
        '3.14',
    ]
    if offline:
        sync.extend(['--offline', '--no-python-downloads'])
    run(sync, env=environment, cwd=layout.target)

    # Видалення пакета CUDA 13 може стерти файли, спільні з пакетом CUDA
    # 12, який залишаємо.
    packages: Path = layout.target / '.venv/lib/python3.14/site-packages'
    if (
        any(packages.glob('nvidia_cudnn_cu12-*.dist-info'))
        and not (packages / 'nvidia/cudnn/lib/libcudnn.so.9').is_file()
    ):
        run(
            [*sync, '--reinstall-package', 'nvidia-cudnn-cu12'],
            env=environment,
            cwd=layout.target,
        )

    run(
        [
            'runuser',
            '-u',
            'Senka',
            '--',
            str(layout.target / '.venv/bin/python'),
            '-c',
            'import senko_protocol; import senko_client',
        ]
    )
    core: pwd.struct_passwd = pwd.getpwnam('Senka')
    ipc_gid: int = grp.getgrnam('senko-ipc').gr_gid
    owned_directory(
        layout.path('/home/Senka/memory'), core.pw_uid, core.pw_gid, 0o700
    )
    prepare_assets(layout, core, values, stamp, offline=offline)

    # Конфігурація шини доступна групі IPC. Каталог з обліковими даними
    # ядра залишаємо закритим для групи.
    for directory, gid, mode in (
        ('/etc/senko-bus', ipc_gid, 0o750),
        ('/etc/senka', 0, 0o700),
    ):
        path: Path = layout.path(directory)
        path.mkdir(mode=mode, parents=True, exist_ok=True)
        os.chown(path, 0, gid)
        path.chmod(mode)

    write_config(
        layout.path('/etc/senko-bus/bus.conf'),
        bus_config(core.pw_uid, uids, Path('/run/senko/senko.sock')),
        ipc_gid,
        backup,
    )
    write_config(
        layout.path('/etc/senko-bus/core.env'),
        'SENKO_SOCKET_PATH=/run/senko/senko.sock\n',
        core.pw_gid,
        backup,
    )
    write_config(layout.path('/etc/senka/core.env'), credentials, 0, backup)

    if enabled and qwen['SENKO_KEY_FILE'] == QWEN_KEY:
        key: Path = layout.path(QWEN_KEY)
        key.parent.mkdir(mode=0o750, exist_ok=True)
        os.chown(key.parent, 0, core.pw_gid)
        key.parent.chmod(0o750)
        if not key.exists():
            write_config(
                key, secrets.token_hex(32) + '\n', core.pw_gid, backup
            )
    if hybrid is not None or (
        enabled and qwen != environment_values(layout.path(QWEN_ENV))
    ):
        write_config(layout.path(QWEN_ENV), environment_text(qwen), 0, backup)
    configure_telegram(layout, core)

    # Системні служби й клієнт користувача мають окремі каталоги
    # systemd.
    for directory in ('/etc/systemd/system', '/etc/systemd/user'):
        layout.path(directory).mkdir(parents=True, exist_ok=True)
    for unit in (*SYSTEM_UNITS, QWEN_UNIT):
        content: str = (layout.target / 'deployment' / unit).read_text()
        if unit in ('senka-core.service', QWEN_UNIT):
            content = content.replace(
                'Group=senka\n', f'Group={grp.getgrgid(core.pw_gid).gr_name}\n'
            )
        write_config(
            layout.path(f'/etc/systemd/system/{unit}'), content, 0, backup
        )

    write_config(
        layout.path(f'/etc/systemd/user/{CLIENT_UNIT}'),
        (layout.target / 'deployment' / CLIENT_UNIT).read_text(),
        0,
        backup,
    )
    owned_directory(launcher.parent, desktop.pw_uid, desktop.pw_gid)
    replace_link(
        launcher,
        layout.target / 'scripts/senko',
        desktop.pw_uid,
        desktop.pw_gid,
    )
    wants: Path = (
        Path(desktop.pw_dir) / '.config/systemd/user/default.target.wants'
    )
    owned_directory(wants, desktop.pw_uid, desktop.pw_gid)
    replace_link(
        wants / CLIENT_UNIT,
        layout.path(f'/etc/systemd/user/{CLIENT_UNIT}'),
        desktop.pw_uid,
        desktop.pw_gid,
    )
    run(
        [
            'systemd-analyze',
            'verify',
            *[
                str(layout.path(f'/etc/systemd/system/{unit}'))
                for unit in (*SYSTEM_UNITS, QWEN_UNIT)
            ],
        ]
    )
    run(['systemctl', 'daemon-reload'])

    if enabled:
        print(
            'Starting Qwen. If startup fails, rerun with --api-only to restore API routing.'
        )
        run(['systemctl', 'enable', '--now', QWEN_UNIT])
    elif hybrid is False:
        run(['systemctl', 'disable', '--now', QWEN_UNIT])
    run(['systemctl', 'enable', '--now', *SYSTEM_UNITS])
    # Після оновлення файлів служби enable --now не перезапускає вже
    # активну службу.
    run(['systemctl', 'restart', 'senka-core.service'])

    if user_available:
        run(user_command(desktop, ['daemon-reload'], layout))
        run(user_command(desktop, ['enable', '--now', CLIENT_UNIT], layout))
    else:
        print(
            'Desktop user manager is unavailable; client enabled for the next login.'
        )
    print(f'Installed. Configuration backups: {backup}')
    print('CLI: ~/.local/bin/senko status (ensure ~/.local/bin is on PATH).')
    print(
        'If group membership was added, log out fully and back in to grant desktop IPC access.'
    )
    print(
        'Check: systemctl status senko-bus.service senka-core.service; systemctl --user status senka-client.service'
    )


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument('--desktop-user', default=os.environ.get('SUDO_USER'))
    parser.add_argument(
        '--apply',
        action='store_true',
        help='Install/update and start services; otherwise preview',
    )
    parser.add_argument(
        '--keep-credentials',
        action='store_true',
        help='Upgrade using only the installed core.env',
    )
    parser.add_argument(
        '--timezone', help='Set the owner timezone, e.g. Europe/Berlin'
    )
    mode: argparse._MutuallyExclusiveGroup = (
        parser.add_mutually_exclusive_group()
    )
    mode.add_argument(
        '--hybrid',
        dest='hybrid',
        action='store_true',
        default=None,
        help='Enable local Qwen routing',
    )
    mode.add_argument(
        '--api-only',
        dest='hybrid',
        action='store_false',
        help='Disable local Qwen routing',
    )
    parser.add_argument(
        '--local-tools',
        choices=('none', 'read', 'write'),
        help='Local capabilities with --hybrid',
    )
    parser.add_argument(
        '--offline',
        action='store_true',
        help='Use cached Python/dependencies/models only; Telegram authorization and started services still use network',
    )
    args: argparse.Namespace = parser.parse_args()
    if args.local_tools and not args.hybrid:
        parser.error('--local-tools requires --hybrid')
    if not args.desktop_user:
        parser.error('Pass --desktop-user YOUR_LOGIN (or run through sudo)')
    layout: Layout = Layout()

    try:
        preflight(args.desktop_user, layout)
        if args.timezone is not None:
            ZoneInfo(args.timezone)
            print(f'Owner timezone: {args.timezone}')
        print(
            f'Install/update {layout.target}; Core user Senka; desktop {args.desktop_user}.'
        )
        print(
            'Preserve memory, reuse accounts, sync dependencies, replace configuration with backups.'
        )
        print(
            'Install local-memory dependencies; validate/reuse speech and embedding models as Senka.'
        )
        print(
            'Missing models are downloaded on apply unless --offline; bundled skill replacements are backed up.'
        )
        print(
            'Link ~/.local/bin/senko; enable/start the bus, Core and desktop client.'
        )

        if args.hybrid:
            print(
                'Enable Qwen on loopback with a private key. New setups default to read-only local tools.'
            )
        elif args.hybrid is False:
            print('Disable Qwen and use API routing.')
        else:
            print(
                'Preserve the installed routing mode. New setups use API routing.'
            )
        if not args.apply:
            print('Preview only. To install, rerun with sudo and --apply.')
            return
        if os.geteuid() != 0:
            raise ValueError('--apply requires sudo')
        if not sys.stdin.isatty():
            raise ValueError(
                'Run --apply in an interactive terminal to enter credentials privately'
            )
        credentials: str = (
            credential_text(
                environment_values(layout.path('/etc/senka/core.env'))
            )
            if args.keep_credentials
            else collect_credentials(layout)
        )
        if args.timezone is not None:
            credentials = credential_text(
                {
                    **parse_environment(credentials),
                    'SENKO_TIMEZONE': args.timezone,
                }
            )
        previous_umask: int = os.umask(0o022)

        try:
            install(
                args.desktop_user,
                credentials,
                layout,
                offline=args.offline,
                hybrid=args.hybrid,
                tools=args.local_tools,
            )
        finally:
            os.umask(previous_umask)
    except (
        OSError,
        KeyError,
        ValueError,
        ET.ParseError,
        subprocess.CalledProcessError,
    ) as error:
        raise SystemExit(f'Installation stopped: {error}') from None


if __name__ == '__main__':
    main()
