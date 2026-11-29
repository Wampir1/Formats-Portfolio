import base64
import copy
import hashlib
import json
import os
import time
import urllib.parse
import uuid
from dataclasses import asdict, replace
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from formats.demo_texts import demo_texts
from formats.google_demo import save_demo
from formats.google_export import Delivery, GoogleAPI, FIELDS, TITLES, check_layout, fill_requests, marker, template_locations, utf16, verify_export
from formats.google_oauth import CALLBACK, SCOPE, GoogleError, GoogleOAuth
from formats.main import create_app
from formats.store import Store
from test_app import settings, sign_in


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / 'db.sqlite3')
    value.initialize()
    return value


@pytest.fixture
def oauth(store, tmp_path):
    client = tmp_path / 'client.json'
    client.write_text(json.dumps({'formats_owner_email': 'synthetic-owner@example.test', 'web': {'client_id': 'synthetic-client', 'client_secret': 'synthetic-secret', 'redirect_uris': [CALLBACK]}}))
    value = GoogleOAuth(store, client, tmp_path / 'private/token.json')
    value.calls = []

    def transport(method, url, body, headers):
        value.calls.append((method, url, urllib.parse.parse_qs(body.decode()) if body else {}))
        if method == 'GET':
            return {'user': {'emailAddress': 'synthetic-owner@example.test'}}
        return {'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh', 'scope': SCOPE}
    value.transport = transport
    return value


def state(oauth, owner='owner'):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(oauth.begin(owner)).query)


def test_oauth_only_file_offline_pkce_and_single_use(oauth):
    query = state(oauth)
    assert query['scope'] == [SCOPE]
    assert query['access_type'] == ['offline']
    assert query['include_granted_scopes'] == ['false']
    assert query['prompt'] == ['consent']
    assert query['redirect_uri'] == [CALLBACK]
    assert query['code_challenge_method'] == ['S256']
    oauth.exchange(query['state'][0], 'synthetic-code', 'owner')
    assert len(oauth.calls) == 3
    verifier = oauth.calls[0][2]['code_verifier'][0]
    assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=') == query['code_challenge'][0]
    assert oauth.calls[2][2]['grant_type'] == ['refresh_token']
    assert json.loads(oauth.token_file.read_text()) == {'refresh_token': 'synthetic-refresh'}
    if os.name != 'nt':
        assert oauth.token_file.stat().st_mode & 0o777 == 0o600
    with pytest.raises(GoogleError):
        oauth.exchange(query['state'][0], 'synthetic-code', 'owner')
    assert len(oauth.calls) == 3


@pytest.mark.parametrize('bad', ['state', 'owner', 'expired', 'superseded'])
def test_oauth_rejects_unbound_expired_and_superseded_state(oauth, bad):
    query = state(oauth)
    if bad == 'expired':
        with oauth.store.connection(True) as db:
            db.execute('UPDATE google_states SET expires=0')
    if bad == 'superseded':
        state(oauth)
    with pytest.raises(GoogleError):
        oauth.exchange('wrong' if bad == 'state' else query['state'][0], 'code', 'stranger' if bad == 'owner' else 'owner')
    assert oauth.calls == []
    assert not oauth.token_file.exists()


@pytest.mark.parametrize('result', [
    {'access_token': 'x', 'scope': SCOPE},
    {'refresh_token': 'x', 'scope': SCOPE + ' https://www.googleapis.com/auth/drive'},
    {'refresh_token': 'x', 'scope': ''},
])
def test_oauth_rejects_missing_refresh_and_extra_scopes(oauth, result):
    oauth.transport = lambda *args: result
    with pytest.raises(GoogleError):
        oauth.exchange(state(oauth)['state'][0], 'code', 'owner')
    assert not oauth.token_file.exists()


def test_oauth_failed_exchange_not_retried_or_exposed(oauth):
    calls = []
    def fail(*args):
        calls.append(1)
        raise GoogleError(503)
    oauth.transport = fail
    with pytest.raises(GoogleError) as error:
        oauth.exchange(state(oauth)['state'][0], 'private-code', 'owner')
    assert len(calls) == 1
    assert 'private-code' not in str(error.value)


def test_oauth_other_google_account_not_saved(oauth):
    original = oauth.transport
    oauth.transport = lambda method, *args: {'user': {'emailAddress': 'another@example.test'}} if method == 'GET' else original(method, *args)
    with pytest.raises(GoogleError):
        oauth.exchange(state(oauth)['state'][0], 'code', 'owner')
    assert not oauth.token_file.exists()


def test_oauth_refresh_reopened_and_revocation(oauth):
    oauth.save_refresh('synthetic-refresh')
    reopened = GoogleOAuth(oauth.store, oauth.client_file, oauth.token_file, oauth.transport)
    assert reopened.access_token() == 'synthetic-access'
    def revoked(*args):
        raise GoogleError(400)
    reopened.transport = revoked
    with pytest.raises(GoogleError):
        reopened.access_token()
    assert json.loads(oauth.token_file.read_text())['refresh_token'] == 'synthetic-refresh'


@pytest.mark.parametrize('permissions', [[], [{'type': 'anyone', 'role': 'reader'}], [{'type': 'user', 'role': 'owner'}, {'type': 'user', 'role': 'reader'}]])
def test_export_rejects_shared_files(oauth, permissions):
    api = GoogleAPI(oauth)
    api.call = lambda *args: {'permissions': permissions}
    with pytest.raises(ValueError):
        api.private('synthetic-file')


def test_oauth_routes_require_login_csrf_and_hide_callback(settings, oauth):
    config = replace(settings, google_client_file=oauth.client_file, google_token_file=oauth.token_file)
    with TestClient(create_app(config), base_url='https://testserver', follow_redirects=False) as client:
        assert client.get('/formats/google').status_code == 401
        assert client.post('/formats/google/connect', data={}).status_code == 401
        assert client.get('/formats/oauth/google/callback?code=private-code&state=wrong').status_code == 401
        csrf = sign_in(client)
        assert client.post('/formats/google/connect', data={'csrf': 'wrong'}).status_code == 403
        app_oauth = client.app.state.google
        app_oauth.transport = oauth.transport
        start = client.post('/formats/google/connect', data={'csrf': csrf})
        assert start.status_code == 303
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(start.headers['location']).query)
        bad = client.get('/formats/oauth/google/callback?code=private-code&state=wrong')
        assert bad.headers['location'] == '/formats/google?outcome=failed'
        assert 'private-code' not in bad.text
        good = client.get('/formats/oauth/google/callback', params={'state': query['state'][0], 'code': 'private-code'})
        assert good.headers['location'] == '/formats/google?outcome=connected'
        assert good.headers['referrer-policy'] == 'no-referrer'
        assert 'private-code' not in good.text
        assert client.get('/formats/google').status_code == 200
        assert "form-action 'self' https://accounts.google.com" in client.get('/formats/google').headers['content-security-policy']
        assert "form-action 'self';" not in client.get('/formats/google').headers['content-security-policy']
        assert 'accounts.google.com' not in client.get('/formats/app').headers['content-security-policy']


def template_doc():
    tabs = []
    for language in ('RU', 'EN', 'DE'):
        content, index = [], 1
        groups = (FIELDS[:3], FIELDS[3:4], FIELDS[4:5], FIELDS[5:7], FIELDS[7:])
        def paragraph(text, style='NORMAL_TEXT', rule=False):
            nonlocal index
            element = {'startIndex': index, 'textRun': {'content': text}}
            elements = [element]
            if rule:
                elements.insert(0, {'horizontalRule': {}, 'startIndex': index})
            content.append({'paragraph': {'elements': elements, 'paragraphStyle': {'namedStyleType': style}}})
            index += utf16(text)
        for i, (title, fields) in enumerate(zip(TITLES[language], groups)):
            paragraph(title + '\n', 'HEADING_2')
            for field in fields:
                paragraph(marker(language, field) + '\n')
            if i < 4:
                paragraph('\n', rule=True)
        tabs.append({'tabProperties': {'title': language, 'tabId': language}, 'documentTab': {'body': {'content': content}}})
    return {'tabs': tabs, 'revisionId': 'original'}


def rendered(template, texts):
    doc = copy.deepcopy(template)
    for language, tab in zip(('RU', 'EN', 'DE'), doc['tabs']):
        for p in tab['documentTab']['body']['content']:
            for element in p['paragraph']['elements']:
                if 'textRun' in element:
                    old = element['textRun']['content']
                    for field in FIELDS:
                        if old == marker(language, field) + '\n':
                            element['textRun']['content'] = getattr(texts[language], field) + '\n'
    return doc


def test_fixed_demo_saved_once_and_all_languages_valid(store):
    first = save_demo(store)
    assert save_demo(store) == first
    assert len(store.history()) == 1
    assert store.accepted_texts(first) == {lang: demo_texts(lang) for lang in ('RU', 'EN', 'DE')}


def test_demo_concurrent_acceptance_is_atomic(store):
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda _: save_demo(Store(store.path)), range(8)))
    assert len(set(ids)) == 1
    assert len(store.accepted_texts(ids[0])) == 3


def test_export_ranges_utf16_literal_markers_and_exact_whitespace():
    template = template_doc()
    texts = {lang: replace(demo_texts(lang), banner='  e\u0301 👩‍💻\r\n' + marker(lang, 'telegram') + '\t ') for lang in ('RU', 'EN', 'DE')}
    requests = fill_requests(template, texts)
    assert len(requests) == 48
    assert utf16('👩‍💻') == 5
    for lang in ('RU', 'EN', 'DE'):
        indexes = [r['deleteContentRange']['range']['startIndex'] for r in requests if 'deleteContentRange' in r and r['deleteContentRange']['range']['tabId'] == lang]
        assert indexes == sorted(indexes, reverse=True)
        assert any(r.get('insertText', {}).get('text') == texts[lang].banner for r in requests)
    assert verify_export(template, rendered(template, texts), texts)['exact_text']
    changed = rendered(template, texts)
    changed['tabs'][0]['documentTab']['body']['content'][1]['paragraph']['elements'][0]['textRun']['content'] += ' '
    with pytest.raises(ValueError):
        verify_export(template, changed, texts)


@pytest.mark.parametrize('bad', ['tab_order', 'fourth_tab', 'nested_tab', 'fake_line', 'missing_line', 'extra_line', 'misplaced_line', 'line_inside_section', 'heading_style', 'heading_name', 'missing_marker'])
def test_template_rejects_wrong_exporter_layout(bad):
    doc = template_doc()
    ps = doc['tabs'][0]['documentTab']['body']['content']
    if bad == 'tab_order':
        doc['tabs'].reverse()
    elif bad == 'fourth_tab':
        doc['tabs'].append(copy.deepcopy(doc['tabs'][0]))
    elif bad == 'nested_tab':
        doc['tabs'][0]['childTabs'] = [{}]
    elif bad in ('missing_line', 'fake_line'):
        ps[4]['paragraph']['elements'] = [{'textRun': {'content': '────\n' if bad == 'fake_line' else '\n'}}]
    elif bad == 'misplaced_line':
        ps[0], ps[4] = ps[4], ps[0]
    elif bad == 'extra_line':
        ps[4]['paragraph']['elements'].append({'horizontalRule': {}})
    elif bad == 'line_inside_section':
        ps[3], ps[4] = ps[4], ps[3]
    elif bad == 'heading_style':
        ps[0]['paragraph']['paragraphStyle']['namedStyleType'] = 'NORMAL_TEXT'
    elif bad == 'heading_name':
        ps[0]['paragraph']['elements'][0]['textRun']['content'] = 'Wrong\n'
    else:
        ps[1]['paragraph']['elements'][0]['textRun']['content'] = 'missing\n'
    with pytest.raises(ValueError):
        template_locations(doc)


def test_readback_rejects_rule_moved_inside_accepted_field():
    template = template_doc()
    texts = {lang: demo_texts(lang) for lang in ('RU', 'EN', 'DE')}
    doc = rendered(template, texts)
    ps = doc['tabs'][0]['documentTab']['body']['content']
    rule = ps[4]['paragraph']['elements'].pop(0)
    ps[3]['paragraph']['elements'].insert(0, rule)
    with pytest.raises(ValueError):
        verify_export(template, doc, texts)


class FakeAPI:
    """Stateful Google failure simulation; no network or AI."""
    def __init__(self, texts):
        self.files, self.docs = {}, {'template': template_doc()}
        self.texts, self.copies, self.batches = texts, 0, 0
        self.crash_copy = self.crash_batch = False

    def private(self, file_id):
        pass

    def document(self, file_id):
        return copy.deepcopy(self.docs[file_id])

    def call(self, method, url, body=None):
        if method == 'GET':
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['q'][0]
            return {'files': [{'id': k} for k, tag in self.files.items() if tag in q]}
        if '/copy?' in url:
            self.copies += 1
            file_id = 'copy-' + str(self.copies)
            self.files[file_id] = body['appProperties']['formats_delivery']
            self.docs[file_id] = template_doc()
            if self.crash_copy:
                self.crash_copy = False
                raise GoogleError()  # File exists, response lost before DB save.
            return {'id': file_id}
        if ':batchUpdate' in url:
            self.batches += 1
            file_id = url.rsplit('/', 1)[1].split(':')[0]
            assert body['writeControl']['requiredRevisionId'] == 'original'
            assert body['requests'] == fill_requests(self.docs[file_id], self.texts)
            self.docs[file_id] = rendered(template_doc(), self.texts)
            self.docs[file_id]['revisionId'] = 'filled'
            if self.crash_batch:
                self.crash_batch = False
                raise GoogleError()
            return {}
        raise AssertionError(url)


@pytest.mark.parametrize('crash', [None, 'copy', 'batch'])
def test_delivery_recovers_creation_and_batch_without_second_file(store, crash):
    job_id = save_demo(store)
    api = FakeAPI(store.accepted_texts(job_id))
    api.crash_copy = crash == 'copy'
    api.crash_batch = crash == 'batch'
    delivery = Delivery(store, api)
    if crash:
        with pytest.raises(GoogleError):
            delivery.export(job_id, 'template', 'folder')
        delivery = Delivery(Store(store.path), api)  # Process restart, DB reopened.
    result = delivery.export(job_id, 'template', 'folder')
    assert delivery.export(job_id, 'template', 'folder') == result
    assert api.copies == 1
    assert api.batches == 1
    assert result['exact_text']
    with store.connection() as db:
        assert db.execute('SELECT verified FROM google_files').fetchone()[0] == 1


def test_uncertain_creation_never_recopied_even_if_search_empty(store):
    api = FakeAPI({})
    delivery = Delivery(store, api)
    api.crash_copy = True
    with pytest.raises(GoogleError):
        delivery.ensure_file('job:uncertain', {}, 'template')
    api.files.clear()  # Google's search has not indexed the file yet.
    with pytest.raises(GoogleError):
        delivery.ensure_file('job:uncertain', {}, 'template')
    assert api.copies == 1


def test_concurrent_copy_creates_one_file(store):
    api = FakeAPI({})
    delivery = Delivery(store, api)
    def attempt(_):
        try:
            return delivery.ensure_file('job:concurrent', {}, 'template')
        except GoogleError:
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert api.copies == 1
    assert set(results) <= {None, 'copy-1'}
    assert delivery.ensure_file('job:concurrent', {}, 'template') == 'copy-1'


def test_no_export_before_three_accepted_languages(store):
    job, _ = store.create_job(str(uuid.uuid4()), 'news')
    api = FakeAPI({})
    with pytest.raises(ValueError):
        Delivery(store, api).export(job['id'], 'template', 'folder')
    assert api.copies == 0
