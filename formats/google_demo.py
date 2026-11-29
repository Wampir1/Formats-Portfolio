"""python -m formats.google_demo prepare|export|check. Только фиксированные тексты."""
import argparse
import json
import os
import secrets
import time
import uuid
from pathlib import Path

from formats.demo_texts import demo_texts
from formats.google_export import DOCS, Delivery, GoogleAPI, TITLES, FIELDS, marker, utf16
from formats.google_oauth import GoogleOAuth
from formats.store import Store
from formats.text_requirements import LEGACY_LANGUAGES as LANGUAGES
from formats.text_validation import accept_texts
from dataclasses import asdict

DEMO_REQUEST = str(uuid.uuid5(uuid.NAMESPACE_URL, 'https://formats.example.test/formats/stage5-demo-v1'))


def save_demo(store):
    """Создать и принять фиксированные тексты атомарно относительно очереди."""
    texts = {language: accept_texts(language, demo_texts(language), legacy=True) for language in LANGUAGES}
    with store.connection(True) as db:
        row = db.execute('SELECT id FROM jobs WHERE request_id=?', (DEMO_REQUEST,)).fetchone()
        if row:
            return row['id']
        job_id, now = str(uuid.uuid4()), time.time()
        result = json.dumps({'demo': True, 'message': 'Фиксированные тексты сохранены. Google-доставка ещё не подтверждена. AI не вызывались.'}, ensure_ascii=False)
        db.execute("INSERT INTO jobs(id,request_id,news,status,created,updated,result) VALUES (?,?,?,'demo_done',?,?,?)",
                   (job_id, DEMO_REQUEST, 'Фиксированный учебный пример этапа 5, без AI.', now, now, result))
        for language, text in texts.items():
            db.execute('INSERT INTO accepted_texts VALUES (?,?,?)', (job_id, language, json.dumps(asdict(text), ensure_ascii=False)))
    return job_id


def prepare_template(api, file_id):
    doc = api.document(file_id)
    # Only bootstrap empty tabs. Resume a crash after adding the tabs without
    # creating more tabs or touching any unknown text.
    def empty(tab):
        content = tab['documentTab']['body']['content']
        return len(content) == 2 and ''.join(e.get('textRun', {}).get('content', '') for p in content for e in p.get('paragraph', {}).get('elements', [])) == '\n'
    if len(doc['tabs']) == 1 and empty(doc['tabs'][0]):
        first = doc['tabs'][0]['tabProperties']['tabId']
        api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {'writeControl': {'requiredRevisionId': doc['revisionId']}, 'requests': [
            {'updateDocumentTabProperties': {'tabProperties': {'tabId': first, 'title': 'RU'}, 'fields': 'title'}},
            {'addDocumentTab': {'tabProperties': {'title': 'EN', 'index': 1}}},
            {'addDocumentTab': {'tabProperties': {'title': 'DE', 'index': 2}}},
        ]})
        doc = api.document(file_id)
    if [t['tabProperties']['title'] for t in doc['tabs']] != list(LANGUAGES) or not all(empty(t) for t in doc['tabs']):
        return
    requests = []
    for language, tab in zip(LANGUAGES, doc['tabs']):
        tab_id = tab['tabProperties']['tabId']
        groups = (FIELDS[:3], FIELDS[3:4], FIELDS[4:5], FIELDS[5:7], FIELDS[7:])
        text, headings = '', []
        for i, (title, fields) in enumerate(zip(TITLES[language], groups)):
            headings.append((1 + utf16(text), 1 + utf16(text + title)))
            text += title + '\n' + ''.join(marker(language, f) + ('\n\n' if f == 'email_preheader' else '\n') for f in fields)
            if i < 4:
                text += '\n'  # Insert a true horizontal rule here through Docs UI.
        requests.append({'insertText': {'location': {'tabId': tab_id, 'index': 1}, 'text': text}})
        for start, end in headings:
            requests.append({'updateParagraphStyle': {'range': {'tabId': tab_id, 'startIndex': start, 'endIndex': end},
                            'paragraphStyle': {'namedStyleType': 'HEADING_2'}, 'fields': 'namedStyleType'}})
            requests.append({'updateTextStyle': {'range': {'tabId': tab_id, 'startIndex': start, 'endIndex': end},
                            'textStyle': {'bold': True}, 'fields': 'bold'}})
    api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {'writeControl': {'requiredRevisionId': doc['revisionId']}, 'requests': requests})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'export', 'check'])
    args = parser.parse_args()
    store = Store(os.getenv('FORMATS_DATABASE', '/data/formats.sqlite3'))
    store.initialize()
    oauth = GoogleOAuth(store, os.getenv('FORMATS_GOOGLE_CLIENT_FILE', '/run/secrets/google_client'),
                        os.getenv('FORMATS_GOOGLE_TOKEN_FILE', '/private/google-token.json'))
    api = GoogleAPI(oauth)
    delivery = Delivery(store, api)
    if args.action == 'check':
        oauth.access_token()
        print(json.dumps({'offline_refresh': True, 'scope': 'drive.file'}))
        return
    folder = delivery.ensure_file('folder:v1', {'name': 'LegacyLabs Formats', 'mimeType': 'application/vnd.google-apps.folder'})
    api.private(folder)
    template = delivery.ensure_file('template:v1', {'name': 'LegacyLabs Formats — шаблон', 'mimeType': 'application/vnd.google-apps.document', 'parents': [folder]})
    if args.action == 'prepare':
        prepare_template(api, template)
        print(json.dumps({'template_url': 'https://docs.google.com/document/d/' + template + '/edit', 'next': 'Добавить через Google Docs по четыре настоящие горизонтальные линии между пятью разделами в RU, EN, DE. Затем export.'}, ensure_ascii=False))
        return
    job_id = save_demo(store)
    result = delivery.export(job_id, template, folder)
    with store.connection(True) as db:
        db.execute('UPDATE jobs SET result=?,updated=? WHERE id=?', (json.dumps({'demo': True, 'message': 'Создан частный документ на фиксированных учебных текстах. AI не вызывались.', 'url': result['url']}, ensure_ascii=False), time.time(), job_id))
    print(json.dumps(dict(result, job_id=job_id, offline_refresh=True), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print(json.dumps({'ok': False, 'message': 'Google-действие не завершено. Закрытые данные и ответы провайдера не выводятся.'}, ensure_ascii=False))
        raise SystemExit(1)
