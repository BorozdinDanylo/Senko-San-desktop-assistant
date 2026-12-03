"""Install a fresh system instance. Preview by default; --apply changes the host."""

import argparse
import getpass
import grp
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

from deployment.configure_dbus import bus_config


SOURCE: Path = Path(__file__).resolve().parents[1]
TARGET: Path = Path('/opt/senko')
PAYLOAD: tuple[str, ...] = (
    'pyproject.toml', 'uv.lock', 'README.md', 'core', 'client', 'protocol',
    'deployment', 'skills', 'scripts', 'senko_prompt.md', 'system_prompt.md',
)
KEYS: tuple[str, ...] = ('OPENAI_API_KEY', 'SENKO_SAN_API_KEY', 'SENKO_SAN_VOICE_ID')


def run(arguments: list[str], *, env: dict[str, str] | None = None) -> None:
    subprocess.run(arguments, check=True, cwd=TARGET, env=env)


def credential_text(values: dict[str, str]) -> str:
    lines: list[str] = []
    for key in KEYS:
        value: str = values[key]
        if not value.strip() or any(character in value for character in '\n\r\0'):
            raise ValueError(f'{key} must be a nonempty single-line value')
        escaped: str = value.replace('\\', '\\\\').replace('"', '\\"')
        lines.append(f'{key}="{escaped}"\n')
    return ''.join(lines)


def preflight(desktop_user: str) -> None:
    if sys.platform != 'linux' or not Path('/run/systemd/system').is_dir():
        raise ValueError('This installer requires Linux booted with systemd')
    if pwd.getpwnam(desktop_user).pw_uid == 0 or desktop_user in ('Senka', 'senko-bus'):
        raise ValueError('Choose your regular desktop login, distinct from Core')
    for command in ('uv', 'dbus-daemon', 'systemctl', 'systemd-analyze',
                    'useradd', 'usermod', 'groupadd', 'runuser'):
        if shutil.which(command) is None:
            raise ValueError(f'Missing system prerequisite: {command}')
    for path in (TARGET, Path('/etc/senko-bus'), Path('/etc/senka'),
                 Path('/etc/systemd/system/senko-bus.service'),
                 Path('/etc/systemd/system/senka-core.service')):
        if path.exists() or path.is_symlink():
            raise ValueError(f'Existing installation at {path}; automatic migration is not supported. Nothing changed.')
    for name in ('Senka', 'senko-bus'):
        try:
            pwd.getpwnam(name)
        except KeyError:
            continue
        raise ValueError(f'Account {name} already exists; use the manual deployment guide to preserve its data')
    if Path('/home/Senka').exists() or Path('/home/Senka').is_symlink():
        raise ValueError('/home/Senka already exists; use the manual deployment guide to preserve its data')


def install(desktop_user: str, credentials: str) -> None:
    # Do not silently adopt existing installs or modify their memory/credentials.
    preflight(desktop_user)
    TARGET.mkdir(mode=0o755)
    for name in PAYLOAD:
        source: Path = SOURCE / name
        destination: Path = TARGET / name
        if source.is_dir():
            shutil.copytree(source, destination, ignore=shutil.ignore_patterns(
                '__pycache__', '.venv', '*.pyc', '.env',
            ))
        else:
            shutil.copy2(source, destination)

    try:
        grp.getgrnam('senko-ipc')
    except KeyError:
        run(['groupadd', '--system', 'senko-ipc'])
    run(['useradd', '--system', '--user-group', '--create-home', '--home-dir',
         '/home/Senka', '--shell', '/usr/sbin/nologin', 'Senka'])
    run(['useradd', '--system', '--gid', 'senko-ipc', '--home-dir', '/nonexistent',
         '--no-create-home', '--shell', '/usr/sbin/nologin', 'senko-bus'])
    for user in ('Senka', desktop_user):
        run(['usermod', '-aG', 'senko-ipc', user])

    environment: dict[str, str] = {**os.environ, 'UV_PYTHON_INSTALL_DIR': str(TARGET / 'python')}
    run(['uv', 'sync', '--locked', '--all-packages', '--python', '3.14'], env=environment)
    core: pwd.struct_passwd = pwd.getpwnam('Senka')
    ipc_gid: int = grp.getgrnam('senko-ipc').gr_gid
    memory: Path = Path('/home/Senka/memory')
    memory.mkdir(mode=0o700)
    os.chown(memory, core.pw_uid, core.pw_gid)
    Path('/home/Senka/skills').symlink_to(TARGET / 'skills', target_is_directory=True)

    config_dir: Path = Path('/etc/senko-bus')
    config_dir.mkdir(mode=0o750)
    os.chown(config_dir, 0, ipc_gid)
    policy: Path = config_dir / 'bus.conf'
    policy.write_text(bus_config(core.pw_uid, [pwd.getpwnam(desktop_user).pw_uid],
                                 Path('/run/senko/senko.sock')))
    policy.chmod(0o640)
    os.chown(policy, 0, ipc_gid)
    core_env: Path = config_dir / 'core.env'
    core_env.write_text(f'SENKO_DESKTOP_UID={pwd.getpwnam(desktop_user).pw_uid}\n')
    core_env.chmod(0o640)
    os.chown(core_env, 0, core.pw_gid)
    secrets_dir: Path = Path('/etc/senka')
    secrets_dir.mkdir(mode=0o700, exist_ok=True)
    secret: Path = secrets_dir / 'core.env'
    descriptor: int = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write(credentials)

    units: list[str] = ['senko-bus.service', 'senka-core.service']
    for unit in units:
        shutil.copyfile(TARGET / 'deployment' / unit, Path('/etc/systemd/system') / unit)
    run(['systemd-analyze', 'verify', *[f'/etc/systemd/system/{unit}' for unit in units]])
    run(['systemctl', 'daemon-reload'])
    print('Installed. Services have not been started.')
    print('Next: follow /opt/senko/deployment/INSTALL.md, section After installation.')


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--desktop-user', default=os.environ.get('SUDO_USER'))
    parser.add_argument('--apply', action='store_true', help='Install; otherwise only check prerequisites')
    args: argparse.Namespace = parser.parse_args()
    if not args.desktop_user:
        parser.error('Pass --desktop-user YOUR_LOGIN (or run through sudo)')
    try:
        preflight(args.desktop_user)
        print(f'Install {SOURCE} into {TARGET}; Core user Senka; desktop {args.desktop_user}.')
        print('Create accounts, private bus policy, Python environment and two systemd units.')
        if not args.apply:
            print('Preview only. To install, rerun with sudo and --apply.')
            return
        if os.geteuid() != 0:
            raise ValueError('--apply requires sudo')
        if not sys.stdin.isatty():
            raise ValueError('Run --apply in an interactive terminal to enter credentials privately')
        values: dict[str, str] = {key: getpass.getpass(f'{key}: ') for key in KEYS}
        credentials: str = credential_text(values)
        previous_umask: int = os.umask(0o022)
        try:
            install(args.desktop_user, credentials)
        finally:
            os.umask(previous_umask)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f'Installation stopped: {error}') from None


if __name__ == '__main__':
    main()
