import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from formats.delivery import DELIVERY_FAILURE, process_delivery
from formats.editorial import Brief
from formats.google_oauth import GoogleError
from formats.main import create_app
from formats.store import Store
from formats.worker import process_editorial
from test_app import settings, sign_in
from test_editorial_formatting import EditorialFakeAPI as FakeAPI
from test_writer import claimed, response, writer_with
from text_samples import sample_texts


def google_ids(store):
    with store.connection(True) as db:
        for key, file_id in (('folder:v1', 'folder'), ('template:ru-editorial:v1', 'template')):
            db.execute('INSERT INTO google_files VALUES (?,?,?,1)', (key, key, file_id))


def ready(store, job):
    for language in ('RU',):
        assert store.save_accepted_texts(job['id'], job['claim_token'], language, sample_texts(language))
    assert store.finish_texts(job['id'], job['claim_token'], deliver=True)
    google_ids(store)


def test_http_full_path_and_delivery_retry_use_same_texts_and_file(settings):
    app = create_app(replace(settings, editorial_enabled=True, delivery_enabled=True))
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        csrf = sign_in(client)
        request_id = str(uuid.uuid4())
        data = {'csrf': csrf, 'request_id': request_id, 'news': 'Источник, 19 октября 2026 года.'}
        assert client.post('/formats/jobs', data=data | {'news': ' \n\t'}).status_code == 422
        first = client.post('/formats/jobs', data=data)
        assert first.status_code == 303 and client.post('/formats/jobs', data=data).headers['location'] == first.headers['location']
        store = app.state.store
        job = store.claim()
        editor_calls, writer_calls = [], []

        class Editor:
            def generate(self, news):
                editor_calls.append(news)
                return Brief('Синтетическое ТЗ', 'fake', 'gpt-6-luna', {})
            def close(self):
                pass

        assert process_editorial(store, job, Editor, lambda: writer_with([response(k) for k in ('RU',)], writer_calls), deliver=True)
        assert len(store.history()) == 1 and len(editor_calls) == 1 and len(writer_calls) == 1
        assert client.get('/formats/api/jobs/' + job['id']).json()['status'] == 'delivery_queued'
        google_ids(store)
        api = FakeAPI(store.accepted_texts(job['id']))
        api.crash_copy = True
        assert not process_delivery(store, store.claim_delivery(), lambda: api)
        assert store.delivery(job['id'])['error'] == DELIVERY_FAILURE
        url = first.headers['location'] + '/delivery'
        assert client.post(url, data={'csrf': 'wrong'}).status_code == 403
        assert client.post(url, data={'csrf': csrf}, headers={'Origin': 'https://foreign.test'}).status_code == 403
        assert client.post(url, data={'csrf': csrf}).status_code == 303
        reopened = Store(store.path)
        reopened.initialize()
        assert process_delivery(reopened, reopened.claim_delivery(), lambda: api)
        assert api.copies == 1 and api.batches == 2
        assert len(editor_calls) == 1 and len(writer_calls) == 1
        page = client.get(first.headers['location'])
        assert 'Открыть документ Google' in page.text and 'https://docs.google.com/document/d/copy-1/edit' in page.text
        assert 'демонстрационный результат' not in page.text.lower()
        assert client.get('/formats/api/jobs/' + job['id']).json()['status'] == 'delivery_done'
        assert client.post(url, data={'csrf': csrf}).status_code == 303
        assert reopened.claim_delivery() is None and api.copies == 1
        assert reopened.accepted_texts(job['id']) == store.accepted_texts(job['id'])
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as anonymous:
        assert anonymous.post(url, data={'csrf': csrf}).status_code == 401


def test_delivery_reclaims_expired_lease_once_and_rejects_stale_save(tmp_path):
    store, job = claimed(tmp_path)
    ready(store, job)
    old = store.claim_delivery()
    assert store.claim_delivery() is None
    with store.connection(True) as db:
        db.execute('UPDATE deliveries SET lease_until=0')
    reopened = Store(store.path)
    reopened.initialize()
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = [c for c in pool.map(lambda _: reopened.claim_delivery(), range(8)) if c]
    assert len(claims) == 1 and claims[0]['claim_token'] != old['claim_token']
    assert not store.finish_delivery(job['id'], old['claim_token'], error='stale')
    assert not store.renew_delivery(job['id'], old['claim_token'])
    api = FakeAPI(store.accepted_texts(job['id']))
    assert process_delivery(reopened, claims[0], lambda: api)
    assert store.delivery(job['id'])['status'] == 'done' and api.copies == 1


def test_google_ambiguous_failure_before_copy_never_issues_second_copy(tmp_path):
    store, job = claimed(tmp_path)
    ready(store, job)
    api = FakeAPI(store.accepted_texts(job['id']))
    original, posts = api.call, []

    def failed_copy(method, url, body=None):
        if method == 'POST':
            posts.append(url)
            raise GoogleError(503)
        return original(method, url, body)

    api.call = failed_copy
    assert not process_delivery(store, store.claim_delivery(), lambda: api)
    assert store.queue_delivery(job['id'])
    assert not process_delivery(store, store.claim_delivery(), lambda: api)
    assert len(posts) == 1 and store.delivery(job['id'])['status'] == 'failed'
    assert len(store.accepted_texts(job['id'])) == 1


def test_delivery_queue_is_atomic_with_text_completion(tmp_path):
    store, job = claimed(tmp_path)
    for language in ('RU',):
        assert store.save_accepted_texts(job['id'], job['claim_token'], language, sample_texts(language))
    with store.connection(True) as db:
        db.execute("CREATE TRIGGER interrupted_delivery BEFORE INSERT ON deliveries BEGIN SELECT RAISE(ABORT,'simulated interrupted transaction'); END")
    with pytest.raises(Exception, match='simulated interrupted transaction'):
        store.finish_texts(job['id'], job['claim_token'], deliver=True)
    assert store.job(job['id'])['status'] == 'processing' and store.delivery(job['id']) is None
    with store.connection(True) as db:
        db.execute('DROP TRIGGER interrupted_delivery')
    assert store.finish_texts(job['id'], job['claim_token'], deliver=True)
    assert store.delivery(job['id'])['status'] == 'queued'


def test_health_signals_are_separate_and_incomplete_job_cannot_deliver(tmp_path):
    store, job = claimed(tmp_path)
    store.service_heartbeat('delivery')
    assert store.service_alive('delivery') and not store.worker_alive()
    assert not store.queue_delivery(job['id'])
    assert store.claim_delivery() is None
