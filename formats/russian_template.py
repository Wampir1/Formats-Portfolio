"""Создать новый собственный RU-шаблон, не меняя прежние документы."""
from formats.google_export import (DOCS, Delivery, TEMPLATE_KEY, RUSSIAN_TITLES,
                                   check_layout, marker, paragraphs, paragraph_text,
                                   template_locations, utf16)
from formats.press_release import ABOUT_TEXT, ABOUT_TITLE

RULE_MARKER = '{{FORMATS_NEW_SEPARATOR}}'


def press_template_lines():
    return [(marker('RU', 'press_title'), 'bold'), ('Лид', 'bold'),
            (marker('RU', 'press_lead'), 'italic'), ('Пресс-релиз', 'bold'),
            (marker('RU', 'press_intro'), 'normal'),
            (marker('RU', 'press_heading_one'), 'bold'), (marker('RU', 'press_body_one'), 'normal'),
            (marker('RU', 'press_heading_two'), 'bold'), (marker('RU', 'press_body_two'), 'normal'),
            (marker('RU', 'press_quote'), 'italic'), (ABOUT_TITLE, 'bold'), (ABOUT_TEXT, 'normal')]


def prepare(store, api):
    with store.connection() as db:
        files = {r['key']: r['file_id'] for r in db.execute("SELECT key,file_id FROM google_files WHERE key IN ('folder:v1','template:v1')")}
    folder, old_template = files['folder:v1'], files['template:v1']
    api.private(folder); api.private(old_template)
    original = api.document(old_template)
    template_locations(original)  # Refuse unknown edits in the historical template.
    delivery = Delivery(store, api)
    file_id = delivery.ensure_file(TEMPLATE_KEY, {'name': 'DemoLabs Formats — русский шаблон с пресс-релизом', 'parents': [folder]}, old_template)
    api.private(file_id)
    doc = api.document(file_id)
    names = [t['tabProperties']['title'] for t in doc['tabs']]
    if names == ['RU', 'EN', 'DE']:
        template_locations(doc)
        api.call('POST', DOCS+'/'+file_id+':batchUpdate', {
            'writeControl': {'requiredRevisionId': doc['revisionId']},
            'requests': [{'deleteTab': {'tabId': t['tabProperties']['tabId']}} for t in reversed(doc['tabs'][1:])]})
        doc = api.document(file_id)
    assert [t['tabProperties']['title'] for t in doc['tabs']] == ['RU']
    tab = doc['tabs'][0]; tab_id = tab['tabProperties']['tabId']
    text = ''.join(paragraph_text(p) for p in paragraphs(tab))
    if marker('RU', 'press_title') not in text:
        # Existing RU content must be exactly the copied historical template.
        old_text = ''.join(paragraph_text(p) for p in paragraphs(original['tabs'][0]))
        if text != old_text:
            raise ValueError('Неизвестная правка нового шаблона')
        start = tab['documentTab']['body']['content'][-1]['endIndex'] - 1
        addition = '\n'+RULE_MARKER+'\n'+RUSSIAN_TITLES[-1]+'\n'
        rows = press_template_lines()
        addition += ''.join(value+'\n' for value, _ in rows)
        requests = [{'insertText': {'location': {'tabId': tab_id, 'index': start}, 'text': addition}}]
        heading_start = start+utf16('\n'+RULE_MARKER+'\n')
        requests.append({'updateParagraphStyle': {'range': {'tabId': tab_id, 'startIndex': heading_start, 'endIndex': heading_start+utf16(RUSSIAN_TITLES[-1])},
                         'paragraphStyle': {'namedStyleType': 'HEADING_2'}, 'fields': 'namedStyleType'}})
        requests.append({'updateTextStyle': {'range': {'tabId': tab_id, 'startIndex': heading_start, 'endIndex': heading_start+utf16(RUSSIAN_TITLES[-1])},
                         'textStyle': {'bold': True, 'italic': False}, 'fields': 'bold,italic'}})
        offset = heading_start+utf16(RUSSIAN_TITLES[-1]+'\n')
        for value, style in rows:
            span = {'tabId': tab_id, 'startIndex': offset, 'endIndex': offset+utf16(value)}
            requests.extend([
                {'updateParagraphStyle': {'range': span, 'paragraphStyle': {'namedStyleType': 'NORMAL_TEXT'}, 'fields': 'namedStyleType'}},
                {'updateTextStyle': {'range': span, 'textStyle': {'bold': style == 'bold', 'italic': style == 'italic'}, 'fields': 'bold,italic'}}])
            offset += utf16(value+'\n')
        api.call('POST', DOCS+'/'+file_id+':batchUpdate', {'writeControl': {'requiredRevisionId': doc['revisionId']}, 'requests': requests})
        doc = api.document(file_id)
    # A real horizontal rule is inserted once through Docs UI. No fake Unicode line.
    text = ''.join(paragraph_text(p) for p in paragraphs(doc['tabs'][0]))
    ready = RULE_MARKER not in text
    if ready:
        check_layout(doc); template_locations(doc)
    return {'template_id': file_id, 'url': 'https://docs.google.com/document/d/'+file_id+'/edit',
            'needs_horizontal_rule': not ready, 'rule_marker': RULE_MARKER}
