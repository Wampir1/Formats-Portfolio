"""Private, idempotent News export with exact rich prefix and existing Google retries."""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from formats.delivery import process_delivery
from formats.editorial import Brief
from formats.google_export import paragraph_text, paragraphs, verify_export, verify_russian_styles
from formats.google_oauth import GoogleError
from formats.main import create_app
from formats.news_prefix import text as prefix_text, verify as verify_prefix, view
from formats.store import Store
from formats.worker import process_editorial
from test_app import settings, sign_in
from test_delivery import google_ids
from test_editorial_formatting import EditorialFakeAPI
from test_writer import response, writer_with

KEY = 'synthetic-news-bridge-key-not-a-real-secret'
AUTH = {'Authorization': 'Bearer ' + KEY}
BASE = '/internal/news-exports'


def payload(title='📈 Новость 👩‍💻'):
    return {'request_id': str(uuid.uuid4()), 'title': title, 'paragraphs': [
        {'runs': [{'text': 'Рост — ', 'bold': False, 'italic': False},
                  {'text': '12% 👩‍💻', 'bold': True, 'italic': True},
                  {'text': ' и {{FORMATS_RU_email_header}}.', 'bold': False, 'italic': False}]},
        {'runs': [{'text': '  e\u0301\t– «точный» текст.  ', 'bold': False, 'italic': True}]}]}


@pytest.fixture
def bridge(settings, tmp_path, monkeypatch):
    key_file = tmp_path / 'bridge.key'
    key_file.write_text(KEY)
    monkeypatch.setenv('FORMATS_NEWS_BRIDGE_KEY_FILE', str(key_file))
    client_file, token_file = tmp_path / 'google.json', tmp_path / 'google-token.json'
    client_file.write_text('{}')
    token_file.write_text('{}')
    config = replace(settings, editorial_enabled=True, delivery_enabled=True,
                     google_client_file=client_file, google_token_file=token_file)
    app = create_app(config)
    with TestClient(app, base_url='http://formats-web', follow_redirects=False) as client:
        google_ids(app.state.store)
        yield client, app.state.store, config, key_file


def test_internal_auth_host_and_only_bridge_lookup(bridge):
    client, store, _, _ = bridge
    unknown = str(uuid.uuid4())
    assert client.get(BASE + '/' + unknown).status_code == 401
    assert client.get(BASE + '/' + unknown, headers={'Authorization': 'Bearer wrong'}).status_code == 401
    assert client.get(BASE + '/' + unknown, headers=AUTH).status_code == 404
    assert client.get(BASE + '/' + unknown, headers=AUTH | {'Host': 'untrusted.invalid'}).status_code == 400
    standalone, _ = store.create_job(unknown, 'Private standalone news')
    for identity in (unknown, standalone['id']):
        assert client.get(BASE + '/' + identity, headers=AUTH).status_code == 404
        assert client.post(BASE + '/' + identity + '/retry', headers=AUTH).status_code == 404
    assert client.post(BASE, content='{malformed').status_code == 401


def test_owner_cookie_is_not_bridge_auth(bridge):
    client, store, config, _ = bridge
    with TestClient(create_app(config), base_url=config.origin, follow_redirects=False) as owner:
        sign_in(owner)
        assert owner.get(BASE + '/' + str(uuid.uuid4())).status_code == 401


def test_secret_failure_is_closed_without_path_or_source_leak(bridge, capsys):
    client, _, _, key_file = bridge
    key_file.unlink()
    result = client.post(BASE, json=payload(), headers=AUTH)
    assert result.status_code == 503
    assert str(key_file) not in result.text and KEY not in result.text
    assert capsys.readouterr().out == ''


def test_missing_google_stops_before_any_job_or_model(bridge):
    client, store, config, _ = bridge
    config.google_token_file.unlink()
    assert client.post(BASE, json=payload(), headers=AUTH).status_code == 424
    assert store.history() == []


@pytest.mark.parametrize('change', [lambda p: p.update(request_id='not-uuid'),
    lambda p: p['paragraphs'][0]['runs'][0].update(bold='false'),
    lambda p: p['paragraphs'][0]['runs'][0].update(text='\ud800'),
    lambda p: p.update(paragraphs=[]), lambda p: p.update(unexpected='field')])
def test_invalid_payload_is_not_queued_or_reflected(bridge, change):
    client, store, _, _ = bridge
    value = payload()
    change(value)
    # ASCII escaping permits testing an unpaired surrogate safely on the wire.
    result = client.post(BASE, content=json.dumps(value), headers=AUTH | {'Content-Type': 'application/json'})
    assert result.status_code == 422 and store.history() == []
    assert 'Рост' not in result.text


def test_same_request_id_reuses_job_changed_payload_conflicts_and_restart_keeps_prefix(bridge):
    client, store, _, _ = bridge
    value = payload()
    assert client.post(BASE, json=value, headers=AUTH).json() == {'status': 'queued'}
    assert client.post(BASE, json=value, headers=AUTH).status_code == 200
    assert client.post(BASE, json=value | {'title': 'Changed'}, headers=AUTH).status_code == 409
    assert len(store.history()) == 1
    row = store.news_export(value['request_id'])
    reopened = Store(store.path)
    reopened.initialize()
    assert reopened.news_prefix(row['job_id']) == {k: v for k, v in value.items() if k != 'request_id'}
    source = store.job(row['job_id'])['news']
    assert source == value['title'] + '\n\n' + '\n\n'.join(''.join(r['text'] for r in p['runs']) for p in value['paragraphs'])
    assert '<strong>' not in source
    prefix = reopened.news_prefix(row['job_id'])
    with ThreadPoolExecutor(6) as pool:
        rows = list(pool.map(lambda _: reopened.create_news_export(value['request_id'], prefix, source), range(12)))
    assert not any(created for _, created in rows) and len(reopened.history()) == 1


class PrefixAPI(EditorialFakeAPI):
    def __init__(self, texts, initial, crash):
        super().__init__(texts)
        self.initial = initial
        self.crash_copy = crash == 'copy'
        self.crash_prefix = crash == 'prefix'
        self.names = []

    def call(self, method, url, body=None):
        if method == 'POST' and '/copy?' in url:
            self.names.append(body['name'])
        result = super().call(method, url, body)
        if method == 'POST' and ':batchUpdate' in url and self.crash_prefix:
            if any(r.get('insertText', {}).get('text') == prefix_text(self.initial) for r in body['requests']):
                self.crash_prefix = False
                raise GoogleError()  # Google committed; response was lost.
        return result


@pytest.mark.parametrize('crash', [None, 'copy', 'prefix'])
@pytest.mark.parametrize('title', ['', '📈 Новость 👩‍💻'])
def test_exact_news_first_six_formats_unchanged_and_google_retry_never_regenerates(bridge, crash, title):
    client, store, _, _ = bridge
    value = payload(title)
    assert client.post(BASE, json=value, headers=AUTH).status_code == 202
    job = store.claim()
    assert client.get(BASE + '/' + value['request_id'], headers=AUTH).json() == {'status': 'writing'}
    inputs, calls = [], []

    class Editor:
        def generate(self, news):
            inputs.append(news)
            return Brief('Synthetic accepted brief', 'synthetic', 'gpt-6.2-sol', {})
        def close(self):
            pass

    assert process_editorial(store, job, Editor, lambda: writer_with([response()], calls), deliver=True)
    assert len(inputs) == len(calls) == 1 and inputs[0] == job['news']
    accepted = store.accepted_texts(job['id'])
    saved_prefix = store.news_prefix(job['id'])
    api = PrefixAPI(accepted, saved_prefix, crash)
    assert client.get(BASE + '/' + value['request_id'], headers=AUTH).json() == {'status': 'exporting'}
    result = process_delivery(store, store.claim_delivery(), lambda: api)
    if crash:
        assert not result
        state = client.get(BASE + '/' + value['request_id'], headers=AUTH).json()
        assert state['status'] == 'failed' and state['retryable'] is True
        assert client.post(BASE + '/' + value['request_id'] + '/retry', headers=AUTH).json() == {'status': 'exporting'}
        reopened = Store(store.path)
        reopened.initialize()
        assert process_delivery(reopened, reopened.claim_delivery(), lambda: api)
    else:
        assert result
    done = client.get(BASE + '/' + value['request_id'], headers=AUTH).json()
    assert done == {'status': 'done', 'url': 'https://docs.google.com/document/d/copy-1/edit'}
    assert client.post(BASE + '/' + value['request_id'] + '/retry', headers=AUTH).json() == done
    assert client.post(BASE, json=value, headers=AUTH).json() == done
    assert store.claim_delivery() is None and api.copies == 1 and api.batches == 3
    assert len(inputs) == len(calls) == 1 and store.accepted_texts(job['id']) == accepted
    document = api.docs['copy-1']
    assert verify_prefix(document, saved_prefix)['news_inline_formatting_exact']
    ordinary, size = view(document, saved_prefix)
    assert size > 0 and verify_export(api.docs['template'], ordinary, accepted)['exact_text']
    assert verify_russian_styles(api.docs['template'], ordinary, accepted)['emphasis_exact']
    full = ''.join(paragraph_text(p) for p in paragraphs(document['tabs'][0]))
    suffix = ''.join(paragraph_text(p) for p in paragraphs(ordinary['tabs'][0]))
    assert full == prefix_text(saved_prefix) + suffix
    assert full.count('Рост — 12% 👩‍💻 и {{FORMATS_RU_email_header}}.') == 1
    assert api.names[0].startswith((title or 'Новость') + ' – материалы')


def test_writing_failure_cannot_retry_generation(bridge):
    client, store, _, _ = bridge
    value = payload()
    client.post(BASE, json=value, headers=AUTH)
    job = store.claim()
    assert store.finish(job['id'], job['claim_token'], error='Synthetic failure')
    status = client.get(BASE + '/' + value['request_id'], headers=AUTH).json()
    assert status['status'] == 'failed' and status['retryable'] is False
    assert client.post(BASE + '/' + value['request_id'] + '/retry', headers=AUTH).status_code == 409
    assert store.claim() is None and store.claim_delivery() is None


def test_bridge_metadata_changes_block_old_database_rollback(tmp_path):
    import sqlite3
    from formats.operations import backup, restore
    store = Store(tmp_path / 'db.sqlite3')
    store.initialize()
    old = backup(store, 'pre-bridge.sqlite3')
    with sqlite3.connect(old['path']) as db:
        db.execute('DROP TABLE news_exports')
        db.execute('PRAGMA user_version=8')
    assert restore(store, 'pre-bridge.sqlite3')['restored']
    store.initialize()
    value = payload()
    store.create_news_export(value['request_id'], {k: v for k, v in value.items() if k != 'request_id'}, 'Preserve news')
    with pytest.raises(ValueError, match='Автоматический откат базы запрещён'):
        restore(store, 'pre-bridge.sqlite3')
