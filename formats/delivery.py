"""Google delivery worker. No AI clients, keys or generation calls."""
import json
import os
import signal
import sys
import threading

from formats.google_export import Delivery, GoogleAPI, TEMPLATE_KEY
from formats.google_oauth import GoogleOAuth
from formats.store import Store
from formats.formatting import EDITORIAL_TEMPLATE_KEY

DELIVERY_FAILURE = 'Материалы сохранены, но не удалось доставить документ Google. Повторите доставку: тексты не будут генерироваться заново.'


def process_delivery(store, claim, api_factory):
    done = threading.Event()

    def keep_alive():
        while not done.wait(2):
            store.service_heartbeat('delivery')
            if not store.renew_delivery(claim['job_id'], claim['claim_token']):
                return

    keeper = threading.Thread(target=keep_alive, daemon=True)
    keeper.start()
    try:
        version = store.job(claim['job_id'])['content_version']
        template_key = {1: 'template:v1', 2: TEMPLATE_KEY}.get(version, EDITORIAL_TEMPLATE_KEY)
        with store.connection() as db:
            ids = {row['key']: row['file_id'] for row in db.execute("SELECT key,file_id FROM google_files WHERE key IN ('folder:v1',?)", (template_key,))}
        if not all(ids.get(key) for key in ('folder:v1', template_key)):
            raise ValueError('Нет готовых папки и шаблона приложения')
        result = Delivery(store, api_factory()).export(claim['job_id'], ids[template_key], ids['folder:v1'])
        return store.finish_delivery(claim['job_id'], claim['claim_token'], result=result)
    except Exception:
        # No provider body, token, source text or private settings in logs.
        store.finish_delivery(claim['job_id'], claim['claim_token'], error=DELIVERY_FAILURE)
        print(json.dumps({'event': 'delivery_failed', 'id': claim['job_id']}), flush=True)
        return False
    finally:
        done.set()
        keeper.join()


def run():
    store = Store(os.getenv('FORMATS_DATABASE', '/data/formats.sqlite3'))
    if '--healthcheck' in sys.argv:
        return 0 if store.service_alive('delivery') else 1
    store.initialize()
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.set())
    while not stopping.is_set():
        store.service_heartbeat('delivery')
        claim = store.claim_delivery()
        if claim is None:
            stopping.wait(0.5)
            continue
        process_delivery(store, claim, lambda: GoogleAPI(GoogleOAuth(
            store, os.environ['FORMATS_GOOGLE_CLIENT_FILE'], os.environ['FORMATS_GOOGLE_TOKEN_FILE'])))
    return 0


if __name__ == '__main__':
    sys.exit(run())
