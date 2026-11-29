import copy
from dataclasses import replace

import pytest

from formats.demo_texts import demo_texts
from formats.google_export import marker, paragraph_text, paragraphs, utf16, verify_export
from formats.google_presentation import (email_gap, export_requests, template_requests,
                                         without_email_gap)
from test_google import rendered, template_doc


def reindex(document):
    for tab in document['tabs']:
        index = 1
        for p in paragraphs(tab):
            for e in p['elements']:
                e['startIndex'] = index
                index += utf16(e.get('textRun', {}).get('content', ''))
    return document


def apply(document, requests):
    result = copy.deepcopy(document)
    for request in requests:
        body = next(iter(request.values()))
        location = body.get('range', body.get('location'))
        tab = next(t for t in result['tabs'] if t['tabProperties']['tabId'] == location['tabId'])
        if 'updateTextStyle' in request:
            p = next(p for p in paragraphs(tab) if p['elements'][0]['startIndex'] == location['startIndex'])
            for e in p['elements']:
                e['textRun']['textStyle'] = {'bold': True}
        else:
            assert body['text'] == '\n'
            content = tab['documentTab']['body']['content']
            index = next(i for i, item in enumerate(content)
                         if item['paragraph']['elements'][0]['startIndex'] == location['index'])
            content.insert(index, {'paragraph': {'elements': [{'textRun': {'content': '\n'}}]}})
        reindex(result)
    return result


def test_upgrade_template_and_export_preserves_text_and_is_idempotent():
    old = template_doc()
    canonical = apply(old, template_requests(old))
    assert all(email_gap(canonical, lang) for lang in ('RU', 'EN', 'DE'))
    assert template_requests(canonical) == []
    assert without_email_gap(canonical)['tabs'][0] == apply(old, template_requests(old)[:15])['tabs'][0]
    texts = {lang: replace(demo_texts(lang), email_header='🚀 Наблюдаем 👩‍💻', email_preheader='🌟 Новость')
             for lang in ('RU', 'EN', 'DE')}
    current = reindex(rendered(old, texts))
    # Copies need not preserve the template's tab IDs.
    for tab in current['tabs']:
        tab['tabProperties']['tabId'] += '-copy'
    requests = export_requests(canonical, current, texts)
    upgraded = apply(current, requests)
    assert verify_export(canonical, upgraded, texts)['exact_text']
    assert export_requests(canonical, upgraded, texts) == []
    for lang, tab in zip(('RU', 'EN', 'DE'), upgraded['tabs']):
        ps = paragraphs(tab)
        assert [paragraph_text(p) for p in ps[:5]] == [
            paragraph_text(ps[0]), texts[lang].email_header + '\n',
            texts[lang].email_preheader + '\n', '\n', texts[lang].email_body + '\n']


def test_unknown_manual_edit_is_rejected_before_any_update():
    canonical = apply(template_doc(), template_requests(template_doc()))
    texts = {lang: demo_texts(lang) for lang in ('RU', 'EN', 'DE')}
    current = reindex(rendered(template_doc(), texts))
    current['tabs'][0]['documentTab']['body']['content'][1]['paragraph']['elements'][0]['textRun']['content'] += 'Правка владельца'
    with pytest.raises(ValueError, match='отличаются'):
        export_requests(canonical, current, texts)


def test_split_heading_runs_are_bold_without_body_changes():
    template = template_doc()
    heading = paragraphs(template['tabs'][0])[0]
    heading['elements'] = [
        {'startIndex': 1, 'textRun': {'content': 'Пи', 'textStyle': {'bold': True}}},
        {'startIndex': 3, 'textRun': {'content': 'сьмо\n', 'textStyle': {'bold': False}}}]
    request = template_requests(template)[0]['updateTextStyle']
    assert request['range'] == {'tabId': 'RU', 'startIndex': 1, 'endIndex': 7}
    assert request['textStyle'] == {'bold': True}
