"""Private SQLite backups and offline restore verification. Never calls providers."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from formats.store import Store

CRITICAL = ('jobs', 'editorial_briefs', 'accepted_texts', 'openai_attempts',
            'gemini_attempts', 'google_files', 'deliveries', 'news_exports')


class OperationError(ValueError):
    """Only application-authored messages are safe to show to the operator."""


def backup_path(store, name):
    if Path(name).name != name or not name.endswith('.sqlite3') or not all(c.isalnum() or c in '._-' for c in name):
        raise OperationError('Нужно имя файла .sqlite3 без пути')
    root = store.path.parent.resolve()
    folder = root / 'backups'
    if folder.is_symlink():
        raise OperationError('Ссылка вместо папки копий')
    folder.mkdir(mode=0o700, exist_ok=True)
    assert folder.resolve() == folder and folder.parent == root
    path = folder / name
    if path.is_symlink():
        raise OperationError('Ссылка вместо файла копии')
    return path


def inspect(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise OperationError('Нет обычного файла базы')
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        rows = {name: sorted(db.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall(), key=repr) for name in names}
        digests = {name: hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest() for name, value in rows.items()}
        return {'schema': db.execute('PRAGMA user_version').fetchone()[0],
                'integrity': 'ok', 'foreign_key_errors': 0,
                'counts': {name: len(value) for name, value in rows.items()}, 'digests': digests}


def backup(store, name=None):
    assert store.path.is_file() and not store.path.is_symlink()
    name = name or ('formats-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.sqlite3')
    path = backup_path(store, name)
    # Exclusive reservation prevents overwriting a previous backup.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    with store.connection() as source, sqlite3.connect(path) as target:
        source.backup(target)
    result = inspect(path)
    return {'path': str(path), 'schema': result['schema'], 'counts': result['counts'], 'integrity': 'ok'}


def verify_restore(store, name):
    source = backup_path(store, name)
    before = inspect(source)
    # The restored file remains private and is never opened by a worker.
    fd, temporary = tempfile.mkstemp(prefix='verified-', suffix='.sqlite3', dir=source.parent)
    os.close(fd)
    restored = Path(temporary)
    assert restored.resolve().parent == source.parent.resolve()
    os.chmod(restored, 0o600)
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original, sqlite3.connect(restored) as target:
        original.backup(target)
    assert inspect(restored) == before
    return {'backup': str(source), 'restored_copy': str(restored), 'schema': before['schema'],
            'all_tables_equal': True, 'counts': before['counts'], 'network_calls': 0}


def restore(store, name, *, new_database=False):
    """Run with all Formats services stopped; never rolls back provider markers."""
    source = backup_path(store, name)
    old = inspect(source)
    assert old['schema'] in (6, 7, 8, 9)
    assert not store.path.is_symlink()
    if store.path.exists():
        current = inspect(store.path.resolve())
        if store.worker_alive() or store.service_alive('delivery'):
            raise OperationError('Сначала остановите web, worker и delivery Formats; дождитесь истечения отметки здоровья (15 секунд).')
        def changed(table):
            # A pre-bridge backup has no metadata table. Restoring it is safe
            # only while no bridge exports have appeared in the current DB.
            if table == 'news_exports' and table not in old['digests'] and not current['counts'].get(table):
                return False
            return old['digests'].get(table) != current['digests'].get(table)
        if any(changed(t) for t in CRITICAL):
            raise OperationError('После копии изменились задания, попытки или Google-маркеры. Автоматический откат базы запрещён; рабочая база сохранена.')
        backup(store)
    elif not new_database:
        raise OperationError('Для отдельного восстановления на пустом сервере нужен --new-database')
    if not store.path.exists():
        fd = os.open(store.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as original, sqlite3.connect(store.path) as target:
        original.backup(target)
    assert inspect(store.path.resolve()) == old
    return {'restored': True, 'database': str(store.path), 'schema': old['schema'],
            'counts': old['counts'], 'services_started': False, 'network_calls': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('backup', 'verify', 'restore'))
    parser.add_argument('name', nargs='?')
    parser.add_argument('--new-database', action='store_true')
    args = parser.parse_args()
    store = Store(Path(os.getenv('FORMATS_DATABASE', '/data/formats.sqlite3')).resolve())
    if args.action == 'backup':
        result = backup(store, args.name)
    elif args.action == 'verify':
        result = verify_restore(store, args.name)
    else:
        result = restore(store, args.name, new_database=args.new_database)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except OperationError as error:
        print(str(error))
        raise SystemExit(1)
    except Exception:
        print('Операция не завершена. Рабочие обработчики автоматически не запускаются; проверьте имя копии и сохранность попыток/Google-маркеров.')
        raise SystemExit(1)
