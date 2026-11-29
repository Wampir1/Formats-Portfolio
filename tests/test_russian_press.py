"""RU-only pipeline and real text-style range simulation, without provider calls."""
import copy
import json
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest

from formats.editorial import EDITOR_INSTRUCTIONS
from formats.google_export import (FIELDS, RUSSIAN_FIELDS, RUSSIAN_TITLES, Delivery,
    check_layout, fill_requests, marker, paragraphs, paragraph_text, russian_style_requests,
    utf16, verify_export, verify_russian_styles)
from formats.google_oauth import GoogleError
from formats.press_release import ABOUT_TEXT, ABOUT_TITLE, PRESS_FIELDS
from formats.russian_template import press_template_lines
from formats.store import Store
from formats.text_requirements import LANGUAGES, model_requirements
from formats.text_validation import accept_texts
from formats.writer import WRITER_INSTRUCTIONS, WriterError, ensure_languages
from text_samples import sample_texts


def units(text):
    data = text.encode('utf-16-le')
    return [int.from_bytes(data[i:i+2], 'little') for i in range(0, len(data), 2)]


def ununits(values):
    return b''.join(v.to_bytes(2, 'little') for v in values).decode('utf-16-le')


def document(rows, revision='original'):
    content, index = [], 1
    for value, paragraph_style, styles, rule in rows:
        elements = []
        if rule:
            elements.append({'startIndex': index, 'endIndex': index+1, 'horizontalRule': {}})
            index += 1
        offset = 0
        for text, style in styles or [(value, {})]:
            elements.append({'startIndex': index, 'endIndex': index+utf16(text), 'textRun': {'content': text, 'textStyle': style}})
            index += utf16(text); offset += len(text)
        content.append({'startIndex': elements[0]['startIndex'], 'endIndex': index,
                        'paragraph': {'elements': elements, 'paragraphStyle': {'namedStyleType': paragraph_style}}})
    return {'revisionId': revision, 'tabs': [{'tabProperties': {'title': 'RU', 'tabId': 'ru-copy'}, 'documentTab': {'body': {'content': content}}}]}


def russian_template_doc():
    rows = []
    groups = (FIELDS[:3], FIELDS[3:4], FIELDS[4:5], FIELDS[5:7], FIELDS[7:8])
    for i, title in enumerate(RUSSIAN_TITLES):
        rows.append((title+'\n', 'HEADING_2', None, False))
        if i < 5:
            for field in groups[i]:
                rows.append((marker('RU', field)+'\n', 'NORMAL_TEXT', None, False))
                if field == 'email_preheader':
                    rows.append(('\n', 'NORMAL_TEXT', None, False))
        else:
            rows += [(text+'\n', 'NORMAL_TEXT', None, False) for text, _ in press_template_lines()]
        if i < 5:
            rows.append(('\n', 'NORMAL_TEXT', None, True))
    return document(rows)


def apply_batch(doc, requests):
    cells = []
    for p in paragraphs(doc['tabs'][0]):
        for e in p['elements']:
            if 'horizontalRule' in e:
                cells.append({'u': 0xfffc, 'style': {}, 'p': 'NORMAL_TEXT', 'rule': True})
            else:
                cells.extend({'u': u, 'style': dict(e['textRun'].get('textStyle', {})),
                              'p': p['paragraphStyle']['namedStyleType'], 'rule': False}
                             for u in units(e['textRun']['content']))
    for request in requests:
        kind, body = next(iter(request.items()))
        span = body.get('range', body.get('location'))
        start = span.get('startIndex', span.get('index'))-1
        end = span.get('endIndex', start+1)-1
        if kind == 'deleteContentRange':
            del cells[start:end]
        elif kind == 'insertText':
            inherited = cells[start] if start < len(cells) else cells[-1] if cells else {'style': {}, 'p': 'NORMAL_TEXT'}
            cells[start:start] = [{'u': u, 'style': dict(inherited['style']), 'p': inherited['p'], 'rule': False} for u in units(body['text'])]
        elif kind == 'updateTextStyle':
            for cell in cells[start:end]:
                cell['style'].update(body['textStyle'])
        else:
            assert kind == 'updateParagraphStyle'
            for cell in cells[start:end]:
                cell['p'] = body['paragraphStyle']['namedStyleType']
    rows, line = [], []
    for cell in cells:
        line.append(cell)
        if cell['u'] != 10:
            continue
        styles, current, style = [], [], None
        for item in line:
            if item['rule']:
                continue
            if style != item['style'] and current:
                styles.append((ununits(current), style)); current = []
            current.append(item['u']); style = item['style']
        if current:
            styles.append((ununits(current), style))
        rows.append(('', line[0]['p'], styles, any(c['rule'] for c in line)))
        line = []
    assert not line
    return document(rows, doc['revisionId']+'-next')


class RussianFakeAPI:
    def __init__(self, texts):
        self.texts = texts
        self.docs = {'template': russian_template_doc()}
        self.files = {}; self.copies = self.batches = 0
        self.crash_copy = self.crash_batch = False
    def private(self, file_id):
        pass
    def document(self, file_id):
        return copy.deepcopy(self.docs[file_id])
    def call(self, method, url, body=None):
        if method == 'GET':
            import urllib.parse
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['q'][0]
            return {'files': [{'id': k} for k, tag in self.files.items() if tag in q]}
        if '/copy?' in url:
            self.copies += 1; file_id = 'copy-'+str(self.copies)
            self.files[file_id] = body['appProperties']['formats_delivery']; self.docs[file_id] = copy.deepcopy(self.docs['template'])
            if self.crash_copy:
                self.crash_copy = False; raise GoogleError()
            return {'id': file_id}
        assert ':batchUpdate' in url
        file_id = url.rsplit('/', 1)[-1].split(':')[0]
        assert body['writeControl']['requiredRevisionId'] == self.docs[file_id]['revisionId']
        self.batches += 1
        self.docs[file_id] = apply_batch(self.docs[file_id], body['requests'])
        if self.crash_batch:
            self.crash_batch = False; raise GoogleError()
        return {}


def test_russian_template_has_six_formats_and_complete_press_scenario():
    doc = russian_template_doc()
    assert len(check_layout(doc)) == 1
    text = ''.join(paragraph_text(p) for p in paragraphs(doc['tabs'][0]))
    assert 'Лид\n' in text and ABOUT_TITLE in text and ABOUT_TEXT in text
    for field in PRESS_FIELDS:
        assert text.count(marker('RU', field)) == 1


def test_exact_russian_fields_and_italic_lead_quote_after_utf16_replacements():
    template = russian_template_doc()
    text = replace(sample_texts('RU'), press_quote='«e\u0301 👩‍💻.\nВсегда сохраняем факты», — представитель DemoLabs.',
                   press_lead='  Лид с 👩‍💻 и пробелами.  ', banner=marker('RU', 'press_quote'))
    texts = {'RU': text}
    filled = apply_batch(template, fill_requests(template, texts))
    assert verify_export(template, filled, texts) == {'tabs': ['RU'], 'headings_per_tab': 6, 'horizontal_rules_per_tab': 5, 'exact_text': True}
    with pytest.raises(ValueError):
        verify_russian_styles(template, filled, texts)
    styled = apply_batch(filled, russian_style_requests(template, filled, texts))
    assert verify_export(template, styled, texts)['exact_text']
    assert verify_russian_styles(template, styled, texts) == {'press_lead_italic': True, 'press_quote_italic': True, 'press_headings_bold': True, 'section_headings_bold': True}
    assert accept_texts('RU', text) is text  # Style and paragraph choices are not Python acceptance conditions.


@pytest.mark.parametrize('crash', [None, 'copy', 'batch'])
def test_new_delivery_restart_keeps_one_file_and_does_not_generate(tmp_path, crash):
    store = Store(tmp_path/'db.sqlite3'); store.initialize()
    job, _ = store.create_job(str(uuid.uuid4()), 'Новость', content_version=2); claim = store.claim()
    texts = sample_texts('RU')
    assert store.save_accepted_texts(job['id'], claim['claim_token'], 'RU', texts)
    assert not store.save_accepted_texts(job['id'], claim['claim_token'], 'EN', sample_texts('EN'))
    assert store.finish_texts(job['id'], claim['claim_token'])
    api = RussianFakeAPI({'RU': texts}); api.crash_copy = crash == 'copy'; api.crash_batch = crash == 'batch'
    if crash:
        with pytest.raises(GoogleError):
            Delivery(store, api).export(job['id'], 'template', 'folder')
    reopened = Store(store.path); reopened.initialize()
    result = Delivery(reopened, api).export(job['id'], 'template', 'folder')
    before = api.batches
    assert Delivery(reopened, api).export(job['id'], 'template', 'folder') == result
    assert api.copies == 1 and api.batches == before and result['press_quote_italic']
    assert reopened.accepted_texts(job['id']) == {'RU': texts}


def test_active_instructions_rebrand_all_formats_and_do_not_request_translations():
    instructions = model_requirements()
    assert LANGUAGES == ('RU',) and 'LegacyLabs' not in instructions+WRITER_INSTRUCTIONS+EDITOR_INSTRUCTIONS
    assert 'С уважением, команда DemoLabs' in instructions
    assert 'каждый раз сочиняй цитату' in instructions and 'вымышленная студия' in instructions and 'демонстрационные проекты' in instructions
    assert 'лид и вся цитата' in instructions and 'одна верхняя вкладка RU' in instructions


def test_historical_complete_sets_are_reused_without_new_translations(tmp_path):
    store = Store(tmp_path/'db.sqlite3'); store.initialize()
    job, _ = store.create_job(str(uuid.uuid4()), 'Старая новость', content_version=1); claim = store.claim()
    for language in ('RU', 'EN', 'DE'):
        assert store.save_accepted_texts(job['id'], claim['claim_token'], language, sample_texts(language, legacy=True))
    result = ensure_languages(store, claim, lambda: pytest.fail('No generation for archived jobs'))
    assert tuple(result) == ('RU', 'EN', 'DE') and store.finish_texts(job['id'], claim['claim_token'])
