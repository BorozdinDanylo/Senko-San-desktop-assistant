# Перевіряємо підготовку моделей і файлів навичок під час встановлення.

"""Model/skill provisioning uses synthetic assets; no downloads or native inference."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
from typing import Any
import unittest
from unittest.mock import Mock, patch

from deployment import prepare_models as models
from deployment.prepare_skills import update_skills


class ModelPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary: tempfile.TemporaryDirectory[str] = (
            tempfile.TemporaryDirectory()
        )
        self.addCleanup(self.temporary.cleanup)
        self.root: Path = Path(self.temporary.name)
        self.cached: Path = self.root / 'cached'
        self.cached.mkdir()

        for name in ('config.json', 'modules.json', 'tokenizer.json'):
            (self.cached / name).write_text('{}')
        (self.cached / 'model.safetensors').write_bytes(b'synthetic weights')
        self.target: Path = self.root / 'models/embedding'
        self.hub: ModuleType = ModuleType('huggingface_hub')
        self.download: Mock = Mock(return_value=str(self.cached))
        self.hub.snapshot_download = self.download
        self.enterContext(
            patch.dict('sys.modules', {'huggingface_hub': self.hub})
        )
        self.output: io.StringIO = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))

    def test_existing_custom_embedding_is_reused_without_network_or_replacement(
        self,
    ) -> None:
        self.target.mkdir(parents=True)
        (self.target / 'custom').write_text('keep')
        with patch.object(models, 'validate_embedding') as validate:
            models.prepare_embedding(self.target, offline=False)

        validate.assert_called_once_with(self.target)
        self.download.assert_not_called()
        self.assertEqual((self.target / 'custom').read_text(), 'keep')

    def test_cached_snapshot_symlinks_publish_complete_copy_without_duplicate_weights(
        self,
    ) -> None:
        blob: Path = self.root / 'blob'
        blob.write_bytes(b'cached weights')
        (self.cached / 'model.safetensors').unlink()
        (self.cached / 'model.safetensors').symlink_to(blob)
        (self.cached / 'pytorch_model.bin').write_bytes(
            b'unneeded second format'
        )
        (self.cached / 'onnx').mkdir()
        (self.cached / 'onnx/model.onnx').write_bytes(b'not used')

        with patch.object(models, 'validate_embedding'):
            models.prepare_embedding(self.target, offline=True)
        self.download.assert_called_once()
        self.assertTrue(self.download.call_args.kwargs['local_files_only'])
        self.assertEqual(
            (self.target / 'model.safetensors').read_bytes(), b'cached weights'
        )
        self.assertFalse((self.target / 'model.safetensors').is_symlink())
        self.assertFalse((self.target / 'pytorch_model.bin').exists())
        self.assertFalse((self.target / 'onnx/model.onnx').exists())
        self.assertEqual(list(self.target.parent.glob('.senko-model-*')), [])

    def test_corrupt_embedding_cache_is_repaired_online_before_publishing(
        self,
    ) -> None:
        with patch.object(
            models,
            'validate_embedding',
            side_effect=[ValueError('bad cache'), None, None],
        ):
            models.prepare_embedding(self.target, offline=False)
        self.assertEqual(self.download.call_count, 2)
        self.assertTrue(self.download.call_args.kwargs['force_download'])
        self.assertTrue((self.target / 'model.safetensors').is_file())

    def test_offline_missing_model_never_downloads_or_publishes(self) -> None:
        self.download.side_effect = FileNotFoundError('missing')
        with self.assertRaisesRegex(ValueError, 'without --offline'):
            models.prepare_embedding(self.target, offline=True)

        self.assertEqual(self.download.call_count, 1)
        self.assertTrue(self.download.call_args.kwargs['local_files_only'])
        self.assertFalse(self.target.exists())

    def test_failed_download_and_failed_staging_validation_preserve_existing_data(
        self,
    ) -> None:
        self.download.side_effect = [
            FileNotFoundError(),
            OSError('download interrupted'),
        ]
        with self.assertRaises(OSError):
            models.prepare_embedding(self.target, offline=False)

        self.assertFalse(self.target.exists())
        self.download.side_effect = None
        with (
            patch.object(
                models,
                'validate_embedding',
                side_effect=[None, ValueError('copy incomplete')],
            ),
            self.assertRaises(ValueError),
        ):
            models.prepare_embedding(self.target, offline=True)

        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.glob('.senko-model-*')), [])
        self.target.mkdir()
        marker: Path = self.target / 'private-model'
        marker.write_text('keep')
        self.download.reset_mock()

        with (
            patch.object(
                models,
                'validate_embedding',
                side_effect=ValueError('invalid custom'),
            ),
            self.assertRaises(ValueError),
        ):
            models.prepare_embedding(self.target, offline=False)
        self.download.assert_not_called()
        self.assertEqual(marker.read_text(), 'keep')

    def test_embedding_actual_loader_is_cpu_offline_and_rejects_nonfinite_vectors(
        self,
    ) -> None:
        module: ModuleType = ModuleType('sentence_transformers')
        constructor: Mock = Mock(
            return_value=SimpleNamespace(
                encode=Mock(return_value=[[1.0, 0.0]])
            )
        )
        module.SentenceTransformer = constructor

        with patch.dict('sys.modules', {'sentence_transformers': module}):
            models.validate_embedding(self.cached)
            self.assertEqual(
                constructor.call_args.kwargs,
                {
                    'device': 'cpu',
                    'local_files_only': True,
                    'trust_remote_code': False,
                },
            )
            constructor.return_value.encode.return_value = [[float('nan')]]

            with self.assertRaises(ValueError):
                models.validate_embedding(self.cached)
            constructor.return_value.encode.return_value = [[0.0, 0.0]]

            with self.assertRaises(ValueError):
                models.validate_embedding(self.cached)

    def whisper_modules(self, callback: Any) -> Any:
        package: ModuleType = ModuleType('faster_whisper')
        utilities: ModuleType = ModuleType('faster_whisper.utils')
        utilities.available_models = lambda: ['tiny', 'large-v3']
        utilities.download_model = callback
        return patch.dict(
            'sys.modules',
            {'faster_whisper': package, 'faster_whisper.utils': utilities},
        )

    def test_whisper_missing_cache_uses_supported_download_signature_and_cpu_validation(
        self,
    ) -> None:
        calls: list[tuple[str, bool]] = []

        # Свідомо пропускаємо **kwargs, щоб тест виявив непідтримуваний
        # аргумент force_download.
        def download_model(
            size_or_id: str,
            output_dir: str | None = None,
            local_files_only: bool = False,
            cache_dir: str | None = None,
            revision: str | None = None,
            use_auth_token: str | bool | None = None,
        ) -> str:
            calls.append((size_or_id, local_files_only))
            if local_files_only:
                raise FileNotFoundError('missing')
            return str(self.cached)

        with (
            self.whisper_modules(download_model),
            patch.object(models, 'validate_whisper') as validate,
        ):
            models.prepare_whisper('tiny', offline=False)
        self.assertEqual(calls, [('tiny', True), ('tiny', False)])
        validate.assert_called_once_with(self.cached)

    def test_whisper_offline_and_invalid_custom_paths_never_download(
        self,
    ) -> None:
        downloader: Mock = Mock(side_effect=FileNotFoundError('missing'))
        with (
            self.whisper_modules(downloader),
            self.assertRaisesRegex(ValueError, 'without --offline'),
        ):
            models.prepare_whisper('tiny', offline=True)

        self.assertEqual(downloader.call_count, 1)
        with (
            self.whisper_modules(downloader),
            patch.object(
                models,
                'validate_whisper',
                side_effect=ValueError('bad custom'),
            ),
            self.assertRaises(ValueError),
        ):
            models.prepare_whisper(str(self.cached), offline=False)

        self.assertEqual(downloader.call_count, 1)

    def test_whisper_corrupt_cache_fails_readiness_without_silent_success(
        self,
    ) -> None:
        downloader: Mock = Mock(return_value=str(self.cached))
        with (
            self.whisper_modules(downloader),
            patch.object(
                models,
                'validate_whisper',
                side_effect=ValueError('bad weights'),
            ),
            self.assertRaises(ValueError),
        ):
            models.prepare_whisper('tiny', offline=False)

        self.assertIn('Repair/remove', self.output.getvalue())

    def test_whisper_actual_loader_never_initializes_cuda(self) -> None:
        tokenizer: ModuleType = ModuleType('tokenizers')
        tokenizer.Tokenizer = SimpleNamespace(from_file=Mock())
        translator: ModuleType = ModuleType('ctranslate2')
        constructor: Mock = Mock()
        translator.models = SimpleNamespace(Whisper=constructor)

        with patch.dict(
            'sys.modules', {'tokenizers': tokenizer, 'ctranslate2': translator}
        ):
            models.validate_whisper(self.cached)
        self.assertEqual(
            constructor.call_args.kwargs,
            {
                'device': 'cpu',
                'compute_type': 'int8',
                'inter_threads': 1,
                'intra_threads': 1,
            },
        )

    def test_model_main_sets_both_hub_switches_before_model_imports(
        self,
    ) -> None:
        flags: tuple[str, str] = ('HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE')
        offline: bool
        for offline in (False, True):
            environment: dict[str, str] = {'SENKO_MEMORY_ROOT': str(self.root)}
            if not offline:
                environment.update(dict.fromkeys(flags, '1'))

            def check_mode(*args: object, **kwargs: object) -> None:
                for flag in flags:
                    self.assertEqual(
                        os.environ.get(flag), '1' if offline else None
                    )

            with (
                self.subTest(offline=offline),
                patch.dict(os.environ, environment, clear=True),
                patch(
                    'sys.argv',
                    ['models', '--offline'] if offline else ['models'],
                ),
                patch.object(models.os, 'geteuid', return_value=1000),
                patch.object(
                    models, 'prepare_embedding', side_effect=check_mode
                ) as embedding,
                patch.object(
                    models, 'prepare_whisper', side_effect=check_mode
                ) as whisper,
            ):
                models.main()
                embedding.assert_called_once()
                whisper.assert_called_once()

    def test_model_main_rejects_root_and_storage_permission_failure_before_download(
        self,
    ) -> None:
        with (
            patch('sys.argv', ['models']),
            patch.object(models.os, 'geteuid', return_value=0),
            self.assertRaisesRegex(SystemExit, 'not root'),
        ):
            models.main()
        storage: Path = self.root / 'memory'
        storage.mkdir()
        environment: dict[str, str] = {'SENKO_MEMORY_ROOT': str(storage)}

        with (
            patch('sys.argv', ['models', '--offline']),
            patch.dict(os.environ, environment),
            patch.object(models.os, 'geteuid', return_value=1000),
            patch.object(models.os, 'access', return_value=False),
            patch.object(models, 'prepare_embedding') as embedding,
        ):
            with self.assertRaisesRegex(
                SystemExit, 'storage preparation failed'
            ):
                models.main()
            embedding.assert_not_called()


class SkillPreparationTests(unittest.TestCase):
    def test_update_backs_up_replacements_and_preserves_custom_additions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            source: Path = root / 'source'
            target: Path = root / 'target'
            backup: Path = root / 'backup'

            for name in ('memory', 'communication', 'scheduling', 'todo'):
                (source / name).mkdir(parents=True)
                (source / name / 'SKILL.md').write_text('new ' + name)

            (source / 'bundled.json').write_text(
                json.dumps(
                    [
                        name + '/SKILL.md'
                        for name in (
                            'memory',
                            'communication',
                            'scheduling',
                            'todo',
                        )
                    ]
                )
            )
            (target / 'memory').mkdir(parents=True)
            (target / 'memory/SKILL.md').write_text(
                'my edited old memory skill'
            )
            (target / 'memory/notes.md').write_text('custom notes')
            (target / 'my-custom').mkdir()
            (target / 'my-custom/SKILL.md').write_text('custom')
            # Застарілі файли з /opt/senko/skills не входять до переліку
            # файлів цього випуску.
            (source / 'memory/notes.md').write_text(
                'stale installed copy, must not overwrite private notes'
            )
            update_skills(source, target, backup)
            self.assertEqual(
                (target / 'memory/SKILL.md').read_text(), 'new memory'
            )
            self.assertEqual(
                (backup / 'memory/SKILL.md').read_text(),
                'my edited old memory skill',
            )
            self.assertEqual(
                (target / 'memory/notes.md').read_text(), 'custom notes'
            )
            self.assertEqual(
                (target / 'my-custom/SKILL.md').read_text(), 'custom'
            )
            self.assertEqual(
                (target / 'communication/SKILL.md').read_text(),
                'new communication',
            )
            update_skills(source, target, root / 'second-backup')
            self.assertEqual(
                list((root / 'second-backup').rglob('SKILL.md')), []
            )

    def test_redirected_skill_is_rejected_before_any_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory)
            source: Path = root / 'source'
            target: Path = root / 'target'
            source.mkdir()
            target.mkdir()
            (source / 'SKILL.md').write_text('new')
            (source / 'bundled.json').write_text('["SKILL.md"]')
            victim: Path = root / 'victim'
            victim.write_text('keep')
            (target / 'SKILL.md').symlink_to(victim)

            with self.assertRaises(ValueError):
                update_skills(source, target, root / 'backup')
            self.assertEqual(victim.read_text(), 'keep')
            self.assertFalse((root / 'backup').exists())
