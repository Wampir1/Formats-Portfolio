from dataclasses import asdict, replace
import json
import time
import uuid

import pytest

from formats.store import Store
from formats.text_requirements import LEGACY_LANGUAGES as LANGUAGES
from formats.text_validation import InvalidTexts
from text_samples import sample_texts, sized_text


def claimed_store(tmp_path):
    store = Store(tmp_path / "texts.sqlite3")
    store.initialize()
    store.create_job(str(uuid.uuid4()), "Фиксированная тестовая новость", content_version=1)
    return store, store.claim()


def test_accepted_texts_survive_reopen_in_language_order(tmp_path):
    store, job = claimed_store(tmp_path)
    expected = {language: sample_texts(language, legacy=True) for language in LANGUAGES}
    # Переводы могут сохраняться не в порядке вкладок будущего документа.
    for language in ("DE", "RU", "EN"):
        assert store.save_accepted_texts(job["id"], job["claim_token"], language, expected[language])
        assert store.save_accepted_texts(job["id"], job["claim_token"], language, expected[language])
    assert store.finish(job["id"], job["claim_token"], {"demo": True})
    reopened = Store(store.path)
    reopened.initialize()
    saved = reopened.accepted_texts(job["id"])
    assert tuple(saved) == ("RU", "EN", "DE") and saved == expected
    for language in LANGUAGES:
        # Будущий экспорт берёт эти строки напрямую, без strip/normalize/replace.
        assert asdict(saved[language]) == asdict(expected[language])
        for field, value in asdict(saved[language]).items():
            if isinstance(value, str):
                assert value.encode("utf-8") == getattr(expected[language], field).encode("utf-8")
            else:
                assert value == getattr(expected[language], field)
    with reopened.connection() as db:
        assert db.execute("SELECT count(*) FROM accepted_texts").fetchone()[0] == 3
        for row in db.execute("SELECT language,payload FROM accepted_texts"):
            assert json.loads(row["payload"]) == asdict(expected[row["language"]])
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.parametrize("language", LANGUAGES)
def test_invalid_texts_never_enter_storage(tmp_path, language):
    store, job = claimed_store(tmp_path)
    with pytest.raises(InvalidTexts):
        store.save_accepted_texts(job["id"], job["claim_token"], language,
                                  replace(sample_texts(language, legacy=True), telegram=sized_text(901)))
    assert store.accepted_texts(job["id"]) == {}
    assert store.save_accepted_texts(job["id"], job["claim_token"], language, sample_texts(language, legacy=True))
    with pytest.raises(InvalidTexts):
        store.save_accepted_texts(job["id"], job["claim_token"], language,
                                  replace(sample_texts(language, legacy=True), email_body="wrong"))
    assert store.accepted_texts(job["id"])[language] == sample_texts(language, legacy=True)


def test_stale_worker_cannot_write_or_replace_accepted_texts(tmp_path):
    store, first = claimed_store(tmp_path)
    with store.connection(True) as db:
        db.execute("UPDATE jobs SET lease_until=?", (time.time() - 1,))
    second = store.claim()
    texts = sample_texts("RU", legacy=True)
    assert not store.save_accepted_texts(first["id"], first["claim_token"], "RU", texts)
    assert store.save_accepted_texts(second["id"], second["claim_token"], "RU", texts)
    with pytest.raises(ValueError, match="уже сохранены"):
        store.save_accepted_texts(second["id"], second["claim_token"], "RU", replace(texts, banner="other"))
    assert store.finish(second["id"], second["claim_token"], {"demo": True})
    assert not store.save_accepted_texts(second["id"], second["claim_token"], "EN", sample_texts("EN", legacy=True))
    assert store.accepted_texts(first["id"]) == {"RU": texts}


def test_stage03_database_upgrade_preserves_jobs_and_history(tmp_path):
    store, job = claimed_store(tmp_path)
    # Воссоздаём схему версии 1 с существующей историей этапа 3.
    with store.connection() as db:
        db.execute("DROP TABLE accepted_texts")
        db.execute("PRAGMA user_version=1")
    before = store.job(job["id"])
    reopened = Store(store.path)
    reopened.initialize()
    assert reopened.job(job["id"]) == before
    assert reopened.history() == store.history()
    assert reopened.save_accepted_texts(job["id"], job["claim_token"], "RU", sample_texts("RU", legacy=True))
    with reopened.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 9


def test_accepted_texts_are_scoped_to_the_job(tmp_path):
    store, first = claimed_store(tmp_path)
    other, _ = store.create_job(str(uuid.uuid4()), "Другая тестовая новость")
    second = store.claim()
    assert second["id"] == other["id"]
    assert store.save_accepted_texts(first["id"], first["claim_token"], "RU", sample_texts("RU", legacy=True))
    assert store.accepted_texts(second["id"]) == {}
    assert not store.save_accepted_texts(second["id"], first["claim_token"], "EN", sample_texts("EN", legacy=True))
    assert store.accepted_texts(second["id"]) == {}
