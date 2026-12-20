# Перевіряємо операції із записами щоденника харчування.

from contextlib import closing, redirect_stderr
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch

from deployment.prepare_skills import bundled_files
from skills.nutrition.scripts import meals


class NutritionTests(unittest.TestCase):
    def setUp(self) -> None:
        sandbox: TemporaryDirectory[str] = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.store: Path = Path(sandbox.name) / 'diary'
        self.enterContext(patch.object(meals, 'STORE', self.store))
        self.now: datetime = datetime(2026, 1, 2, 12, 30)
        self.meal: str = 'add Рис 200 4 41 2 1'

    def command(self, command: str, days: int = 0) -> dict[str, Any]:
        db: sqlite3.Connection
        with closing(meals.connect()) as db, db:
            return meals.execute(
                db,
                meals.parse(command.split()),
                self.now - timedelta(days=days),
            )

    def test_bundle(self) -> None:
        root: Path = Path(__file__).resolve().parents[1] / 'skills'
        files: list[Path] = bundled_files(root)
        self.assertIn(root / 'nutrition/SKILL.md', files)
        self.assertIn(root / 'nutrition/scripts/meals.py', files)

    def test_persistence_history_and_week_boundary(self) -> None:
        self.command('goal 2200')
        self.command(self.meal, 7)
        self.command(self.meal, 6)
        self.command(self.meal)
        self.command('add Суп 120 6 15 4 2')

        today: dict[str, Any] = self.command('today')
        self.assertEqual(today['goal'], 2200)
        self.assertEqual(
            today['days'],
            [
                dict(
                    day='2026-01-02',
                    meals=2,
                    kcal=320,
                    protein=10,
                    carbs=56,
                    fat=6,
                    fiber=3,
                )
            ],
        )
        week: dict[str, Any] = self.command('week')
        self.assertEqual(week['from'], '2025-12-27')
        self.assertEqual(
            week['days'],
            [
                dict(
                    day='2025-12-27',
                    meals=1,
                    kcal=200,
                    protein=4,
                    carbs=41,
                    fat=2,
                    fiber=1,
                ),
                *today['days'],
            ],
        )
        self.assertNotIn('entries', week)
        self.assertEqual(
            self.command('history РИС'),
            dict(meals=3, mean_kcal=200, last_day='2026-01-02'),
        )
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual(
            (self.store / 'meals.sqlite3').stat().st_mode & 0o777, 0o600
        )

    def test_undo_only_latest_today_and_never_reuse_id(self) -> None:
        self.command(self.meal, 1)
        with self.assertRaises(ValueError):
            self.command('undo 1')

        self.command(self.meal)
        self.command(self.meal)
        with self.assertRaises(ValueError):
            self.command('undo 2')

        self.assertEqual(self.command('undo 3'), {'removed': 3})
        self.assertEqual(self.command(self.meal)['id'], 4)
        self.assertEqual(self.command('history рис')['meals'], 3)

    def test_invalid_inputs(self) -> None:
        name: str
        for name in (
            '../memory',
            'a\nb',
            '$(id)',
            'rice;ls',
            'a\u202eb',
            'x' * 81,
            "a'b",
        ):
            with self.assertRaises(ValueError):
                meals.label(name)

        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            meals.parse('add Rice -1 0 0 0 0'.split())
        with self.assertRaises(ValueError):
            self.command('goal 0')

        with self.assertRaises(ValueError):
            self.command('add Rice 3 9999 0 0 0')
        self.assertEqual(self.command('today')['entries'], [])

    def test_refuse_redirected_or_shared_storage(self) -> None:
        other: Path = self.store.parent / 'other'
        other.mkdir(mode=0o700)
        self.store.symlink_to(other)

        with self.assertRaises(PermissionError):
            meals.connect()
        self.assertEqual(list(other.iterdir()), [])
        self.store.unlink()
        self.store.mkdir(mode=0o700)
        database: Path = self.store / 'meals.sqlite3'
        database.symlink_to(other / 'private')

        with self.assertRaises(PermissionError):
            meals.connect()
        database.unlink()
        database.touch()
        database.chmod(0o644)

        with self.assertRaises(PermissionError):
            meals.connect()
