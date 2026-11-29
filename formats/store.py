import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from formats.text_requirements import LANGUAGES, LEGACY_LANGUAGES
from formats.text_validation import LanguageTexts, accept_texts


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('login','owner')),
                    expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS login_attempts (
                    ip_hash TEXT NOT NULL, created REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS login_time ON login_attempts(created);
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                    news TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','processing','demo_done','brief_ready','texts_ready','failed')),
                    created REAL NOT NULL, updated REAL NOT NULL,
                    claim_token TEXT, lease_until REAL, result TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS queue_order ON jobs(status, created);
                CREATE TABLE IF NOT EXISTS worker_health (
                    id INTEGER PRIMARY KEY CHECK(id=1), heartbeat REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS accepted_texts (
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    language TEXT NOT NULL CHECK(language IN ('RU','EN','DE')),
                    payload TEXT NOT NULL,
                    PRIMARY KEY(job_id, language)
                );
                CREATE TABLE IF NOT EXISTS google_states (
                    state_hash TEXT PRIMARY KEY, session_hash TEXT NOT NULL,
                    verifier TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS google_files (
                    key TEXT PRIMARY KEY, tag TEXT NOT NULL UNIQUE,
                    file_id TEXT, verified INTEGER NOT NULL DEFAULT 0
                );
            """)
            # SQLite cannot extend a CHECK in place. Preserve every existing
            # column and child row when upgrading the stage 3–5 jobs table.
            schema = db.execute("SELECT sql FROM sqlite_master WHERE name='jobs'").fetchone()[0]
            if "'texts_ready'" not in schema:
                db.execute("PRAGMA foreign_keys=OFF")
                try:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE jobs_v5 (
                        id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
                        news TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN ('queued','processing','demo_done','brief_ready','texts_ready','failed')),
                        created REAL NOT NULL, updated REAL NOT NULL,
                        claim_token TEXT, lease_until REAL, result TEXT, error TEXT)""")
                    db.execute("INSERT INTO jobs_v5 SELECT * FROM jobs")
                    db.execute("DROP TABLE jobs")
                    db.execute("ALTER TABLE jobs_v5 RENAME TO jobs")
                    db.execute("CREATE INDEX queue_order ON jobs(status, created)")
                    if db.execute("PRAGMA foreign_key_check").fetchone():
                        raise RuntimeError("Ошибка связей при обновлении базы")
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
                finally:
                    db.execute("PRAGMA foreign_keys=ON")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS editorial_briefs (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    text TEXT NOT NULL, response_id TEXT NOT NULL,
                    model TEXT NOT NULL, usage TEXT NOT NULL, created REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS openai_attempts (
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    number INTEGER NOT NULL CHECK(number IN (1,2)),
                    state TEXT NOT NULL CHECK(state IN ('started','transient','failed','accepted')),
                    PRIMARY KEY(job_id, number)
                );
                CREATE TABLE IF NOT EXISTS gemini_attempts (
                    job_id TEXT NOT NULL REFERENCES jobs(id),
                    language TEXT NOT NULL CHECK(language IN ('RU','EN','DE')),
                    number INTEGER NOT NULL CHECK(number BETWEEN 1 AND 4),
                    state TEXT NOT NULL CHECK(state IN ('started','failed','invalid','accepted')),
                    payload TEXT, feedback TEXT NOT NULL DEFAULT '',
                    response_id TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                    usage TEXT NOT NULL DEFAULT '{}',
                    PRIMARY KEY(job_id, language, number)
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
                    status TEXT NOT NULL CHECK(status IN ('queued','processing','done','failed')),
                    updated REAL NOT NULL,
                    claim_token TEXT, lease_until REAL, result TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS service_health (
                    name TEXT PRIMARY KEY, heartbeat REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS news_exports (
                    request_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(id),
                    prefix TEXT NOT NULL
                );
            """)
            # Web and both workers may start together: serialize the profile migration.
            db.execute('BEGIN IMMEDIATE')
            try:
                if 'content_version' not in {r[1] for r in db.execute('PRAGMA table_info(jobs)')}:
                    db.execute('ALTER TABLE jobs ADD COLUMN content_version INTEGER NOT NULL DEFAULT 1')
                if 'credential_version' not in {r[1] for r in db.execute('PRAGMA table_info(sessions)')}:
                    db.execute("ALTER TABLE sessions ADD COLUMN credential_version TEXT NOT NULL DEFAULT ''")
                db.execute('PRAGMA user_version=9')
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def new_session(self, kind, seconds, previous=None, *, credential_version=''):
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        now = time.time()
        with self.connection(True) as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            if previous:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(previous),))
            db.execute("INSERT INTO sessions(token_hash,csrf,kind,expires,credential_version) VALUES (?,?,?,?,?)",
                       (digest(token), csrf, kind, now + seconds, credential_version))
        return token, {"csrf": csrf, "kind": kind, "expires": now + seconds,
                       "credential_version": credential_version}

    def session(self, token):
        if not token:
            return None
        with self.connection() as db:
            row = db.execute("SELECT * FROM sessions WHERE token_hash=? AND expires>?", (digest(token), time.time())).fetchone()
        return dict(row) if row else None

    def logout(self, token):
        with self.connection(True) as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (digest(token),))

    def reserve_login(self, ip, window, per_ip, global_limit):
        now = time.time()
        with self.connection(True) as db:
            db.execute("DELETE FROM login_attempts WHERE created <= ?", (now - window,))
            total = db.execute("SELECT count(*) FROM login_attempts").fetchone()[0]
            local = db.execute("SELECT count(*) FROM login_attempts WHERE ip_hash=?", (digest(ip),)).fetchone()[0]
            if total >= global_limit or local >= per_ip:
                return False
            # Reserve before password verification so concurrent requests count too.
            db.execute("INSERT INTO login_attempts VALUES (?,?)", (digest(ip), now))
        return True

    def create_job(self, request_id, news, *, content_version=3):
        now = time.time()
        with self.connection(True) as db:
            existing = db.execute("SELECT * FROM jobs WHERE request_id=?", (request_id,)).fetchone()
            if existing:
                if existing["news"] != news:
                    raise ValueError("Этот идентификатор уже использован для другой новости")
                return dict(existing), False
            job_id = str(uuid.uuid4())
            db.execute("INSERT INTO jobs(id,request_id,news,status,created,updated,content_version) VALUES (?,?,?,'queued',?,?,?)", (job_id, request_id, news, now, now, content_version))
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row), True

    def history(self):
        with self.connection() as db:
            # No raw news in the history listing; the complete text remains stored.
            return [dict(r) for r in db.execute("SELECT id,status,created,updated FROM jobs ORDER BY created DESC")]

    def create_news_export(self, request_id, prefix, news):
        """Reserve the bridge ID, immutable rich prefix and normal job atomically."""
        canonical = json.dumps(prefix, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        with self.connection(True) as db:
            row = db.execute('SELECT * FROM news_exports WHERE request_id=?', (request_id,)).fetchone()
            if row:
                if row['prefix'] != canonical:
                    raise ValueError('Bridge request already has another payload')
                return dict(row), False
            job_id = str(uuid.uuid4())
            now = time.time()
            db.execute("INSERT INTO jobs(id,request_id,news,status,created,updated,content_version) VALUES (?,?,?,'queued',?,?,3)",
                       (job_id, 'news-export:' + request_id, news, now, now))
            db.execute('INSERT INTO news_exports VALUES (?,?,?)', (request_id, job_id, canonical))
        return {'request_id': request_id, 'job_id': job_id, 'prefix': canonical}, True

    def news_export(self, request_id):
        with self.connection() as db:
            row = db.execute('SELECT * FROM news_exports WHERE request_id=?', (request_id,)).fetchone()
        return dict(row) if row else None

    def news_prefix(self, job_id):
        with self.connection() as db:
            row = db.execute('SELECT prefix FROM news_exports WHERE job_id=?', (job_id,)).fetchone()
        return json.loads(row['prefix']) if row else None

    def job(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def claim(self, lease_seconds=30):
        now = time.time()
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM jobs WHERE status='queued' OR (status='processing' AND lease_until<=?) ORDER BY created LIMIT 1", (now,)).fetchone()
            if not row:
                return None
            token = secrets.token_urlsafe(32)
            db.execute("UPDATE jobs SET status='processing',updated=?,claim_token=?,lease_until=? WHERE id=?", (now, token, now + lease_seconds, row["id"]))
        return dict(row) | {"claim_token": token, "status": "processing"}

    def renew(self, job_id, token, lease_seconds=30):
        with self.connection(True) as db:
            return db.execute("UPDATE jobs SET lease_until=?,updated=? WHERE id=? AND claim_token=? AND status='processing'", (time.time() + lease_seconds, time.time(), job_id, token)).rowcount == 1

    def finish(self, job_id, token, result=None, error=None):
        with self.connection(True) as db:
            return db.execute("UPDATE jobs SET status=?,result=?,error=?,updated=?,claim_token=NULL,lease_until=NULL WHERE id=? AND claim_token=? AND status='processing'", ("failed" if error else "demo_done", json.dumps(result, ensure_ascii=False) if result else None, error, time.time(), job_id, token)).rowcount == 1

    def heartbeat(self):
        with self.connection(True) as db:
            db.execute("INSERT INTO worker_health VALUES (1,?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat", (time.time(),))

    def worker_alive(self):
        with self.connection() as db:
            row = db.execute("SELECT heartbeat FROM worker_health WHERE id=1").fetchone()
        return bool(row and row[0] > time.time() - 15)

    def brief(self, job_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM editorial_briefs WHERE job_id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _owns(db, job_id, token):
        return bool(db.execute("SELECT 1 FROM jobs WHERE id=? AND claim_token=? AND status='processing' AND lease_until>?",
                               (job_id, token, time.time())).fetchone())

    def reserve_openai_attempt(self, job_id, token):
        """Reserve before I/O. A lost response never silently starts a new call."""
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return None
            if db.execute("SELECT 1 FROM editorial_briefs WHERE job_id=?", (job_id,)).fetchone():
                return None
            last = db.execute("SELECT number,state FROM openai_attempts WHERE job_id=? ORDER BY number DESC LIMIT 1", (job_id,)).fetchone()
            if last and (last['number'] == 2 or last['state'] != 'transient'):
                return None
            number = last['number'] + 1 if last else 1
            db.execute("INSERT INTO openai_attempts VALUES (?,?,'started')", (job_id, number))
        return number

    def fail_openai_attempt(self, job_id, token, number, transient):
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            return db.execute("UPDATE openai_attempts SET state=? WHERE job_id=? AND number=? AND state='started'",
                              ('transient' if transient else 'failed', job_id, number)).rowcount == 1

    def save_brief(self, job_id, token, number, brief):
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            existing = db.execute("SELECT text FROM editorial_briefs WHERE job_id=?", (job_id,)).fetchone()
            if existing:
                if existing['text'] != brief.text:
                    raise ValueError("ТЗ уже сохранено")
                return True
            updated = db.execute("UPDATE openai_attempts SET state='accepted' WHERE job_id=? AND number=? AND state='started'",
                                 (job_id, number)).rowcount
            if not updated:
                return False
            db.execute("INSERT INTO editorial_briefs VALUES (?,?,?,?,?,?)",
                       (job_id, brief.text, brief.response_id, brief.model, json.dumps(brief.usage), time.time()))
        return True

    def finish_brief(self, job_id, token):
        result = {"stage": 6, "message": "Редакционное ТЗ OpenAI сохранено. Написание материалов и переводы ещё не подключены. Документ по этой новости пока не создаётся."}
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            return db.execute("""UPDATE jobs SET status='brief_ready',result=?,error=NULL,
                updated=?,claim_token=NULL,lease_until=NULL WHERE id=?
                AND EXISTS(SELECT 1 FROM editorial_briefs WHERE job_id=jobs.id)""",
                (json.dumps(result, ensure_ascii=False), time.time(), job_id)).rowcount == 1

    def gemini_attempts(self, job_id, language):
        with self.connection() as db:
            return [dict(r) for r in db.execute(
                'SELECT * FROM gemini_attempts WHERE job_id=? AND language=? ORDER BY number',
                (job_id, language))]

    def reserve_gemini_attempt(self, job_id, token, language):
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return None
            if language != 'RU':
                return None
            if db.execute('SELECT 1 FROM accepted_texts WHERE job_id=? AND language=?', (job_id, language)).fetchone():
                return None
            last = db.execute('SELECT number,state FROM gemini_attempts WHERE job_id=? AND language=? ORDER BY number DESC LIMIT 1',
                              (job_id, language)).fetchone()
            # An interrupted request has an unknown outcome; never resend it.
            if last and (last['number'] == 4 or last['state'] not in ('failed', 'invalid')):
                return None
            number = last['number'] + 1 if last else 1
            db.execute("INSERT INTO gemini_attempts(job_id,language,number,state) VALUES (?,?,?,'started')", (job_id, language, number))
        return number

    def fail_gemini_attempt(self, job_id, token, language, number, feedback, reply=None, *, api_failure=None):
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            return db.execute("""UPDATE gemini_attempts SET state=?,payload=?,feedback=?,response_id=?,model=?,usage=?
                WHERE job_id=? AND language=? AND number=? AND state='started'""",
                ('invalid' if reply and reply.texts else 'failed',
                 json.dumps(asdict(reply.texts), ensure_ascii=False) if reply and reply.texts else
                 (json.dumps(api_failure) if api_failure else None),
                 feedback, reply.response_id if reply else '', reply.model if reply else '',
                 json.dumps(reply.usage) if reply else '{}', job_id, language, number)).rowcount == 1

    def finish_texts(self, job_id, token, *, deliver=False):
        result = {'stage': 8 if deliver else 7, 'message': 'Материалы сохранены и проверены Python.'}
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            version = db.execute('SELECT content_version FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
            if db.execute('SELECT count(*) FROM accepted_texts WHERE job_id=?', (job_id,)).fetchone()[0] != (3 if version == 1 else 1):
                return False
            changed = db.execute("""UPDATE jobs SET status='texts_ready',result=?,error=NULL,
                updated=?,claim_token=NULL,lease_until=NULL WHERE id=?""",
                (json.dumps(result, ensure_ascii=False), time.time(), job_id)).rowcount == 1
            if changed and deliver:
                db.execute("INSERT OR IGNORE INTO deliveries(job_id,status,updated) VALUES (?,'queued',?)", (job_id, time.time()))
            return changed

    def delivery(self, job_id):
        with self.connection() as db:
            row = db.execute('SELECT * FROM deliveries WHERE job_id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def queue_delivery(self, job_id):
        """A delivery retry never touches AI states, counters or accepted text."""
        with self.connection(True) as db:
            job = db.execute("SELECT status,content_version FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not job or job['status'] != 'texts_ready':
                return False
            if db.execute('SELECT count(*) FROM accepted_texts WHERE job_id=?', (job_id,)).fetchone()[0] != (3 if job['content_version'] == 1 else 1):
                return False
            db.execute("INSERT OR IGNORE INTO deliveries(job_id,status,updated) VALUES (?,'queued',?)", (job_id, time.time()))
            # A completed delivery is already the requested result. An active
            # delivery retains its claim; an expired one is resumed by worker.
            db.execute("UPDATE deliveries SET status='queued',updated=?,error=NULL WHERE job_id=? AND status='failed'", (time.time(), job_id))
        return True

    def claim_delivery(self, lease_seconds=30):
        now = time.time()
        with self.connection(True) as db:
            row = db.execute("SELECT * FROM deliveries WHERE status='queued' OR (status='processing' AND lease_until<=?) ORDER BY updated,job_id LIMIT 1", (now,)).fetchone()
            if not row:
                return None
            token = secrets.token_urlsafe(32)
            db.execute("UPDATE deliveries SET status='processing',claim_token=?,lease_until=?,updated=? WHERE job_id=?", (token, now + lease_seconds, now, row['job_id']))
        return dict(row) | {'claim_token': token, 'status': 'processing'}

    def renew_delivery(self, job_id, token, lease_seconds=30):
        with self.connection(True) as db:
            return db.execute("UPDATE deliveries SET lease_until=? WHERE job_id=? AND claim_token=? AND status='processing' AND lease_until>?",
                              (time.time() + lease_seconds, job_id, token, time.time())).rowcount == 1

    def finish_delivery(self, job_id, token, *, result=None, error=None):
        with self.connection(True) as db:
            return db.execute("""UPDATE deliveries SET status=?,result=?,error=?,updated=?,claim_token=NULL,lease_until=NULL
                WHERE job_id=? AND claim_token=? AND status='processing' AND lease_until>?""",
                ('failed' if error else 'done', json.dumps(result, ensure_ascii=False) if result else None,
                 error, time.time(), job_id, token, time.time())).rowcount == 1

    def service_heartbeat(self, name):
        with self.connection(True) as db:
            db.execute('INSERT INTO service_health VALUES (?,?) ON CONFLICT(name) DO UPDATE SET heartbeat=excluded.heartbeat', (name, time.time()))

    def service_alive(self, name, seconds=15):
        with self.connection() as db:
            return db.execute('SELECT 1 FROM service_health WHERE name=? AND heartbeat>?', (name, time.time() - seconds)).fetchone() is not None

    def save_accepted_texts(self, job_id, token, language, texts, *, attempt=None, reply=None):
        """Проверить и сохранить финальный текст только от владельца задания.

        Повтор с тем же текстом безопасен. Уже принятый набор не заменяется
        другим: будущая доставка должна использовать сохранённое содержимое.
        Демонстрационный worker этот метод пока не вызывает.
        """
        job = self.job(job_id)
        accepted = accept_texts(language, texts, legacy=bool(job and job['content_version'] == 1))
        with self.connection(True) as db:
            if not self._owns(db, job_id, token):
                return False
            version = db.execute('SELECT content_version FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
            if language not in (LEGACY_LANGUAGES if version == 1 else LANGUAGES):
                return False
            existing = db.execute("SELECT payload FROM accepted_texts WHERE job_id=? AND language=?", (job_id, language)).fetchone()
            if existing:
                if LanguageTexts(**json.loads(existing["payload"])) != accepted:
                    raise ValueError("Принятые тексты этого языка уже сохранены")
                return True
            if attempt is not None:
                if not reply or reply.texts != accepted:
                    raise ValueError('Ответ не совпадает с принятыми строками')
                updated = db.execute("""UPDATE gemini_attempts SET state='accepted',response_id=?,model=?,usage=?
                    WHERE job_id=? AND language=? AND number=? AND state='started'""",
                    (reply.response_id, reply.model, json.dumps(reply.usage), job_id, language, attempt)).rowcount
                if not updated:
                    return False
            db.execute("INSERT INTO accepted_texts VALUES (?,?,?)", (job_id, language, json.dumps(asdict(accepted), ensure_ascii=False)))
        return True

    def accepted_texts(self, job_id):
        """Для будущего экспорта: восстановить ровно сохранённые строки."""
        with self.connection() as db:
            rows = db.execute("SELECT language,payload FROM accepted_texts WHERE job_id=?", (job_id,)).fetchall()
            job = db.execute('SELECT content_version FROM jobs WHERE id=?', (job_id,)).fetchone()
        saved = {row["language"]: LanguageTexts(**json.loads(row["payload"])) for row in rows}
        languages = LEGACY_LANGUAGES if job and job['content_version'] == 1 else LANGUAGES
        return {language: saved[language] for language in languages if language in saved}
