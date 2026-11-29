import sqlite3
import uuid
from pathlib import Path

import pytest

from formats.operations import backup, backup_path, inspect, restore, verify_restore
from formats.store import Store


def database(tmp_path):
    store = Store(tmp_path / 'formats.sqlite3')
    store.initialize()
    store.create_job(str(uuid.uuid4()), 'Закрытая исходная новость')
    return store


def test_backup_captures_wal_and_restores_every_table_offline(tmp_path):
    store = database(tmp_path)
    before = inspect(store.path)
    result = backup(store, 'first.sqlite3')
    assert inspect(Path(result['path'])) == before
    verified = verify_restore(store, 'first.sqlite3')
    assert verified['all_tables_equal'] and verified['network_calls'] == 0
    assert inspect(Path(verified['restored_copy'])) == before
    with pytest.raises(FileExistsError):
        backup(store, 'first.sqlite3')
    assert inspect(store.path) == before


def test_restore_never_rolls_back_new_ai_or_google_state(tmp_path):
    store = database(tmp_path)
    backup(store, 'first.sqlite3')
    with store.connection(True) as db:
        db.execute("INSERT INTO google_files VALUES ('job:pending','pending-tag',NULL,0)")
    current = inspect(store.path)
    with pytest.raises(ValueError, match='Автоматический откат базы запрещён'):
        restore(store, 'first.sqlite3')
    assert inspect(store.path) == current


def test_same_work_restore_keeps_provider_markers_and_starts_no_services(tmp_path):
    store = database(tmp_path)
    backup(store, 'first.sqlite3')
    before = inspect(store.path)
    store.new_session('owner', 600)
    result = restore(store, 'first.sqlite3')
    assert result['restored'] and not result['services_started'] and result['network_calls'] == 0
    assert inspect(store.path) == before


def test_restore_to_new_isolated_database_requires_explicit_flag(tmp_path):
    store = database(tmp_path)
    backup(store, 'first.sqlite3')
    isolated = Store(tmp_path / 'restored.sqlite3')
    with pytest.raises(ValueError, match='--new-database'):
        restore(isolated, 'first.sqlite3')
    result = restore(isolated, 'first.sqlite3', new_database=True)
    assert result['restored'] and inspect(isolated.path) == inspect(store.path)


@pytest.mark.parametrize('name', ['../secret.sqlite3', '/tmp/base.sqlite3', 'name.txt', '..\\base.sqlite3'])
def test_backup_rejects_paths_outside_private_backup_folder(tmp_path, name):
    store = database(tmp_path)
    with pytest.raises(ValueError):
        backup_path(store, name)


def test_corrupt_backup_never_changes_current_database(tmp_path):
    store = database(tmp_path)
    before = inspect(store.path)
    backup_path(store, 'broken.sqlite3').write_bytes(b'not a SQLite database')
    with pytest.raises(sqlite3.DatabaseError):
        restore(store, 'broken.sqlite3')
    assert inspect(store.path) == before


def test_restore_refuses_running_worker(tmp_path):
    store = database(tmp_path)
    backup(store, 'first.sqlite3')
    store.heartbeat()
    before = inspect(store.path)
    with pytest.raises(ValueError, match='остановите web, worker и delivery'):
        restore(store, 'first.sqlite3')
    assert inspect(store.path) == before
