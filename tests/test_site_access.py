"""Common-password activation/rotation never changes saved Formats materials."""
import hashlib
import json
import sqlite3
import uuid
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from formats.main import COOKIE, create_app
from formats.google_oauth import CALLBACK, SCOPE
from formats.site_access import load_credential
from formats.store import Store
from test_app import PASSWORD, csrf, settings, sign_in

COMMON = 'common-synthetic-password'
ROTATED = 'rotated-synthetic-password'


def encoded(password):
    salt = '0123456789abcdef0123456789abcdef'
    value = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return 'scrypt$16384$8$1$' + salt + '$' + value.hex()


def activate(path, password=COMMON, version='a' * 32):
    data = {'version': version, 'password_hash': encoded(password)}
    replacement = path.with_suffix('.new')
    replacement.write_text(json.dumps(data), encoding='utf-8')
    replacement.replace(path)
    return data


@pytest.fixture
def site_file(tmp_path, monkeypatch):
    path = tmp_path / 'credentials.json'
    path.write_text('{"version":"","password_hash":""}')
    monkeypatch.setenv('SITE_ACCESS_FILE', str(path))
    return path


def common_sign_in(client, password=COMMON):
    response = client.get('/formats/login')
    assert response.status_code == 200 and 'name="username"' not in response.text
    response = client.post('/formats/login', data={'csrf': csrf(response), 'password': password})
    assert response.status_code == 303


def test_inactive_keeps_legacy_cookie_and_history(settings, site_file):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        token = sign_in(client)
        old_cookie = client.cookies.get(COOKIE)
        response = client.post('/formats/jobs', data={'csrf': token, 'request_id': str(uuid.uuid4()), 'news': 'Preserved news'})
        job = app.state.store.history()[0]
        assert client.get('/formats/history').status_code == 200
        assert client.cookies.get(COOKIE) == old_cookie
        assert app.state.store.session(old_cookie)['credential_version'] == ''
        assert app.state.store.job(job['id'])['news'] == 'Preserved news'
        assert response.status_code == 303


def test_activation_only_common_password_revokes_old_owner_cookie_and_preserves_jobs(settings, site_file):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        token = sign_in(client)
        client.post('/formats/jobs', data={'csrf': token, 'request_id': str(uuid.uuid4()), 'news': 'Keep this material'})
        before = app.state.store.history()
        old_cookie = client.cookies.get(COOKIE)
        activate(site_file)
        assert client.get('/formats/history').status_code == 401
        assert client.get('/formats/app').headers['location'] == '/formats/login'
        login = client.get('/formats/login')
        failed = client.post('/formats/login', data={'csrf': csrf(login), 'username': 'test-owner', 'password': PASSWORD})
        assert failed.status_code == 401
        common_sign_in(client)
        owner = app.state.store.session(client.cookies.get(COOKIE))
        assert owner['kind'] == 'owner' and owner['credential_version'] == 'a' * 32
        assert app.state.store.history() == before
        assert app.state.store.job(before[0]['id'])['news'] == 'Keep this material'
        # A legacy owner-session factory cannot bypass common credentials.
        bypass, _ = app.state.store.new_session('owner', 600)
        for token in (old_cookie, bypass):
            client.cookies.clear()
            client.cookies.set(COOKIE, token)
            assert client.get('/formats/history').status_code == 401


def test_rotation_revokes_owner_login_form_and_oauth_callback_across_restart(settings, site_file):
    activate(site_file)
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        common_sign_in(client)
        old_owner = client.cookies.get(COOKIE)
        assert client.get('/formats/google').status_code == 200
        activate(site_file, ROTATED, 'b' * 32)
        assert client.get('/formats/google').status_code == 401
        assert client.get('/formats/oauth/google/callback?code=synthetic&state=synthetic').status_code == 401
        assert client.post('/formats/jobs', data={}).status_code == 401
        assert client.get('/formats/login').status_code == 200
        stale_form = csrf(client.get('/formats/login'))
        activate(site_file, ROTATED, 'c' * 32)
        assert client.post('/formats/login', data={'csrf': stale_form, 'password': ROTATED}).status_code == 401
        common_sign_in(client, ROTATED)
        new_cookies = client.cookies
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False, cookies=new_cookies) as client:
        assert client.get('/formats/history').status_code == 200
        client.cookies.clear()
        client.cookies.set(COOKIE, old_owner)
        assert client.get('/formats/history').status_code == 401


@pytest.mark.parametrize('content', ['{}', '[]', 'null', '{broken',
    '{"version":"","password_hash":false}',
    '{"version":"","password_hash":"","version":""}',
    json.dumps({'version': 'A' * 32, 'password_hash': encoded(COMMON)}),
    json.dumps({'version': 'a' * 32, 'password_hash': 'scrypt$999999$8$1$ab$cd'}),
    json.dumps({'version': 'a' * 32, 'password_hash': ''})])
def test_invalid_configured_file_fails_closed_even_with_existing_cookie(settings, site_file, content):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        sign_in(client)
        site_file.write_text(content)
        assert client.get('/formats/login').status_code == 503
        assert client.get('/formats/history').status_code == 503
        assert client.get('/formats/google').status_code == 503
        assert client.post('/formats/login', data={}).status_code == 503
        assert client.get('/formats/healthz').status_code == 200


def test_missing_configured_file_cannot_fall_back_to_standalone(settings, site_file, capsys):
    site_file.unlink()
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
        response = client.get('/formats/login')
        assert response.status_code == 503
        assert str(site_file) not in response.text and capsys.readouterr().out == ''


def test_atomic_password_rotation_during_verification_cannot_mint_owner_cookie(settings, site_file, monkeypatch):
    from formats.site_access import password_matches as real_matches
    activate(site_file)

    def rotate(password, expected):
        matches = real_matches(password, expected)
        activate(site_file, ROTATED, 'b' * 32)
        return matches

    monkeypatch.setattr('formats.main.password_matches', rotate)
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        login = client.get('/formats/login')
        assert client.post('/formats/login', data={'csrf': csrf(login), 'password': COMMON}).status_code == 401
        assert app.state.store.session(client.cookies.get(COOKIE))['kind'] == 'login'


def test_common_owner_keeps_google_oauth_flow(settings, site_file, tmp_path):
    activate(site_file)
    client_file = tmp_path / 'google-client.json'
    token_file = tmp_path / 'private' / 'google-token.json'
    client_file.write_text(json.dumps({'formats_owner_email': 'synthetic@example.test', 'web': {
        'client_id': 'synthetic-client', 'client_secret': 'synthetic-secret', 'redirect_uris': [CALLBACK]}}))
    config = replace(settings, google_client_file=client_file, google_token_file=token_file)
    app = create_app(config)
    calls = []

    def transport(method, url, body, headers):
        calls.append(method)
        if method == 'GET':
            return {'user': {'emailAddress': 'synthetic@example.test'}}
        return {'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh', 'scope': SCOPE}

    app.state.google.transport = transport
    with TestClient(app, base_url=config.origin, follow_redirects=False) as client:
        common_sign_in(client)
        start = client.post('/formats/google/connect', data={'csrf': csrf(client.get('/formats/app'))})
        assert start.status_code == 303
        state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
        response = client.get('/formats/oauth/google/callback', params={'state': state, 'code': 'synthetic-code'})
        assert response.headers['location'] == '/formats/google?outcome=connected'
        assert response.headers['referrer-policy'] == 'no-referrer'
        assert json.loads(token_file.read_text()) == {'refresh_token': 'synthetic-refresh'}
        assert calls == ['POST', 'GET', 'POST']


def test_migrate_old_session_table_without_losing_rows_or_materials(tmp_path, monkeypatch):
    monkeypatch.delenv('SITE_ACCESS_FILE', raising=False)
    path = tmp_path / 'legacy.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE sessions(token_hash TEXT PRIMARY KEY,csrf TEXT NOT NULL,kind TEXT NOT NULL,expires REAL NOT NULL)')
        db.execute("INSERT INTO sessions VALUES ('old-token','old-csrf','owner',9999999999)")
    store = Store(path)
    store.initialize()
    store.create_job(str(uuid.uuid4()), 'Never delete this news')
    store.initialize()
    with store.connection() as db:
        row = dict(db.execute('SELECT * FROM sessions').fetchone())
        assert row == {'token_hash': 'old-token', 'csrf': 'old-csrf', 'kind': 'owner', 'expires': 9999999999, 'credential_version': ''}
        assert db.execute('PRAGMA user_version').fetchone()[0] == 9
    assert store.job(store.history()[0]['id'])['news'] == 'Never delete this news'
    assert load_credential().version == ''
