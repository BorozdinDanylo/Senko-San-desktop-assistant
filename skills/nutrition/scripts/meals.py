# Команди щоденника харчування перевіряють введені значення й працюють
# із локальною базою.

"""Private, single-owner food diary. All command arguments are data."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import stat

STORE: Path = Path('/home/Senka/.nutrition')
FIELDS: tuple[str, ...] = ('kcal', 'protein', 'carbs', 'fat', 'fiber')


def label(value: str) -> str:
    if (
        not 1 <= len(value) <= 80
        or not value[0].isalnum()
        or not all(char.isalnum() or char in ' -’' for char in value)
    ):
        raise ValueError('Invalid food name')
    return ' '.join(value.split())


def number(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 5:
        raise ValueError('Invalid number')
    return int(value)


def parse(args: list[str] | None) -> argparse.Namespace:
    parser: argparse.ArgumentParser = argparse.ArgumentParser()
    commands: argparse._SubParsersAction = parser.add_subparsers(
        dest='operation', required=True
    )
    meal: argparse.ArgumentParser = commands.add_parser('add')
    meal.add_argument('name', type=label)
    field: str

    for field in FIELDS:
        meal.add_argument(field, type=number)
    commands.add_parser('today')
    commands.add_parser('week')
    commands.add_parser('history').add_argument('name', type=label)
    commands.add_parser('goal').add_argument('kcal', type=number)
    commands.add_parser('undo').add_argument('id', type=int)
    return parser.parse_args(args)


def check_private(path: Path, directory: bool = False) -> None:
    info: os.stat_result = path.lstat()
    valid: bool = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    if not valid or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError('Unsafe diary path')


def connect() -> sqlite3.Connection:
    STORE.mkdir(mode=0o700, exist_ok=True)
    check_private(STORE, directory=True)
    path: Path = STORE / 'meals.sqlite3'

    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass

    check_private(path)
    suffix: str
    for suffix in ('-journal', '-wal', '-shm'):
        try:
            check_private(Path(str(path) + suffix))
        except FileNotFoundError:
            pass

    return sqlite3.connect(path)


def execute(
    db: sqlite3.Connection, args: argparse.Namespace, now: datetime
) -> dict[str, object]:
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA trusted_schema = OFF')
    db.execute('BEGIN IMMEDIATE')
    db.execute('''CREATE TABLE IF NOT EXISTS meals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, time TEXT, name TEXT,
        kcal INTEGER, protein INTEGER, carbs INTEGER, fat INTEGER, fiber INTEGER)''')
    db.execute(
        'CREATE TABLE IF NOT EXISTS goal (id INTEGER PRIMARY KEY CHECK(id=1), kcal INTEGER)'
    )
    day: str = now.date().isoformat()
    operation: str = args.operation

    if operation == 'add':
        macros: list[int] = [args.protein, args.carbs, args.fat, args.fiber]
        if args.kcal > 20000 or max(macros) > 3000:
            raise ValueError('Meal outside supported range')
        entry: sqlite3.Cursor = db.execute(
            'INSERT INTO meals(day,time,name,kcal,protein,carbs,fat,fiber) VALUES (?,?,?,?,?,?,?,?)',
            (day, now.strftime('%H:%M'), args.name, args.kcal, *macros),
        )
        return {'id': entry.lastrowid, 'day': day}

    if operation == 'undo':
        removed: sqlite3.Cursor = db.execute(
            'DELETE FROM meals WHERE id=? AND id=(SELECT MAX(id) FROM meals WHERE day=?)',
            (args.id, day),
        )
        if removed.rowcount != 1:
            raise ValueError('Latest meal changed or missing')
        return {'removed': args.id}

    if operation == 'goal':
        if not 1 <= args.kcal <= 20000:
            raise ValueError('Goal outside supported range')
        db.execute('INSERT OR REPLACE INTO goal VALUES (1, ?)', (args.kcal,))
        return {'goal': args.kcal}

    if operation == 'history':
        db.create_function('fold', 1, str.casefold)
        return dict(
            db.execute(
                '''SELECT count(*) AS meals, round(avg(kcal),1) AS mean_kcal,
            max(day) AS last_day FROM meals WHERE instr(fold(name), ?) > 0''',
                (args.name.casefold(),),
            ).fetchone()
        )

    start: str = (
        (now.date() - timedelta(days=6)).isoformat()
        if operation == 'week'
        else day
    )
    totals: sqlite3.Cursor = db.execute(
        '''SELECT day, count(*) AS meals, sum(kcal) AS kcal,
        sum(protein) AS protein, sum(carbs) AS carbs, sum(fat) AS fat, sum(fiber) AS fiber
        FROM meals WHERE day BETWEEN ? AND ? GROUP BY day ORDER BY day''',
        (start, day),
    )
    result: dict[str, object] = {
        'from': start,
        'to': day,
        'days': [dict(row) for row in totals],
    }

    if operation == 'today':
        result['goal'] = db.execute(
            'SELECT (SELECT kcal FROM goal WHERE id=1)'
        ).fetchone()[0]
        result['entries'] = [
            dict(row)
            for row in db.execute(
                'SELECT * FROM meals WHERE day=? ORDER BY id', (day,)
            )
        ]
    return result


def main() -> int:
    args: argparse.Namespace = parse(None)
    try:
        db: sqlite3.Connection
        with closing(connect()) as db, db:
            result: dict[str, object] = execute(db, args, datetime.now())
    except OSError, sqlite3.Error, ValueError, OverflowError:
        print(
            json.dumps(
                {
                    'ok': False,
                    'error': 'Check input, diary permissions and latest meal',
                }
            )
        )
        return 1

    print(json.dumps({'ok': True, **result}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
