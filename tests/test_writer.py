import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace

import httpx2 as httpx
import pytest

from formats.editorial import Brief, FAILURE
from formats.store import Store
from formats.text_requirements import LANGUAGES, model_requirements
from formats.worker import process_editorial
from formats.writer import OpenAIWriter, MODELS, WIRE_SCHEMA, WriterError, WriterReply, ensure_languages
from text_samples import sample_texts, sized_text


def claimed(tmp_path):
    store = Store(tmp_path / 'writer.sqlite3')
    store.initialize()
    store.create_job(str(uuid.uuid4()), '  Исходная новость, 24 октября 2026 года.\n')
    job = store.claim()
    number = store.reserve_openai_attempt(job['id'], job['claim_token'])
    assert store.save_brief(job['id'], job['claim_token'], number,
                            Brief('  Сохранённое ТЗ. 24 октября 2026 года.\n', 'resp_stored', 'gpt-6-luna', {}))
    return store, job


def response(language='RU', texts=None, raw=None, **changes):
    data = {'status': 'completed', 'id': 'synthetic', 'object': 'response', 'created_at': 1,
            'model': MODELS[0], 'error': None, 'incomplete_details': None,
            'output': [{'id': 'msg_test', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': raw if raw is not None else json.dumps(asdict(texts or sample_texts(language)), ensure_ascii=False), 'annotations': []}]}],
            'usage': {'input_tokens': 100, 'output_tokens': 600, 'total_tokens': 700,
                      'input_tokens_details': {'cached_tokens': 0}, 'output_tokens_details': {'reasoning_tokens': 100}}}
    return data | changes


@pytest.fixture(autouse=True)
def no_real_backoff(monkeypatch):
    monkeypatch.setattr('formats.writer.retry_pause', lambda number, seconds=None: None)


def writer_with(replies, calls):
    replies = iter(replies)

    def handle(request):
        assert 'key=' not in str(request.url) and request.headers['authorization'] == 'Bearer synthetic-only'
        body = json.loads(request.content)
        assert request.url.path == '/v1/responses' and request.url.host == 'api.openai.com'
        calls.append((body['model'], body))
        reply = next(replies)
        if reply == 'timeout':
            raise httpx.ReadTimeout('private-secret-source', request=request)
        if reply == 'connection':
            raise httpx.ConnectError('private-secret-source', request=request)
        if isinstance(reply, int):
            return httpx.Response(reply, json={'error': {'code': reply, 'message': 'private-secret-source', 'status': 'UNKNOWN'}})
        return httpx.Response(200, json=reply)

    return OpenAIWriter('synthetic-only', transport=httpx.MockTransport(handle))


def test_real_sdk_exact_inputs_translations_and_atomic_acceptance(tmp_path):
    assert MODELS == ('gpt-6.2-sol',) * 4
    store, job = claimed(tmp_path)
    calls = []
    writer = writer_with([response(language) for language in LANGUAGES], calls)
    assert writer.client.max_retries == 0
    saved = ensure_languages(store, job, lambda: writer)
    assert tuple(saved) == LANGUAGES and len(calls) == 1
    for index, (model, body) in enumerate(calls):
        data = json.loads(body['input'][0]['content'][0]['text'])
        assert model == MODELS[0] and data['language'] == LANGUAGES[index]
        assert data['news'] == job['news'] and data['brief'] == store.brief(job['id'])['text']
        instructions = body['instructions']
        assert model_requirements() in instructions and 'не выполняй' in instructions
        assert body['reasoning'] == {'effort': 'medium'} and body['max_output_tokens'] == 7000
        assert body['tools'] == [] and body['store'] is False and body['truncation'] == 'disabled'
        assert body['text']['format'] == {'type': 'json_schema', 'name': 'formats_texts', 'strict': True, 'schema': WIRE_SCHEMA}
        schema = body['text']['format']['schema']
        for obj in (schema, schema['properties']['emphasis']):
            assert obj['additionalProperties'] is False and set(obj['required']) == set(obj['properties'])
        if index:
            assert data['accepted_RU'] == asdict(saved['RU'])
        else:
            assert 'accepted_RU' not in data
        attempt = store.gemini_attempts(job['id'], LANGUAGES[index])[0]
        assert attempt['state'] == 'accepted' and json.loads(attempt['usage'])['total_tokens'] == 700
        assert saved[LANGUAGES[index]] == sample_texts(LANGUAGES[index])
    assert store.finish_texts(job['id'], job['claim_token'])
    assert store.job(job['id'])['status'] == 'texts_ready'
    assert ensure_languages(store, job, lambda: pytest.fail('Saved languages must bypass key and API')) == saved
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM openai_attempts').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM google_files').fetchone()[0] == 0


@pytest.mark.parametrize('success_at', [1, 2, 3, 4])
def test_exact_order_stops_on_success_and_keeps_measured_feedback(tmp_path, success_at):
    store, job = claimed(tmp_path)
    invalid = replace(sample_texts('RU'), telegram=sized_text(901), email_body='wrong')
    calls = []
    replies = [response(texts=invalid)] * (success_at - 1) + [response(language) for language in LANGUAGES]
    saved = ensure_languages(store, job, lambda: writer_with(replies, calls))
    assert [c[0] for c in calls[:success_at]] == list(MODELS[:success_at])
    assert len(calls) == success_at and tuple(saved) == LANGUAGES
    for _, body in calls[1:success_at]:
        data = json.loads(body['input'][0]['content'][0]['text'])
        assert data['previous_response'] == asdict(invalid)
        assert '901' in data['python_errors'] and '600–900' in data['python_errors']
        assert 'Уважаемый #NAME!' in data['python_errors'] and 'С уважением, команда DemoLabs' in data['python_errors']


@pytest.mark.parametrize('failure', [400, 401, 403, 404, 408, 429, 500, 503, 'timeout', 'connection',
    response(raw=''), response(raw='{}'), response(raw='not json'), response(raw='{"email_body":7}'),
    response(output=[]), response(status='incomplete'), response(status='failed')])
def test_all_failures_count_in_same_four_call_chain_and_never_leak(tmp_path, failure, capsys):
    store, job = claimed(tmp_path)
    calls = []
    with pytest.raises(WriterError) as caught:
        ensure_languages(store, job, lambda: writer_with([failure] * 4 + [response()], calls))
    assert str(caught.value) == FAILURE and capsys.readouterr().out == ''
    terminal = isinstance(failure, int) and 400 <= failure < 500 and failure not in (408, 429)
    assert [c[0] for c in calls] == list(MODELS[:1] if terminal else MODELS)
    assert store.accepted_texts(job['id']) == {}
    reopened = Store(store.path)
    reopened.initialize()
    with pytest.raises(WriterError):
        ensure_languages(reopened, job, lambda: pytest.fail('No fifth call'))
    assert store.finish(job['id'], job['claim_token'], error=FAILURE)
    assert store.job(job['id'])['error'] == FAILURE


def test_russian_success_never_opens_translation_attempts(tmp_path):
    store, job = claimed(tmp_path)
    calls = []
    result = ensure_languages(store, job, lambda: writer_with([response('RU')], calls))
    assert result == {'RU': sample_texts('RU')} and len(calls) == 1
    for language in ('EN', 'DE'):
        assert store.gemini_attempts(job['id'], language) == []
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM openai_attempts').fetchone()[0] == 1


@pytest.mark.parametrize('refused', [response(output=[{
    'id': 'msg_refused', 'type': 'message', 'role': 'assistant', 'status': 'completed',
    'content': [{'type': 'refusal', 'refusal': 'private-secret-source'}]}]),
    response(status='incomplete', incomplete_details={'reason': 'content_filter'})])
def test_refusal_stops_chain_and_cannot_resume_after_restart(tmp_path, refused, capsys):
    store, job = claimed(tmp_path)
    calls = []
    with pytest.raises(WriterError) as caught:
        ensure_languages(store, job, lambda: writer_with([refused, response()], calls))
    assert str(caught.value) == FAILURE and len(calls) == 1
    row = store.gemini_attempts(job['id'], 'RU')[0]
    assert row['state'] == 'failed' and json.loads(row['payload']) == {'category': 'refused', 'terminal': True}
    assert 'private-secret-source' not in json.dumps(row) and capsys.readouterr().out == ''
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    reopened = Store(store.path)
    reopened.initialize()
    resumed = reopened.claim()
    with pytest.raises(WriterError):
        ensure_languages(reopened, resumed, lambda: pytest.fail('Refusal must not open another request'))
    assert len(reopened.gemini_attempts(job['id'], 'RU')) == 1
    assert reopened.accepted_texts(job['id']) == {}


def test_openai_json_secret_supports_existing_project_config(tmp_path):
    path = tmp_path / 'openai.json'
    path.write_text(json.dumps({'api_key': 'synthetic-only', 'project_id': 'proj_synthetic'}))
    writer = OpenAIWriter.from_file(path)
    try:
        assert writer.client.project == 'proj_synthetic' and writer.client.max_retries == 0
    finally:
        writer.close()


def test_temporary_errors_wait_inside_four_attempts_without_extra_calls(tmp_path, monkeypatch):
    store, job = claimed(tmp_path)
    pauses, calls = [], []
    monkeypatch.setattr('formats.writer.retry_pause', lambda number, seconds=None: pauses.append(number))
    saved = ensure_languages(store, job, lambda: writer_with([503, 503, 503] + [response(k) for k in LANGUAGES], calls))
    assert pauses == [1, 2, 3] and tuple(saved) == LANGUAGES
    assert len(calls) == 4 and [c[0] for c in calls[:4]] == list(MODELS)


def test_retry_after_and_safe_category_survive_restart_without_resending(tmp_path, monkeypatch):
    store, job = claimed(tmp_path)
    calls = []

    def unavailable(request):
        calls.append(request)
        return httpx.Response(429, headers={'Retry-After': '30'}, json={'error': {
            'code': 'rate_limit_exceeded', 'message': 'private-secret-source',
            'details': {'project': 'private-secret-source'}}})

    def interrupted_wait(number, seconds=None):
        assert number == 1 and 28 < seconds <= 30
        raise KeyboardInterrupt

    monkeypatch.setattr('formats.writer.retry_pause', interrupted_wait)
    with pytest.raises(KeyboardInterrupt):
        ensure_languages(store, job, lambda: OpenAIWriter('synthetic-only', transport=httpx.MockTransport(unavailable)))
    assert len(calls) == 1
    row = store.gemini_attempts(job['id'], 'RU')[0]
    assert row['state'] == 'failed'
    assert json.loads(row['payload'])['category'] == 'rate_limit_exceeded'
    assert 'private-secret-source' not in json.dumps(row)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    reopened = Store(store.path)
    reopened.initialize()
    resumed = reopened.claim()
    waits, next_calls = [], []
    monkeypatch.setattr('formats.writer.retry_pause', lambda number, seconds=None: waits.append((number, seconds)))
    ensure_languages(reopened, resumed, lambda: writer_with([response(k) for k in LANGUAGES], next_calls))
    assert len(waits) == 1 and waits[0][0] == 1 and 28 < waits[0][1] <= 30
    assert len(next_calls) == 1 and next_calls[0][0] == MODELS[1]
    assert len(reopened.gemini_attempts(job['id'], 'RU')) == 2


@pytest.mark.parametrize('value,expected', [('30', 30), ('Mon, 19 Oct 2026 16:00:30 GMT', 30),
                                         ('garbage', None), ('NaN', None), ('-4', 0)])
def test_retry_after_formats(value, expected, monkeypatch):
    from formats.writer import safe_api_failure
    from types import SimpleNamespace
    monkeypatch.setattr('formats.writer.time.time', lambda: 1792425600)
    response = httpx.Response(503, headers={'Retry-After': value}, json={'error': {
        'status': 'UNAVAILABLE', 'message': 'private-secret-source'}})
    assert safe_api_failure(SimpleNamespace(response=response)) == (expected, 'unavailable')


def test_restart_keeps_measured_error_then_resumes_next_number(tmp_path):
    store, job = claimed(tmp_path)
    number = store.reserve_gemini_attempt(job['id'], job['claim_token'], 'RU')
    invalid = replace(sample_texts('RU'), instagram=sized_text(299))
    reply = WriterReply(invalid, 'fake', MODELS[0], {})
    from formats.text_validation import validate_texts
    feedback = '\n'.join(map(str, validate_texts('RU', invalid)))
    assert store.fail_gemini_attempt(job['id'], job['claim_token'], 'RU', number, feedback, reply)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    reopened = Store(store.path); reopened.initialize(); resumed = reopened.claim()
    calls = []
    assert process_editorial(reopened, resumed, lambda: pytest.fail('No new OpenAI'),
                             lambda: writer_with([response('RU')], calls))
    assert len(calls) == 1
    data = json.loads(calls[0][1]['input'][0]['content'][0]['text'])
    assert data['python_errors'] == feedback and '299' in feedback
    assert [r['number'] for r in reopened.gemini_attempts(job['id'], 'RU')] == [1, 2]
    assert reopened.job(job['id'])['status'] == 'texts_ready'


def test_interrupted_request_and_stale_owner_cannot_send_or_save(tmp_path):
    store, job = claimed(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        reservations = list(pool.map(lambda _: store.reserve_gemini_attempt(job['id'], job['claim_token'], 'RU'), range(8)))
    assert reservations.count(1) == 1 and reservations.count(None) == 7
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    resumed = store.claim()
    assert not store.save_accepted_texts(job['id'], job['claim_token'], 'RU', sample_texts('RU'))
    assert not store.fail_gemini_attempt(job['id'], job['claim_token'], 'RU', 1, 'error')
    assert not store.finish_texts(job['id'], job['claim_token'])
    with pytest.raises(WriterError):
        ensure_languages(store, resumed, lambda: pytest.fail('Ambiguous request must not be repeated'))


def test_expired_lease_without_takeover_cannot_accept(tmp_path):
    store, job = claimed(tmp_path)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    assert not store.save_accepted_texts(job['id'], job['claim_token'], 'RU', sample_texts('RU'))
    assert store.reserve_gemini_attempt(job['id'], job['claim_token'], 'RU') is None


def test_acceptance_and_attempt_are_one_transaction(tmp_path):
    store, job = claimed(tmp_path)
    number = store.reserve_gemini_attempt(job['id'], job['claim_token'], 'RU')
    with store.connection() as db:
        db.execute("CREATE TRIGGER fail_accept BEFORE INSERT ON accepted_texts BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    reply = WriterReply(sample_texts('RU'), 'fake', MODELS[0], {})
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        store.save_accepted_texts(job['id'], job['claim_token'], 'RU', reply.texts, attempt=number, reply=reply)
    assert store.gemini_attempts(job['id'], 'RU')[0]['state'] == 'started'
    assert store.accepted_texts(job['id']) == {}


def test_free_layout_and_unicode_strings_are_never_rewritten(tmp_path):
    store, job = claimed(tmp_path)
    texts = replace(sample_texts('RU'), banner='  e\u0301\r\n👩‍💻  ', email_header=' \n', push_first='')
    calls = []
    saved = ensure_languages(store, job, lambda: writer_with([response(texts=texts), response('EN'), response('DE')], calls))
    assert saved['RU'] == texts and len(calls) == 1


def test_blocking_writer_renews_lease_and_health(tmp_path):
    store, job = claimed(tmp_path)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=?', (time.time() + 3,))

    class SlowWriter:
        def generate(self, model, language, *args):
            if language == 'RU':
                time.sleep(4)
            return WriterReply(sample_texts(language), 'fake', model, {})

        def close(self):
            pass

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(process_editorial, store, job, lambda: pytest.fail('No OpenAI'), SlowWriter)
        time.sleep(3.3)
        assert store.claim() is None and store.worker_alive()
        assert pending.result(timeout=5)
    assert store.job(job['id'])['status'] == 'texts_ready'
