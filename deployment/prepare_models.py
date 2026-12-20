# Перед використанням перевіряємо локальні моделі пам’яті й
# розпізнавання мовлення.

"""Provision public model assets as the unprivileged Core account, never during runtime."""

import argparse
import gc
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any


EMBEDDING_REPOSITORY: str = (
    'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
)
EMBEDDING_FILES: list[str] = ['*.json', '*.txt', '*.safetensors']


def json_file(path: Path) -> Any:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f'Missing model asset: {path.name}')
    return json.loads(path.read_text(encoding='utf-8'))


def validate_embedding(path: Path) -> None:
    json_file(path / 'modules.json')
    json_file(path / 'config.json')
    # Справжній автономний завантажувач перевіряє файли токенізатора,
    # модулів і цілісність ваг.
    from sentence_transformers import SentenceTransformer

    model: Any = SentenceTransformer(
        str(path), device='cpu', local_files_only=True, trust_remote_code=False
    )

    try:
        vector: Any = model.encode(
            ['Senko local model readiness'], show_progress_bar=False
        )
        if len(vector) != 1 or len(vector[0]) == 0:
            raise ValueError('Embedding model returned an empty result')
        squared_norm: float = sum(
            float(value) * float(value) for value in vector[0]
        )
        if not math.isfinite(squared_norm) or squared_norm <= 0:
            raise ValueError('Embedding model returned an invalid vector')
    finally:
        del model
        gc.collect()


def prepare_embedding(target: Path, *, offline: bool) -> None:
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        validate_embedding(target)
        print('Existing local embedding model validated; retained unchanged.')
        return
    from huggingface_hub import snapshot_download

    try:
        snapshot: Path = Path(
            snapshot_download(
                repo_id=EMBEDDING_REPOSITORY,
                allow_patterns=EMBEDDING_FILES,
                local_files_only=True,
            )
        )
        validate_embedding(snapshot)
    except Exception:
        if offline:
            raise ValueError(
                'Embedding model is missing/incomplete in the local cache; rerun without --offline or provide SENKO_MEMORY_MODEL'
            ) from None
        snapshot = Path(
            snapshot_download(
                repo_id=EMBEDDING_REPOSITORY,
                allow_patterns=EMBEDDING_FILES,
                force_download=True,
            )
        )
        validate_embedding(snapshot)

    target.parent.mkdir(parents=True, exist_ok=True)
    # Лише після успішної перевірки всього знімка вказуємо його як
    # робочу модель.
    with tempfile.TemporaryDirectory(
        prefix='.senko-model-', dir=target.parent
    ) as temporary:
        staged: Path = Path(temporary) / 'model'
        staged.mkdir()
        patterns: list[str] = list(EMBEDDING_FILES)
        if not any(snapshot.rglob('*.safetensors')):
            # Використовуємо раніше перевірену модель із кешу без
            # повторного завантаження.
            patterns.append('pytorch_model.bin')
        entry: Path

        for entry in snapshot.rglob('*'):
            if entry.is_file() and any(
                entry.match(pattern) for pattern in patterns
            ):
                destination: Path = staged / entry.relative_to(snapshot)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(entry, destination)

        validate_embedding(staged)
        if target.exists() and any(target.iterdir()):
            raise ValueError(
                'Embedding destination changed during preparation; existing data preserved'
            )
        staged.replace(target)

    print('Local CPU embedding model prepared.')


def validate_whisper(path: Path) -> None:
    json_file(path / 'config.json')
    json_file(path / 'tokenizer.json')
    from tokenizers import Tokenizer
    import ctranslate2

    Tokenizer.from_file(str(path / 'tokenizer.json'))
    # Створення моделі на CPU перевіряє двійкові ваги без ініціалізації
    # CUDA.
    model: Any = ctranslate2.models.Whisper(
        str(path),
        device='cpu',
        compute_type='int8',
        inter_threads=1,
        intra_threads=1,
    )
    del model
    gc.collect()


def prepare_whisper(selection: str, *, offline: bool) -> None:
    path: Path = Path(selection)
    if path.is_dir():
        validate_whisper(path)
    else:
        from faster_whisper.utils import available_models, download_model

        if selection not in available_models() and not re.fullmatch(
            r'[A-Za-z0-9._-]+/[A-Za-z0-9._-]+', selection
        ):
            raise ValueError(
                'Whisper selection must be a supported Faster Whisper name or an existing local directory'
            )
        try:
            cached: str = download_model(selection, local_files_only=True)
            validate_whisper(Path(cached))
        except Exception:
            if offline:
                raise ValueError(
                    'Whisper model is missing/incomplete in Senka cache; rerun without --offline or provide SENKO_WHISPER_MODEL'
                ) from None
            cached = download_model(selection, local_files_only=False)

            try:
                validate_whisper(Path(cached))
            except Exception:
                print(
                    'Whisper cache failed CPU validation. Repair/remove that model cache or set SENKO_WHISPER_MODEL to a valid local directory before retrying.'
                )
                raise
    print('Whisper model validated on CPU; no GPU was allocated.')


def main() -> None:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        description=__doc__
    )
    parser.add_argument('--offline', action='store_true')
    args: argparse.Namespace = parser.parse_args()
    if os.geteuid() == 0:
        raise SystemExit(
            'Model preparation must run as the unprivileged Core account, not root'
        )
    os.environ['CUDA_VISIBLE_DEVICES'] = ''
    os.environ['HF_HUB_DISABLE_TELEMETRY'] = '1'

    if args.offline:
        os.environ['HF_HUB_OFFLINE'] = '1'
        os.environ['TRANSFORMERS_OFFLINE'] = '1'
    else:
        # Явно дозволене завантаження з мережі має працювати навіть
        # після запуску з автономного середовища.
        os.environ.pop('HF_HUB_OFFLINE', None)
        # Hugging Face Hub також враховує цей застарілий прапорець
        # автономного режиму.
        os.environ.pop('TRANSFORMERS_OFFLINE', None)
    os.environ['OMP_NUM_THREADS'] = '2'
    stage: str = 'storage'

    try:
        root: Path = Path(
            os.environ.get('SENKO_MEMORY_ROOT', '/home/Senka/memory')
        )
        key: str
        for key, default in (
            ('SENKO_MEMORY_DATABASE', str(root / 'semantic.sqlite3')),
            ('SENKO_SCHEDULER_DB', str(root / 'scheduler.db')),
        ):
            database: Path = Path(os.environ.get(key, default))
            with tempfile.TemporaryFile(dir=database.parent):
                pass

            if database.exists() and (
                not database.is_file()
                or not os.access(database, os.R_OK | os.W_OK)
            ):
                raise PermissionError(
                    'Core cannot access its configured database'
                )

        if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
            raise PermissionError('Core cannot access its memory directory')
        with tempfile.TemporaryFile(dir=root):
            pass

        stage = 'embedding'
        prepare_embedding(
            Path(
                os.environ.get(
                    'SENKO_MEMORY_MODEL', '/home/Senka/models/memory-embedding'
                )
            ),
            offline=args.offline,
        )
        stage = 'Whisper'
        prepare_whisper(
            os.environ.get('SENKO_WHISPER_MODEL', 'large-v3'),
            offline=args.offline,
        )
    except Exception as error:
        mode: str = (
            ' Offline provisioning needs complete cached assets; rerun without --offline to download them.'
            if args.offline
            else ''
        )
        raise SystemExit(
            f'{stage} preparation failed ({type(error).__name__}). Existing models are preserved; check configured paths/cache, permissions and connectivity, then retry.{mode}'
        ) from None


if __name__ == '__main__':
    main()
