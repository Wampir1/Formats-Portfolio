import json
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from formats.config import Settings
from formats.store import Store
from formats.press_release import press_blocks
from formats.formatting import EMAIL_VARIANTS, rich_text, rich_press_blocks
from formats.google_oauth import GoogleOAuth, GoogleError
from formats.site_access import load_credential, password_matches
from formats.news_bridge import install as install_news_bridge

ROOT = Path(__file__).resolve().parent.parent
PREFIX = "/formats"
COOKIE = "formats_session"
STATUSES = {"queued": "В очереди", "processing": "Обрабатывается", "demo_done": "Демонстрация завершена", "brief_ready": "Редакционное ТЗ готово", "texts_ready": "Материалы готовы", "failed": "Не удалось обработать"}
DELIVERY_STATUSES = {'queued': 'Документ в очереди на доставку', 'processing': 'Создаётся документ Google',
                     'done': 'Документ Google готов', 'failed': 'Не удалось доставить документ'}


def create_app(settings=None):
    settings = settings or Settings.load()
    store = Store(settings.database)

    @asynccontextmanager
    async def lifespan(app):
        store.initialize()
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.state.settings = settings
    hosts = [urlsplit(settings.origin).hostname]
    if os.getenv('FORMATS_NEWS_BRIDGE_KEY_FILE'):
        hosts.append('formats-web')
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    templates = Jinja2Templates(directory=ROOT / "formats" / "templates")
    templates.env.globals.update(prefix=PREFIX, statuses=STATUSES, editorial_enabled=settings.editorial_enabled,
                                 delivery_enabled=settings.delivery_enabled)
    templates.env.globals.update(press_blocks=press_blocks)
    templates.env.globals.update(email_variants=EMAIL_VARIANTS, rich_text=rich_text, rich_press_blocks=rich_press_blocks)
    templates.env.filters["date"] = lambda stamp: datetime.fromtimestamp(stamp, timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    hasher = PasswordHasher()
    router = APIRouter(prefix=PREFIX)
    google = GoogleOAuth(store, settings.google_client_file, settings.google_token_file) if settings.google_client_file else None
    app.state.google = google
    install_news_bridge(app, store, settings, google)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        # Chrome also checks the redirect of a submitted form. Only the OAuth
        # connection page may navigate its form flow to Google's login origin.
        form_action = "'self' https://accounts.google.com" if google and request.url.path == PREFIX + '/google' else "'self'"
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            # no-referrer makes Chrome serialize Origin as null on HTML POST
            # forms. Keep the exact-origin check and use same-origin on pages
            # with forms; OAuth callback URLs must never become referrers.
            "Referrer-Policy": "no-referrer" if request.url.path == PREFIX + '/oauth/google/callback' else "same-origin",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action " + form_action,
            "X-Robots-Tag": "noindex",
        })
        return response

    def site_credential():
        try:
            return load_credential()
        except ValueError:
            raise HTTPException(503, 'Общий доступ временно недоступен') from None

    def current_session(request, credential=None):
        credential = credential or site_credential()
        value = store.session(request.cookies.get(COOKIE))
        if value and value.get('credential_version', '') != credential.version:
            return None
        return value

    def session(request, owner=False, credential=None):
        value = current_session(request, credential)
        if not value or (owner and value["kind"] != "owner"):
            raise HTTPException(401, "Войдите в кабинет")
        return value

    def set_cookie(response, token, seconds):
        response.set_cookie(COOKIE, token, max_age=seconds, path=PREFIX + "/", secure=settings.secure_cookie, httponly=True, samesite="lax")
        return response

    def csrf_check(request, current, fields):
        origin = request.headers.get("origin")
        fetch_site = request.headers.get('sec-fetch-site')
        if (origin is not None and origin != settings.origin) or fetch_site == 'cross-site':
            # Only categorical diagnostics. Never log header values, addresses,
            # cookies, form fields, credentials, OAuth codes or request queries.
            try:
                parsed_origin = urlsplit(origin or '')
                public_host = parsed_origin.hostname == urlsplit(settings.origin).hostname
                origin_scheme = parsed_origin.scheme
            except ValueError:
                public_host, origin_scheme = False, ''
            print(json.dumps({
                'event': 'request_source_rejected',
                'action': 'google' if request.url.path == PREFIX + '/google/connect' else 'login' if request.url.path == PREFIX + '/login' else 'other',
                'origin_present': origin is not None,
                'origin_matches': origin == settings.origin,
                'origin_null': origin == 'null',
                'origin_public_host': public_host,
                'origin_scheme': origin_scheme if origin_scheme in ('http', 'https') else 'other',
                'fetch_site': fetch_site if fetch_site in ('same-origin', 'same-site', 'cross-site', 'none') else 'other',
            }), flush=True)
            raise HTTPException(403, "Источник запроса не разрешён")
        supplied = fields.get("csrf", "")
        if not secrets.compare_digest(current["csrf"].encode(), supplied.encode()):
            raise HTTPException(403, "Обновите страницу и повторите действие")

    async def fields(request):
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Нужна текстовая форма")
        # No multipart parser and no application limit on news length.
        try:
            return {k: v[-1] for k, v in parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True).items()}
        except UnicodeError:
            raise HTTPException(400, "Не удалось прочитать форму") from None

    def page(request, template, current, **context):
        if template == 'login.html':
            context.setdefault('common_access', bool(site_credential().version))
        return templates.TemplateResponse(request=request, name=template, context={"session": current, **context})

    def job_view(job):
        delivery = store.delivery(job['id'])
        if delivery:
            return job | {'label': DELIVERY_STATUSES[delivery['status']],
                          'view_status': 'delivery_' + delivery['status']}, delivery
        return job | {'label': STATUSES[job['status']], 'view_status': job['status']}, None

    def history_view():
        return [job_view(job)[0] for job in store.history()]

    @app.get("/formats", include_in_schema=False)
    def slash():
        return RedirectResponse(PREFIX + "/", 308)

    @router.get("/")
    def home():
        return FileResponse(ROOT / "public/formats/index.html")

    @router.get("/privacy.html")
    def privacy():
        return FileResponse(ROOT / "public/formats/privacy.html")

    @router.get("/styles.css")
    def public_styles():
        return FileResponse(ROOT / "public/formats/styles.css", media_type="text/css")

    @router.get("/healthz")
    def health():
        with store.connection() as db:
            db.execute("SELECT 1 FROM jobs LIMIT 1")
        return {"status": "ok", "mode": "live" if settings.delivery_enabled else "writing" if settings.editorial_enabled else "demo"}

    @router.get('/google')
    def google_page(request: Request):
        current = session(request, True)
        return page(request, 'google.html', current, configured=google is not None,
                    token_saved=bool(google and google.token_file.is_file()),
                    outcome=request.query_params.get('outcome'))

    @router.post('/google/connect')
    async def google_connect(request: Request):
        current = session(request, True)
        csrf_check(request, current, await fields(request))
        if not google or not settings.secure_cookie:
            raise HTTPException(409, 'Подключение Google требует серверной настройки и HTTPS')
        try:
            url = await run_in_threadpool(google.begin, current['token_hash'])
        except Exception:
            raise HTTPException(503, 'Не удалось начать подключение Google') from None
        return RedirectResponse(url, 303)

    @router.get('/oauth/google/callback')
    async def google_callback(request: Request):
        current = session(request, True)
        params = request.query_params
        if not google or not settings.secure_cookie:
            raise HTTPException(409, 'Подключение Google не настроено')
        if any(len(params.getlist(key)) != 1 for key in ('state', 'code')) or params.get('error'):
            return RedirectResponse(PREFIX + '/google?outcome=failed', 303)
        try:
            await run_in_threadpool(google.exchange, params['state'], params['code'], current['token_hash'])
        except Exception:
            # Never return OAuth code, tokens, provider messages or client data.
            return RedirectResponse(PREFIX + '/google?outcome=failed', 303)
        return RedirectResponse(PREFIX + '/google?outcome=connected', 303)

    @router.get("/login")
    def login_page(request: Request):
        credential = site_credential()
        current = current_session(request, credential)
        if current and current["kind"] == "owner":
            return RedirectResponse(PREFIX + "/app", 303)
        token = None
        if not current:
            token, current = store.new_session("login", 15 * 60, credential_version=credential.version)
        response = page(request, "login.html", current)
        return set_cookie(response, token, 15 * 60) if token else response

    @router.post("/login")
    async def login(request: Request):
        credential = site_credential()
        current = session(request, credential=credential)
        data = await fields(request)
        csrf_check(request, current, data)
        ip = request.client.host if request.client else "unknown"
        if not store.reserve_login(ip, settings.login_window, settings.login_per_ip, settings.login_global):
            response = page(request, "login.html", current, error="Слишком много попыток. Повторите вход через 15 минут.")
            response.status_code = 429
            response.headers["Retry-After"] = str(settings.login_window)
            return response
        # Always verify the hash, even for an unknown username.
        def verify():
            if credential.version:
                return password_matches(data.get('password', ''), credential.password_hash)
            try:
                return hasher.verify(settings.password_hash, data.get("password", ""))
            except (VerificationError, InvalidHashError):
                return False
        password_ok = await run_in_threadpool(verify)
        username_ok = bool(credential.version) or secrets.compare_digest(data.get("username", "").encode(), settings.username.encode())
        if not (username_ok and password_ok):
            response = page(request, "login.html", current,
                            error="Неверный пароль" if credential.version else "Неверный логин или пароль")
            response.status_code = 401
            return response
        if site_credential() != credential:
            raise HTTPException(401, 'Доступ обновлен. Откройте страницу входа заново')
        token, _ = store.new_session("owner", settings.session_seconds, request.cookies.get(COOKIE),
                                     credential_version=credential.version)
        return set_cookie(RedirectResponse(PREFIX + "/app", 303), token, settings.session_seconds)

    @router.post("/logout")
    async def logout(request: Request):
        current = session(request, True)
        csrf_check(request, current, await fields(request))
        store.logout(request.cookies[COOKIE])
        response = RedirectResponse(PREFIX + "/login", 303)
        response.delete_cookie(COOKIE, path=PREFIX + "/", secure=settings.secure_cookie, httponly=True, samesite="lax")
        return response

    @router.get("/app")
    def workspace(request: Request):
        current = current_session(request)
        if not current or current["kind"] != "owner":
            return RedirectResponse(PREFIX + "/login", 303)
        return page(request, "workspace.html", current, jobs=history_view(), request_id=str(uuid.uuid4()))

    @router.get("/history")
    def history(request: Request):
        return page(request, "history.html", session(request, True), jobs=history_view())

    @router.post("/jobs")
    async def submit(request: Request):
        current = session(request, True)
        data = await fields(request)
        csrf_check(request, current, data)
        news = data.get("news", "")
        if not news.strip():
            raise HTTPException(422, "Вставьте текст новости")
        try:
            request_id = str(uuid.UUID(data.get("request_id", "")))
        except ValueError:
            raise HTTPException(422, "Обновите страницу: нет идентификатора запроса") from None
        try:
            job, _ = store.create_job(request_id, news)
        except ValueError:
            raise HTTPException(409, "Этот запрос уже принят с другим текстом. Откройте новую форму") from None
        return RedirectResponse(f"{PREFIX}/jobs/{job['id']}", 303)

    @router.get("/jobs/{job_id}")
    def job_page(request: Request, job_id: str):
        current = session(request, True)
        job = store.job(job_id)
        if not job:
            raise HTTPException(404, "Задание не найдено")
        job, delivery = job_view(job)
        result = json.loads(job["result"]) if job["result"] else None
        if delivery and delivery['status'] == 'done':
            result = json.loads(delivery['result']) | {'message': 'Проверенные материалы сохранены в частном документе Google.'}
        return page(request, "job.html", current, job=job, result=result, brief=store.brief(job_id),
                    texts=store.accepted_texts(job_id) if job['status'] == 'texts_ready' else {}, delivery=delivery)

    @router.post('/jobs/{job_id}/delivery')
    async def retry_delivery(request: Request, job_id: str):
        current = session(request, True)
        csrf_check(request, current, await fields(request))
        if not settings.delivery_enabled:
            raise HTTPException(409, 'Google-доставка не включена')
        if not store.queue_delivery(job_id):
            raise HTTPException(409, 'Для доставки нужен полный сохранённый проверенный набор')
        return RedirectResponse(f'{PREFIX}/jobs/{job_id}', 303)

    @router.get("/api/jobs/{job_id}")
    def job_status(request: Request, job_id: str):
        session(request, True)
        job = store.job(job_id)
        if not job:
            raise HTTPException(404, "Задание не найдено")
        job, _ = job_view(job)
        return JSONResponse({"id": job["id"], "status": job['view_status'], "label": job['label']})

    app.include_router(router)
    app.mount(PREFIX + "/static", StaticFiles(directory=ROOT / "formats/static"), name="static")
    return app
