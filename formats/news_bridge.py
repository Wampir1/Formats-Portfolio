"""Private News→Formats bridge; no browser credentials, source text or keys in replies."""
import hmac
import json
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError

from formats.formatting import EDITORIAL_TEMPLATE_KEY


class Run(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: StrictStr
    bold: StrictBool
    italic: StrictBool


class Paragraph(BaseModel):
    model_config = ConfigDict(extra='forbid')
    runs: list[Run]


class Payload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: StrictStr
    title: StrictStr
    paragraphs: list[Paragraph] = Field(min_length=1)


def failed(message, code=400, retryable=False):
    return JSONResponse({'status': 'failed', 'error': message, 'retryable': retryable}, status_code=code)


def authorize(request):
    path = os.getenv('FORMATS_NEWS_BRIDGE_KEY_FILE')
    try:
        key = Path(path).read_text('utf-8').strip() if path else ''
        if not key:
            raise ValueError
    except (OSError, ValueError, UnicodeError):
        return failed('Внутреннее подключение не настроено', 503)
    scheme, _, token = request.headers.get('authorization', '').partition(' ')
    valid = hmac.compare_digest(token.encode('utf-8'), key.encode('utf-8'))
    if scheme.lower() != 'bearer' or not valid:
        return failed('Внутренний доступ не разрешен', 401)
    return None


def canonical_id(value):
    return str(uuid.UUID(value))


def export_status(store, row):
    job = store.job(row['job_id'])
    delivery = store.delivery(row['job_id'])
    if job['status'] == 'failed':
        return {'status': 'failed', 'error': 'Не удалось подготовить материалы. Пожалуйста, попробуйте позднее', 'retryable': False}
    if delivery and delivery['status'] == 'done':
        result = json.loads(delivery['result'])
        return {'status': 'done', 'url': result['url']}
    if delivery and delivery['status'] == 'failed':
        return {'status': 'failed', 'error': 'Материалы сохранены, но документ Google не доставлен. Можно повторить доставку.', 'retryable': True}
    if job['status'] == 'queued':
        return {'status': 'queued'}
    if job['status'] == 'processing':
        return {'status': 'writing'}
    if job['status'] == 'texts_ready':
        return {'status': 'exporting'}
    return {'status': 'failed', 'error': 'Не удалось подготовить материалы', 'retryable': False}


def install(app, store, settings, google):
    router = APIRouter(prefix='/internal/news-exports')

    def ready():
        if not settings.delivery_enabled or google is None or not google.client_file.is_file() or not google.token_file.is_file():
            return False
        with store.connection() as db:
            rows = db.execute('SELECT key,file_id FROM google_files WHERE key IN (?,?)',
                              ('folder:v1', EDITORIAL_TEMPLATE_KEY)).fetchall()
        return {r['key'] for r in rows if r['file_id']} == {'folder:v1', EDITORIAL_TEMPLATE_KEY}

    @router.post('')
    async def create(request: Request):
        rejection = authorize(request)
        if rejection is not None:
            return rejection
        try:
            payload = Payload.model_validate(await request.json())
            request_id = canonical_id(payload.request_id)
            prefix = payload.model_dump(exclude={'request_id'})
            body = '\n\n'.join(''.join(run.text for run in p.runs) for p in payload.paragraphs)
            source = (payload.title + '\n\n' if payload.title else '') + body
            if not source.strip() or any(0xD800 <= ord(c) <= 0xDFFF or ord(c) < 32 and c not in '\n\t' for c in source):
                raise ValueError
        except (ValueError, TypeError, ValidationError, UnicodeError):
            return failed('Нужна готовая новость с корректным идентификатором и оформлением', 422)
        existing = store.news_export(request_id)
        if existing is None and not ready():
            return failed('Сначала подключите Google и подготовьте папку и шаблон Formats', 424)
        try:
            row, created = store.create_news_export(request_id, prefix, source)
        except ValueError:
            return failed('Этот запрос уже принят с другой новостью', 409)
        return JSONResponse(export_status(store, row), status_code=202 if created else 200)

    @router.get('/{request_id}')
    def status(request: Request, request_id: str):
        rejection = authorize(request)
        if rejection is not None:
            return rejection
        try:
            row = store.news_export(canonical_id(request_id))
        except (ValueError, TypeError):
            row = None
        if row is None:
            return failed('Такой экспорт не найден', 404)
        return export_status(store, row)

    @router.post('/{request_id}/retry')
    def retry(request: Request, request_id: str):
        rejection = authorize(request)
        if rejection is not None:
            return rejection
        try:
            row = store.news_export(canonical_id(request_id))
        except (ValueError, TypeError):
            row = None
        if row is None:
            return failed('Такой экспорт не найден', 404)
        current = export_status(store, row)
        if current['status'] != 'failed':
            return current
        if not current.get('retryable'):
            return failed('Повторяется только доставка готовых материалов', 409)
        if not ready():
            return failed('Сначала подключите Google и подготовьте папку и шаблон Formats', 424)
        if not store.queue_delivery(row['job_id']):
            return failed('Для доставки нужен полный сохраненный набор материалов', 409)
        return export_status(store, row)

    app.include_router(router)
