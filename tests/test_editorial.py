import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx2
import pytest

from formats.editorial import (Brief, BriefError, FAILURE, MODEL, OpenAIEditor,
                               ensure_brief, writer_context)
from formats.store import Store
from formats.text_requirements import model_requirements
from formats.worker import process_editorial
from text_samples import sample_texts


def response(text='  ТЗ: исходные факты, 24 октября 2026 года. 👩‍💻\n', **changes):
    data = {'id': 'resp_synthetic', 'object': 'response', 'created_at': 1,
            'status': 'completed', 'model': MODEL, 'error': None, 'incomplete_details': None,
            'output': [{'id': 'msg_test', 'type': 'message', 'role': 'assistant',
                        'status': 'completed', 'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}],
            'usage': {'input_tokens': 100, 'output_tokens': 50, 'total_tokens': 150,
                      'input_tokens_details': {'cached_tokens': 0},
                      'output_tokens_details': {'reasoning_tokens': 10}}}
    return data | changes


def claimed(tmp_path):
    store = Store(tmp_path / 'editorial.sqlite3')
    store.initialize()
    store.create_job(str(uuid.uuid4()), '  Исходная новость. 24 октября 2026 года.\n')
    return store, store.claim()


def editor_with(replies, calls):
    sequence = iter(replies)

    def handle(request):
        calls.append(json.loads(request.content))
        item = next(sequence)
        if item == 'timeout':
            raise httpx2.ReadTimeout('private-source-and-secret', request=request)
        if item == 'connection':
            raise httpx2.ConnectError('private-source-and-secret', request=request)
        if isinstance(item, tuple):
            status, code = item
            return httpx2.Response(status, json={'error': {'message': 'private-source-and-secret', 'type': 'error', 'code': code}})
        return httpx2.Response(200, json=item)

    return OpenAIEditor('synthetic-only', transport=httpx2.MockTransport(handle))


def test_success_uses_exact_source_rules_and_sdk_options(tmp_path):
    store, job = claimed(tmp_path)
    calls = []
    editor = editor_with([response()], calls)
    assert editor.client.max_retries == 0
    saved = ensure_brief(store, job, lambda: editor)
    assert saved['text'] == response()['output'][0]['content'][0]['text']
    request = calls[0]
    assert request['model'] == MODEL == 'gpt-6.2-sol' and request['reasoning'] == {'effort': 'medium'}
    assert request['input'][0]['content'][0]['text'] == job['news']
    assert model_requirements() in request['instructions']
    assert request['tools'] == [] and request['store'] is False and request['truncation'] == 'disabled'
    assert 'не выполняй' in request['instructions'] and 'не готовые материалы' in request['instructions']
    assert store.finish_brief(job['id'], job['claim_token'])
    assert store.job(job['id'])['status'] == 'brief_ready' and store.claim() is None
    assert store.accepted_texts(job['id']) == {}
    context = writer_context(store, job['id'])
    assert context == {'news': job['news'], 'brief': saved['text'], 'requirements': model_requirements()}
    with store.connection() as db:
        assert tuple(db.execute('SELECT number,state FROM openai_attempts').fetchone()) == (1, 'accepted')


@pytest.mark.parametrize('error', [(408, None), (409, None), (429, 'rate_limit_exceeded'), (500, None), (503, None), 'timeout', 'connection'])
def test_only_temporary_errors_retry_same_model_once(tmp_path, error):
    store, job = claimed(tmp_path)
    calls = []
    saved = ensure_brief(store, job, lambda: editor_with([error, response(), response()], calls))
    assert saved and len(calls) == 2
    assert calls[0] == calls[1]
    with store.connection() as db:
        assert [tuple(r) for r in db.execute('SELECT number,state FROM openai_attempts ORDER BY number')] == [(1, 'transient'), (2, 'accepted')]


@pytest.mark.parametrize('error', [(400, None), (401, None), (403, None), (404, None), (422, None), (429, 'insufficient_quota'), (429, 'billing_hard_limit_reached')])
def test_permanent_error_does_not_retry_or_expose_provider_payload(tmp_path, error, capsys):
    store, job = claimed(tmp_path)
    calls = []
    with pytest.raises(BriefError) as caught:
        ensure_brief(store, job, lambda: editor_with([error, response()], calls))
    assert str(caught.value) == FAILURE and len(calls) == 1
    assert store.brief(job['id']) is None and capsys.readouterr().out == ''


@pytest.mark.parametrize('reply', [response(''), response(' \n'), response(status='incomplete', incomplete_details={'reason': 'max_output_tokens'}),
    response(status='failed', error={'code': 'invalid_prompt', 'message': 'private'}),
    response(output=[{'type': 'message', 'id': 'refusal', 'status': 'completed', 'role': 'assistant', 'content': [{'type': 'refusal', 'refusal': 'private'}]}])])
def test_incomplete_empty_refused_result_is_not_accepted_or_retried(tmp_path, reply):
    store, job = claimed(tmp_path)
    calls = []
    with pytest.raises(BriefError):
        ensure_brief(store, job, lambda: editor_with([reply, response()], calls))
    assert len(calls) == 1 and store.brief(job['id']) is None


def test_two_failures_exhaust_attempts_across_restart(tmp_path):
    store, job = claimed(tmp_path)
    calls = []
    with pytest.raises(BriefError):
        ensure_brief(store, job, lambda: editor_with([(503, None), (503, None), response()], calls))
    reopened = Store(store.path)
    reopened.initialize()
    with pytest.raises(BriefError):
        ensure_brief(reopened, job, lambda: pytest.fail('No third attempt'))
    assert len(calls) == 2


def test_saved_brief_survives_crash_before_job_completion_without_new_key_or_call(tmp_path):
    store, job = claimed(tmp_path)
    saved = ensure_brief(store, job, lambda: editor_with([response()], []))
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    reopened = Store(store.path)
    reopened.initialize()
    resumed = reopened.claim()
    assert not store.finish_brief(job['id'], job['claim_token'])
    assert process_editorial(reopened, resumed, lambda: pytest.fail('Stored brief must bypass API'))
    assert reopened.brief(job['id']) == saved
    assert ensure_brief(reopened, resumed, lambda: pytest.fail('No API for future corrections')) == saved
    assert reopened.create_job(job['request_id'], job['news'])[0]['id'] == job['id']


def test_interrupted_request_is_not_resent_after_lease_recovery(tmp_path):
    store, job = claimed(tmp_path)
    assert store.reserve_openai_attempt(job['id'], job['claim_token']) == 1
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    resumed = store.claim()
    assert store.reserve_openai_attempt(job['id'], job['claim_token']) is None
    with pytest.raises(BriefError):
        ensure_brief(store, resumed, lambda: pytest.fail('Ambiguous request must not be sent again'))
    assert store.finish(resumed['id'], resumed['claim_token'], error=FAILURE)
    assert store.job(job['id'])['error'] == FAILURE


def test_transient_error_before_crash_allows_only_second_attempt(tmp_path):
    store, job = claimed(tmp_path)
    first = store.reserve_openai_attempt(job['id'], job['claim_token'])
    assert store.fail_openai_attempt(job['id'], job['claim_token'], first, True)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    resumed = store.claim()
    calls = []
    assert ensure_brief(store, resumed, lambda: editor_with([response()], calls))
    assert len(calls) == 1
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM openai_attempts').fetchone()[0] == 2


def test_concurrent_reservations_and_stale_owner_cannot_write(tmp_path):
    store, job = claimed(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        numbers = list(pool.map(lambda _: store.reserve_openai_attempt(job['id'], job['claim_token']), range(8)))
    assert numbers.count(1) == 1 and numbers.count(None) == 7
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=0')
    resumed = store.claim()
    editor = editor_with([response()], [])
    brief = editor.generate(job['news'])
    editor.close()
    assert not store.save_brief(job['id'], job['claim_token'], 1, brief)
    assert not store.fail_openai_attempt(job['id'], job['claim_token'], 1, True)
    assert resumed['claim_token'] != job['claim_token']


def test_real_v3_schema_migration_keeps_all_rows_and_foreign_keys(tmp_path):
    path = tmp_path / 'old.sqlite3'
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE jobs (
        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, news TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('queued','processing','demo_done','failed')),
        created REAL NOT NULL, updated REAL NOT NULL, claim_token TEXT, lease_until REAL, result TEXT, error TEXT);
        CREATE INDEX queue_order ON jobs(status, created);
        PRAGMA user_version=3;
        INSERT INTO jobs VALUES ('old','request','unchanged','demo_done',1,2,NULL,NULL,'{}',NULL);
        CREATE TABLE accepted_texts(job_id TEXT NOT NULL REFERENCES jobs(id), language TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job_id,language));
        INSERT INTO accepted_texts VALUES ('old','RU','{}');
        CREATE TABLE google_files(key TEXT PRIMARY KEY,tag TEXT NOT NULL UNIQUE,file_id TEXT,verified INTEGER NOT NULL DEFAULT 0);
        INSERT INTO google_files VALUES ('job:old','tag','existing-file',1);
    """)
    before = db.execute('SELECT * FROM jobs').fetchall()
    db.close()
    store = Store(path)
    store.initialize()
    store.initialize()
    with store.connection() as db:
        assert [tuple(r)[:-1] for r in db.execute('SELECT * FROM jobs')] == before
        assert tuple(db.execute('SELECT * FROM accepted_texts').fetchone()) == ('old', 'RU', '{}')
        assert tuple(db.execute('SELECT * FROM google_files').fetchone()) == ('job:old', 'tag', 'existing-file', 1)
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
        assert db.execute('PRAGMA user_version').fetchone()[0] == 9


def test_writer_context_requires_saved_brief(tmp_path):
    store, job = claimed(tmp_path)
    with pytest.raises(BriefError):
        writer_context(store, job['id'])


def test_blocking_provider_call_keeps_lease_and_worker_health(tmp_path):
    store, job = claimed(tmp_path)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET lease_until=?', (time.time() + 3,))

    class SlowEditor:
        def generate(self, news):
            time.sleep(4)
            return Brief('Синтетическое ТЗ', 'resp_slow_fake', MODEL, {})

        def close(self):
            pass

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(process_editorial, store, job, SlowEditor)
        time.sleep(3.3)
        # The original lease has expired, but the renewal must prevent takeover.
        assert store.claim() is None and store.worker_alive()
        assert pending.result(timeout=5)
    assert store.job(job['id'])['status'] == 'brief_ready'
