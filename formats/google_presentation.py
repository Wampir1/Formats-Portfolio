"""Обновление оформления своего шаблона и ранее проверенных документов без AI."""
import copy
import json
import os

from formats.google_export import (DOCS, FIELDS, GoogleAPI, check_layout, marker,
                                   paragraph_text, paragraphs, template_locations,
                                   utf16, verify_export)
from formats.google_oauth import GoogleOAuth
from formats.store import Store
from formats.text_requirements import LEGACY_LANGUAGES as LANGUAGES
from formats.text_validation import accept_texts


def email_gap(template, language):
    tab = template['tabs'][LANGUAGES.index(language)]
    ps = paragraphs(tab)
    index = next(i for i, p in enumerate(ps) if marker(language, 'email_body') in paragraph_text(p))
    previous = ps[index - 1]
    return paragraph_text(previous) == '\n' and all('textRun' in e for e in previous['elements'])


def without_email_gap(template):
    """Предыдущий шаблон для точной сверки старого экспорта, без правки строк."""
    result = copy.deepcopy(template)
    for language, tab in zip(LANGUAGES, result['tabs']):
        if not email_gap(result, language):
            continue
        content = tab['documentTab']['body']['content']
        index = next(i for i, item in enumerate(content)
                     if marker(language, 'email_body') in paragraph_text(item.get('paragraph', {})))
        del content[index - 1]
        for item in content[index - 1:]:
            for key in ('startIndex', 'endIndex'):
                if key in item:
                    item[key] -= 1
            for element in item.get('paragraph', {}).get('elements', []):
                for key in ('startIndex', 'endIndex'):
                    if key in element:
                        element[key] -= 1
    return result


def bold_requests(document):
    requests = []
    for tab in check_layout(document):
        for p in paragraphs(tab):
            if p.get('paragraphStyle', {}).get('namedStyleType') != 'HEADING_2':
                continue
            runs = [e for e in p['elements'] if e.get('textRun', {}).get('content', '').rstrip('\n')]
            if all(e['textRun'].get('textStyle', {}).get('bold') is True for e in runs):
                continue
            start = runs[0]['startIndex']
            requests.append({'updateTextStyle': {
                'range': {'tabId': tab['tabProperties']['tabId'], 'startIndex': start,
                          'endIndex': start + utf16(paragraph_text(p).removesuffix('\n'))},
                'textStyle': {'bold': True}, 'fields': 'bold'}})
    return requests


def template_requests(template):
    locations = template_locations(template)
    requests = bold_requests(template)
    for language in LANGUAGES:
        if not email_gap(template, language):
            tab_id, start, _ = locations[(language, 'email_body')]
            requests.append({'insertText': {'location': {'tabId': tab_id, 'index': start}, 'text': '\n'}})
    return requests


def export_requests(template, document, texts):
    """Менять только документ, дословно совпавший с сохранёнными строками."""
    needs_gap = False
    try:
        verify_export(template, document, texts)
    except ValueError:
        legacy = without_email_gap(template)
        verify_export(legacy, document, texts)
        needs_gap = True
    requests = bold_requests(document)
    if needs_gap:
        locations = template_locations(legacy)
        for language in LANGUAGES:
            _, start, _ = locations[(language, 'email_body')]
            tab_id = document['tabs'][LANGUAGES.index(language)]['tabProperties']['tabId']
            # Google indexes count UTF-16, including supplementary emoji.
            start += sum(utf16(getattr(texts[language], field)) - utf16(marker(language, field))
                         for field in FIELDS[:2])
            requests.append({'insertText': {'location': {'tabId': tab_id, 'index': start}, 'text': '\n'}})
    return requests


def update(api, file_id, document, requests):
    if requests:
        api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {
            'writeControl': {'requiredRevisionId': document['revisionId']}, 'requests': requests})
    return api.document(file_id)


def polish(store, api):
    with store.connection() as db:
        template_id = db.execute("SELECT file_id FROM google_files WHERE key='template:v1'").fetchone()[0]
        rows = db.execute("SELECT key,file_id FROM google_files WHERE key LIKE 'job:%' AND verified=1").fetchall()
    api.private(template_id)
    template = api.document(template_id)
    template = update(api, template_id, template, template_requests(template))
    assert not template_requests(template)
    evidence = {'template': template_id, 'documents': [], 'ai_calls': 0}
    for row in rows:
        file_id, job_id = row['file_id'], row['key'][4:]
        texts = store.accepted_texts(job_id)
        for language in LANGUAGES:
            accept_texts(language, texts[language], legacy=True)
        api.private(file_id)
        document = api.document(file_id)
        requests = export_requests(template, document, texts)
        document = update(api, file_id, document, requests)
        verified = verify_export(template, document, texts)
        assert not export_requests(template, document, texts)
        evidence['documents'].append(dict(verified, document_id=file_id, job_id=job_id,
                                         bold_headings_per_tab=5, empty_paragraph_after_preheader=True,
                                         changed=bool(requests)))
    return evidence


def main():
    store = Store(os.getenv('FORMATS_DATABASE', '/data/formats.sqlite3'))
    oauth = GoogleOAuth(store, os.getenv('FORMATS_GOOGLE_CLIENT_FILE', '/run/secrets/google_client'),
                        os.getenv('FORMATS_GOOGLE_TOKEN_FILE', '/private/google-token.json'))
    try:
        print(json.dumps(polish(store, GoogleAPI(oauth)), ensure_ascii=False))
    except Exception:
        print(json.dumps({'ok': False, 'message': 'Оформление не обновлено полностью; закрытый ответ не выводится.'}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
