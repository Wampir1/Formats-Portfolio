import json
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from formats.config import Settings
from formats.main import COOKIE, create_app
from formats.store import Store

PASSWORD = "only-a-synthetic-test-password"
TEST_HASH = PasswordHasher().hash(PASSWORD)


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path / "db.sqlite3", "https://testserver", True, "test-owner", TEST_HASH)


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.text)[1]


def sign_in(client):
    token = csrf(client.get("/formats/login"))
    response = client.post("/formats/login", data={"csrf": token, "username": "test-owner", "password": PASSWORD})
    assert response.status_code == 303
    return csrf(client.get("/formats/app"))


def test_public_paths_and_closed_routes(settings):
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
        for path in ("/formats/", "/formats/privacy.html", "/formats/styles.css", "/formats/static/app.js", "/formats/healthz"):
            assert client.get(path).status_code == 200
        assert client.get("/formats").headers["location"] == "/formats/"
        assert client.get("/formats/app").headers["location"] == "/formats/login"
        for path in ("/formats/history", "/formats/jobs/unknown", "/formats/api/jobs/unknown", "/formats/google", "/formats/oauth/google/callback"):
            assert client.get(path).status_code == 401
        assert client.post("/formats/jobs", data={"news": "hello"}).status_code == 401
        for path in ("/register", "/formats/register", "/oauth/google/callback", "/docs", "/formats/.secrets/app-auth.json"):
            assert client.get(path).status_code == 404


def test_referrer_policy_keeps_html_form_origin_and_hides_oauth_callback(settings):
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
        assert client.get('/formats/login').headers['referrer-policy'] == 'same-origin'
        sign_in(client)
        assert client.get('/formats/app').headers['referrer-policy'] == 'same-origin'
        assert client.get('/formats/google').headers['referrer-policy'] == 'same-origin'
        assert client.get('/formats/oauth/google/callback').headers['referrer-policy'] == 'no-referrer'


def test_login_logout_rotation_and_cookie(settings):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        response = client.get("/formats/login")
        old = client.cookies.get(COOKIE)
        assert all(flag in response.headers["set-cookie"] for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/formats/"))
        data = {"csrf": csrf(response), "username": "test-owner", "password": "wrong"}
        assert client.post("/formats/login", data=data).status_code == 401
        data["username"] = "unknown-owner"
        data["password"] = PASSWORD
        assert client.post("/formats/login", data=data).status_code == 401
        data["username"] = "test-owner"
        assert client.post("/formats/login", data=data).status_code == 303
        owner = client.cookies.get(COOKIE)
        assert owner != old and app.state.store.session(old) is None
        token = csrf(client.get("/formats/app"))
        assert client.post("/formats/logout", data={"csrf": ""}).status_code == 403
        assert client.post("/formats/logout", data={"csrf": token}).status_code == 303
        assert app.state.store.session(owner) is None
        client.cookies.set(COOKIE, owner, domain="testserver.local", path="/formats/")
        assert client.get("/formats/history").status_code == 401


@pytest.mark.parametrize("news", ["", " ", "\t\r\n", "\u2003 \n"])
def test_empty_rejected(settings, news):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        token = sign_in(client)
        response = client.post("/formats/jobs", data={"csrf": token, "request_id": str(uuid.uuid4()), "news": news})
        assert response.status_code == 422
        assert app.state.store.history() == []


def test_csrf_on_all_mutations(settings):
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
        response = client.get("/formats/login")
        good_login = {"csrf": csrf(response), "username": "test-owner", "password": PASSWORD}
        assert client.post("/formats/login", data=good_login | {"csrf": "wrong"}).status_code == 403
        assert client.post("/formats/login", data=good_login, headers={"Origin": "https://other.invalid"}).status_code == 403
        token = sign_in(client)
        data = {"csrf": token, "request_id": str(uuid.uuid4()), "news": "news"}
        for bad in ("", "wrong", "токен"):
            assert client.post("/formats/jobs", data=data | {"csrf": bad}).status_code == 403
        assert client.post("/formats/jobs", data=data, headers={"Origin": "null"}).status_code == 403
        assert client.post("/formats/jobs", data=data, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.post("/formats/logout", data={"csrf": token}, headers={"Origin": "https://other.invalid"}).status_code == 403


@pytest.mark.parametrize('headers', [
    {'Origin': 'null'}, {'Origin': 'http://[malformed'},
    {'Origin': 'https://private-source.invalid'},
    {'Origin': 'https://testserver', 'Sec-Fetch-Site': 'cross-site'},
])
def test_source_diagnostic_contains_no_credentials_or_header_values(settings, capsys, headers):
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
        token = csrf(client.get('/formats/login'))
        response = client.post('/formats/login', headers=headers, data={
            'csrf': token, 'username': 'private-username', 'password': 'private-password'})
        assert response.status_code == 403
        output = capsys.readouterr().out
        diagnostic = json.loads(output)
        assert diagnostic['event'] == 'request_source_rejected'
        assert diagnostic['action'] == 'login'
        assert not any(secret in output for secret in [token, 'private-username', 'private-password', 'private-source.invalid', 'http://[malformed'])


def test_no_news_limit_idempotency_and_escape(settings):
    app = create_app(settings)
    news = "  <script>alert('news')</script>\n" + "Новость 🎉\n" * 130_000
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        token = sign_in(client)
        data = {"csrf": token, "request_id": str(uuid.uuid4()), "news": news}
        response = client.post("/formats/jobs", data=data)
        assert response.status_code == 303
        assert client.post("/formats/jobs", data=data).headers["location"] == response.headers["location"]
        assert client.post("/formats/jobs", data=data | {"news": "other"}).status_code == 409
        assert len(app.state.store.history()) == 1
        job_id = response.headers["location"].rsplit("/", 1)[1]
        assert app.state.store.job(job_id)["news"] == news
        assert "&lt;script&gt;" in client.get(response.headers["location"]).text
        assert client.get("/formats/api/jobs/" + job_id).json()["status"] == "queued"
        form = client.get("/formats/app").text
        assert 'type="file"' not in form and "maxlength" not in form
        assert 'name="news"' in form


def test_rate_limit_survives_restart(settings):
    for turn in range(2):
        with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False) as client:
            token = csrf(client.get("/formats/login"))
            for _ in range(5 if turn == 0 else 1):
                response = client.post("/formats/login", data={"csrf": token, "username": "any", "password": "bad"}, headers={"X-Forwarded-For": str(uuid.uuid4())})
                assert response.status_code == (401 if turn == 0 else 429)
            if turn:
                assert response.headers["Retry-After"] == "900"


def test_global_login_limit_is_atomic(settings):
    store = Store(settings.database)
    store.initialize()
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda i: store.reserve_login(str(i), 900, 5, 30), range(40)))
    assert sum(results) == 30


def test_sessions_expire_and_unknown_cookie_fails(settings):
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        client.cookies.set(COOKIE, "invented")
        assert client.get("/formats/history").status_code == 401
        client.cookies.clear()
        sign_in(client)
        with app.state.store.connection(True) as db:
            db.execute("UPDATE sessions SET expires=?", (time.time() - 1,))
        assert client.get("/formats/history").status_code == 401


def test_database_reopen_and_worker_lease(settings):
    store = Store(settings.database)
    store.initialize()
    request_id = str(uuid.uuid4())
    with ThreadPoolExecutor(8) as pool:
        jobs = list(pool.map(lambda _: store.create_job(request_id, "unchanged news")[0], range(12)))
    assert len({j["id"] for j in jobs}) == 1
    first = store.claim()
    assert store.claim() is None
    with store.connection(True) as db:
        db.execute("UPDATE jobs SET lease_until=?", (time.time() - 1,))
    reopened = Store(settings.database)
    reopened.initialize()
    resumed = reopened.claim()
    assert resumed["id"] == first["id"]
    assert not store.finish(first["id"], first["claim_token"], {"demo": True})
    assert reopened.finish(resumed["id"], resumed["claim_token"], {"demo": True, "message": "demo"})
    assert reopened.claim() is None
    saved = reopened.job(first["id"])
    assert saved["news"] == "unchanged news" and saved["status"] == "demo_done"
    assert json.loads(saved["result"])["demo"] is True


def test_session_and_history_persist_on_app_restart(settings):
    first = create_app(settings)
    with TestClient(first, base_url=settings.origin, follow_redirects=False) as client:
        token = sign_in(client)
        response = client.post("/formats/jobs", data={"csrf": token, "request_id": str(uuid.uuid4()), "news": "persist"})
        cookies = client.cookies
    with TestClient(create_app(settings), base_url=settings.origin, follow_redirects=False, cookies=cookies) as client:
        assert response.headers["location"] in client.get("/formats/history").text
        assert client.get(response.headers["location"]).status_code == 200


def test_origin_and_hash_configuration(settings, monkeypatch, tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"username": "synthetic", "password_hash": TEST_HASH}))
    monkeypatch.setenv("FORMATS_AUTH_FILE", str(auth))
    monkeypatch.setenv("FORMATS_ORIGIN", "https://formats.example.test")
    monkeypatch.setenv("FORMATS_SECURE_COOKIE", "false")
    with pytest.raises(ValueError):
        Settings.load()
    monkeypatch.setenv("FORMATS_ORIGIN", "http://127.0.0.1:18080")
    assert Settings.load().secure_cookie is False
    monkeypatch.setenv("FORMATS_SECURE_COOKIE", "true")
    with pytest.raises(ValueError):
        Settings.load()
    auth.write_text(json.dumps({"username": "synthetic", "password_hash": TEST_HASH, "password": "forbidden"}))
    with pytest.raises(ValueError):
        Settings.load()


def test_editorial_brief_is_private_escaped_and_has_no_fake_document(settings):
    from formats.editorial import Brief
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        sign_in(client)
        store = app.state.store
        row, _ = store.create_job(str(uuid.uuid4()), 'source')
        job = store.claim()
        number = store.reserve_openai_attempt(job['id'], job['claim_token'])
        assert store.save_brief(job['id'], job['claim_token'], number,
                                Brief('<script>private</script> ТЗ', 'resp_fake', 'gpt-6-luna', {}))
        assert store.finish_brief(job['id'], job['claim_token'])
        url = '/formats/jobs/' + row['id']
        page = client.get(url)
        assert 'Редакционное ТЗ сохранено' in page.text
        assert '&lt;script&gt;private&lt;/script&gt;' in page.text
        assert 'Открыть документ Google' not in page.text
        assert client.get('/formats/api/jobs/' + row['id']).json()['status'] == 'brief_ready'
        client.cookies.clear()
        assert client.get(url).status_code == 401


def test_accepted_materials_are_private_escaped_and_only_shown_when_complete(settings):
    from dataclasses import replace
    from formats.editorial import FAILURE
    from formats.text_requirements import LANGUAGES
    from text_samples import sample_texts
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin, follow_redirects=False) as client:
        sign_in(client)
        store = app.state.store
        row, _ = store.create_job(str(uuid.uuid4()), 'source')
        job = store.claim()
        url = '/formats/jobs/' + row['id']
        for language in LANGUAGES:
            texts = replace(sample_texts(language), banner='<script>private-material</script>')
            assert store.save_accepted_texts(job['id'], job['claim_token'], language, texts)
        assert 'private-material' not in client.get(url).text
        assert store.finish_texts(job['id'], job['claim_token'])
        page = client.get(url)
        assert 'Материалы сохранены' in page.text
        assert '&lt;script&gt;private-material&lt;/script&gt;' in page.text
        assert all('Материалы ' + language in page.text for language in LANGUAGES)
        assert 'Открыть документ Google' not in page.text
        assert client.get('/formats/api/jobs/' + row['id']).json()['status'] == 'texts_ready'
        # A failed job may keep accepted RU, but must not present an incomplete result.
        row, _ = store.create_job(str(uuid.uuid4()), 'another source')
        failed = store.claim()
        assert store.save_accepted_texts(failed['id'], failed['claim_token'], 'RU',
                                         replace(sample_texts('RU'), banner='<script>private-material</script>'))
        assert store.finish(failed['id'], failed['claim_token'], error=FAILURE)
        page = client.get('/formats/jobs/' + failed['id'])
        assert FAILURE in page.text and 'private-material' not in page.text
        client.cookies.clear()
        assert client.get(url).status_code == 401
