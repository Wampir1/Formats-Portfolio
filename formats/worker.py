"""Durable AI processing; live mode atomically queues delivery of accepted text."""
import json
import os
import signal
import sys
import threading
import time

from formats.store import Store
from formats.editorial import FAILURE, OpenAIEditor, ensure_brief
from formats.writer import OpenAIWriter, ensure_languages

DEMO_RESULT = {
    "demo": True,
    "message": "Демонстрационная обработка завершена. Это поддельный ответ обработчика, а не редакционные материалы. OpenAI и Google не вызывались. Документ Google не создавался.",
}


def process_editorial(store, job, editor_factory, writer_factory=None, *, deliver=False):
    """Keep the lease alive during blocking provider I/O, then save completion."""
    done = threading.Event()

    def keep_alive():
        while not done.wait(2):
            store.heartbeat()
            if not store.renew(job['id'], job['claim_token']):
                return

    keeper = threading.Thread(target=keep_alive, daemon=True)
    keeper.start()
    try:
        ensure_brief(store, job, editor_factory)
        if writer_factory is not None:
            ensure_languages(store, job, writer_factory)
            return store.finish_texts(job['id'], job['claim_token'], deliver=deliver)
        return store.finish_brief(job['id'], job['claim_token'])
    finally:
        done.set()
        keeper.join()


def run():
    store = Store(os.getenv("FORMATS_DATABASE", "/data/formats.sqlite3"))
    if "--healthcheck" in sys.argv:
        return 0 if store.worker_alive() else 1
    store.initialize()
    mode = os.getenv('FORMATS_WORKER_MODE', 'demo')
    if mode not in ('demo', 'editorial', 'writing', 'live'):
        raise ValueError('Неизвестный режим обработчика')
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    delay = float(os.getenv("FORMATS_DEMO_SECONDS", "2"))
    while not stopping.is_set():
        store.heartbeat()
        job = store.claim()
        if not job:
            stopping.wait(0.5)
            continue
        try:
            if mode in ('editorial', 'writing', 'live'):
                process_editorial(store, job, lambda: OpenAIEditor.from_file(
                    os.getenv('FORMATS_OPENAI_FILE', '/run/secrets/openai')),
                    (lambda: OpenAIWriter.from_file(os.getenv('FORMATS_OPENAI_FILE', '/run/secrets/openai')))
                    if mode in ('writing', 'live') else None, deliver=mode == 'live')
                continue
            end = time.monotonic() + delay
            owned = True
            while time.monotonic() < end and not stopping.is_set():
                store.heartbeat()
                owned = store.renew(job["id"], job["claim_token"])
                if not owned:
                    break
                stopping.wait(min(1, max(0, end - time.monotonic())))
            if stopping.is_set() or not owned:
                # Keep the durable claim; another process resumes it after lease expiry.
                continue
            store.finish(job["id"], job["claim_token"], DEMO_RESULT)
        except Exception:
            store.finish(job["id"], job["claim_token"], error=FAILURE)
            # Never log input, session tokens, or exception payloads.
            print(json.dumps({"event": "job_failed", "id": job["id"]}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(run())
