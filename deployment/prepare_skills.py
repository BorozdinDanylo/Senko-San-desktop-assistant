# Оновлюємо файли навичок за переліком поточного випуску.

"""Update bundled skill files as Senka, retaining custom additions and backups."""

import argparse
import json
import os
from pathlib import Path
import stat
import tempfile

from deployment.install import safe_directory


def bundled_files(source: Path) -> list[Path]:
    manifest: object = json.loads(
        (source / 'bundled.json').read_text(encoding='utf-8')
    )
    if (
        not isinstance(manifest, list)
        or not manifest
        or any(not isinstance(item, str) for item in manifest)
    ):
        raise ValueError('Invalid bundled skill manifest')
    files: list[Path] = []
    entry: str

    for entry in manifest:
        relative: Path = Path(entry)
        if (
            relative.is_absolute()
            or '..' in relative.parts
            or relative.as_posix() != entry
            or entry in {'.', 'bundled.json'}
        ):
            raise ValueError('Invalid bundled skill manifest path')
        path: Path = source / relative
        safe_directory(path.parent)
        if path.is_symlink() or not path.is_file() or path in files:
            raise ValueError(
                'Missing, duplicate or redirected bundled skill file'
            )
        files.append(path)

    return files


def update_skills(source: Path, target: Path, backup: Path) -> None:
    safe_directory(source)
    safe_directory(target)
    safe_directory(backup)
    files: list[Path] = bundled_files(source)
    path: Path

    for path in files:
        destination: Path = target / path.relative_to(source)
        if path.is_symlink() or destination.is_symlink():
            raise ValueError('Refusing redirected bundled skill path')
        safe_directory(destination.parent)
        if destination.exists() and not destination.is_file():
            raise ValueError('Conflicting bundled skill path')

    backup.mkdir(parents=True, exist_ok=True, mode=0o700)
    for path in files:
        destination = target / path.relative_to(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if destination.read_bytes() == path.read_bytes():
                continue
            archived: Path = backup / path.relative_to(source)
            archived.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            safe_directory(archived.parent)

            with archived.open('xb') as output:
                output.write(destination.read_bytes())
            archived.chmod(0o600)
        descriptor: int
        temporary_name: str
        descriptor, temporary_name = tempfile.mkstemp(
            prefix='.senko-skill-', dir=destination.parent
        )
        temporary: Path = Path(temporary_name)

        try:
            with os.fdopen(descriptor, 'wb') as output:
                output.write(path.read_bytes())
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(
                    output.fileno(), stat.S_IMODE(path.stat().st_mode) & 0o777
                )

            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--target', type=Path, required=True)
    parser.add_argument('--backup', type=Path, required=True)
    args: argparse.Namespace = parser.parse_args()
    if os.geteuid() == 0:
        raise SystemExit(
            'Skill updates must run as the unprivileged Core account, not root'
        )
    update_skills(args.source, args.target, args.backup)


if __name__ == '__main__':
    main()
