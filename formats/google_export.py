"""Доставка сохранённых строк через собственный шаблон, без AI и правки текста."""
import hashlib
import json
import urllib.parse
from dataclasses import asdict

from formats.google_oauth import GoogleError, request_json
from formats.text_requirements import LANGUAGES, LEGACY_LANGUAGES
from formats.press_release import ABOUT_TEXT, ABOUT_TITLE, PRESS_FIELDS
from formats.text_validation import accept_texts
from formats.formatting import EXTRA_EMAIL_FIELDS, field_text, style_segments

DRIVE = 'https://www.googleapis.com/drive/v3'
DOCS = 'https://docs.googleapis.com/v1/documents'
TITLES = {
    'RU': ('Письмо', 'Пост для Telegram', 'Пост для Instagram', 'Пуш-уведомление', 'Текст на баннер'),
    'EN': ('Email', 'Telegram post', 'Instagram post', 'Push notification', 'Banner copy'),
    'DE': ('E-Mail', 'Telegram-Beitrag', 'Instagram-Beitrag', 'Push-Nachricht', 'Bannertext'),
}
FIELDS = ('email_header', 'email_preheader', 'email_body', 'telegram', 'instagram', 'push_first', 'push_second', 'banner')
RUSSIAN_FIELDS = FIELDS + PRESS_FIELDS
EDITORIAL_FIELDS = FIELDS[:2] + EXTRA_EMAIL_FIELDS + FIELDS[2:] + PRESS_FIELDS
RUSSIAN_TITLES = TITLES['RU'] + ('Пресс-релиз',)
TEMPLATE_KEY = 'template:ru-press:v1'


def document_profile(document):
    """The old three-tab template is retained only for historical deliveries."""
    names = [tab['tabProperties']['title'] for tab in document.get('tabs', [])]
    if names == list(LANGUAGES):
        text = ''.join(paragraph_text(p) for p in paragraphs(document['tabs'][0]))
        fields = EDITORIAL_FIELDS if marker('RU', 'email_header_2') in text else RUSSIAN_FIELDS
        return LANGUAGES, {'RU': RUSSIAN_TITLES}, fields
    return LEGACY_LANGUAGES, TITLES, FIELDS


def field_groups(fields):
    groups = (tuple(f for f in fields if f.startswith('email_')), ('telegram',),
              ('instagram',), ('push_first', 'push_second'), ('banner',))
    return groups + ((PRESS_FIELDS,) if 'press_title' in fields else ())


def marker(language, field):
    return '{{FORMATS_' + language + '_' + field + '}}'


def utf16(text):
    return len(text.encode('utf-16-le')) // 2


def paragraphs(tab):
    return [item['paragraph'] for item in tab['documentTab']['body']['content'] if 'paragraph' in item]


def paragraph_text(paragraph):
    return ''.join(element.get('textRun', {}).get('content', '') for element in paragraph.get('elements', []))


def rule_segments(tab):
    """Текст по обе стороны настоящих линий, без зависимости от textRun."""
    segments = ['']
    for p in paragraphs(tab):
        for element in p.get('elements', []):
            if 'horizontalRule' in element:
                segments.append('')
            elif 'textRun' in element:
                segments[-1] += element['textRun']['content']
    return segments


def check_layout(document):
    tabs = document.get('tabs', [])
    languages, titles, fields = document_profile(document)
    if [tab['tabProperties']['title'] for tab in tabs] != list(languages) or any(tab.get('childTabs') for tab in tabs):
        raise ValueError('Неверные вкладки документа')
    for language, tab in zip(languages, tabs):
        ps = paragraphs(tab)
        headings = [paragraph_text(p).removesuffix('\n') for p in ps if p.get('paragraphStyle', {}).get('namedStyleType') == 'HEADING_2']
        if headings != list(titles[language]):
            raise ValueError('Неверные заголовки второго уровня')
        # A true Google Docs horizontalRule, not a line of Unicode characters.
        positions = [i for i, p in enumerate(ps) for e in p.get('elements', []) if 'horizontalRule' in e]
        heading_positions = [i for i, p in enumerate(ps) if p.get('paragraphStyle', {}).get('namedStyleType') == 'HEADING_2']
        count = len(titles[language]) - 1
        if len(positions) != count or not all(heading_positions[i] < positions[i] < heading_positions[i+1] for i in range(count)):
            raise ValueError('Нужны настоящие горизонтальные разделители между разделами')
    return tabs


def template_locations(document):
    tabs = check_layout(document)
    languages, _, fields = document_profile(document)
    locations = {}
    for language, tab in zip(languages, tabs):
        tab_id = tab['tabProperties']['tabId']
        text = ''.join(paragraph_text(p) for p in paragraphs(tab))
        groups = field_groups(fields)
        segments = rule_segments(tab)
        for segment, group in zip(segments, groups):
            if any(marker(language, field) not in segment for field in group):
                raise ValueError('Линия должна находиться после всех полей своего раздела')
        for field in fields:
            value = marker(language, field)
            if text.count(value) != 1:
                raise ValueError('Шаблон должен содержать каждую метку ровно один раз')
            # A placeholder may be split into text runs by Google Docs.
            found = []
            for p in paragraphs(tab):
                runs = p.get('elements', [])
                content = paragraph_text(p)
                if value in content:
                    start = next(e['startIndex'] for e in runs if 'textRun' in e)
                    found.append((start + utf16(content[:content.index(value)]), utf16(value)))
            if len(found) != 1:
                raise ValueError('Метка шаблона не найдена')
            locations[(language, field)] = (tab_id, *found[0])
    return locations


def fill_requests(document, texts):
    locations = template_locations(document)
    languages, _, fields = document_profile(document)
    requests = []
    # Replace by explicit ranges from the end. Text resembling another placeholder
    # remains literal; replaceAllText would accidentally modify accepted strings.
    for language in languages:
        accepted = accept_texts(language, texts[language], legacy=languages == LEGACY_LANGUAGES)
        entries = [(locations[(language, field)], getattr(accepted, field)) for field in fields]
        for (tab_id, start, size), value in sorted(entries, key=lambda e: e[0][1], reverse=True):
            requests.append({'deleteContentRange': {'range': {'tabId': tab_id, 'startIndex': start, 'endIndex': start + size}}})
            if value:
                requests.append({'insertText': {'location': {'tabId': tab_id, 'index': start}, 'text': value}})
    return requests


def verify_export(template, document, texts):
    tabs = check_layout(document)
    languages, titles, fields = document_profile(template)
    if [t['tabProperties']['title'] for t in document['tabs']] != list(languages):
        raise ValueError('Документ и шаблон разных версий')
    template_locations(template)
    for language, source, tab in zip(languages, template['tabs'], tabs):
        # Simultaneous replacement, so accepted placeholder-like text stays intact.
        import re
        mapping = {marker(language, f): getattr(texts[language], f) for f in fields}
        expected = [re.sub('|'.join(map(re.escape, mapping)), lambda m: mapping[m[0]], segment) for segment in rule_segments(source)]
        actual = rule_segments(tab)
        if expected != actual:
            raise ValueError('Прочитанные тексты отличаются от сохранённых')
    return {'tabs': list(languages), 'headings_per_tab': len(titles['RU']), 'horizontal_rules_per_tab': len(titles['RU'])-1, 'exact_text': True}


def final_ranges(template, document, texts):
    locations = template_locations(template)
    languages, _, fields = document_profile(template)
    result = {}
    for language, tab in zip(languages, document['tabs']):
        delta = 0
        for field in sorted(fields, key=lambda f: locations[language, f][1]):
            _, start, old_size = locations[language, field]
            size = utf16(getattr(texts[language], field))
            result[language, field] = {'tabId': tab['tabProperties']['tabId'], 'startIndex': start+delta, 'endIndex': start+delta+size}
            delta += size-old_size
    if 'email_header_2' in fields:
        for p in paragraphs(document['tabs'][0]):
            if paragraph_text(p).removesuffix('\n') == ABOUT_TEXT:
                start = next(e['startIndex'] for e in p['elements'] if 'textRun' in e)
                result['RU', 'company_about'] = {'tabId': document['tabs'][0]['tabProperties']['tabId'], 'startIndex': start, 'endIndex': start+utf16(ABOUT_TEXT)}
    return result


def russian_style_requests(template, document, texts):
    """Apply true Docs styles to exact field ranges, never edit accepted text."""
    if document_profile(document)[0] != LANGUAGES:
        return []
    ranges = final_ranges(template, document, texts)
    result = []
    fields = document_profile(template)[2]
    for field in fields + (('company_about',) if 'email_header_2' in fields else ()):
        span = ranges['RU', field]
        if span['startIndex'] == span['endIndex']:
            continue
        style = {'bold': field in ('press_title', 'press_heading_one', 'press_heading_two'),
                 'italic': field in ('press_lead', 'press_quote')}
        result.append({'updateTextStyle': {'range': span, 'textStyle': style, 'fields': 'bold,italic'}})
        for start, end, bold, italic in style_segments(texts['RU'], field):
            if bold and field not in ('press_title', 'press_heading_one', 'press_heading_two'):
                value = field_text(texts['RU'], field)
                result.append({'updateTextStyle': {'range': dict(span, startIndex=span['startIndex']+utf16(value[:start]), endIndex=span['startIndex']+utf16(value[:end])),
                                                  'textStyle': {'bold': True}, 'fields': 'bold'}})
    for p in paragraphs(document['tabs'][0]):
        text = paragraph_text(p).removesuffix('\n')
        if p.get('paragraphStyle', {}).get('namedStyleType') == 'HEADING_2' or text in ('Лид', 'Пресс-релиз', ABOUT_TITLE):
            start = next(e['startIndex'] for e in p['elements'] if 'textRun' in e)
            result.append({'updateTextStyle': {'range': {'tabId': document['tabs'][0]['tabProperties']['tabId'], 'startIndex': start, 'endIndex': start+utf16(text)},
                                             'textStyle': {'bold': True, 'italic': False}, 'fields': 'bold,italic'}})
    return result


def verify_russian_styles(template, document, texts):
    if document_profile(document)[0] != LANGUAGES:
        return {}
    ranges = final_ranges(template, document, texts)
    def check(span, expected):
        covered = 0
        for p in paragraphs(document['tabs'][0]):
            for e in p['elements']:
                if 'textRun' not in e:
                    continue
                start = e['startIndex']; end = start+utf16(e['textRun'].get('content', ''))
                overlap = max(0, min(end, span['endIndex'])-max(start, span['startIndex']))
                if overlap:
                    # Docs may extend text styles to the adjacent paragraph newline.
                    # Its style is invisible; still count it for complete text coverage.
                    visible_end = start+utf16(e['textRun'].get('content', '').rstrip('\n'))
                    visible_overlap = max(0, min(visible_end, span['endIndex'])-max(start, span['startIndex']))
                    if visible_overlap and any(bool(e['textRun'].get('textStyle', {}).get(k, False)) != v for k, v in expected.items()):
                        raise ValueError('Оформление пресс-релиза не совпало с образцом')
                    covered += overlap
        if covered != span['endIndex']-span['startIndex']:
            raise ValueError('Не прочитан полный текст оформленного поля')
    fields = document_profile(template)[2]
    for field in fields + (('company_about',) if 'email_header_2' in fields else ()):
        value = field_text(texts['RU'], field);span = ranges['RU', field]
        for start, end, bold, italic in style_segments(texts['RU'], field):
            check({'startIndex': span['startIndex']+utf16(value[:start]), 'endIndex': span['startIndex']+utf16(value[:end])}, {'bold': bold, 'italic': italic})
    for p in paragraphs(document['tabs'][0]):
        text = paragraph_text(p).removesuffix('\n')
        if p.get('paragraphStyle', {}).get('namedStyleType') == 'HEADING_2' or text in ('Лид', 'Пресс-релиз', ABOUT_TITLE):
            start = next(e['startIndex'] for e in p['elements'] if 'textRun' in e)
            check({'startIndex': start, 'endIndex': start+utf16(text)}, {'bold': True, 'italic': False})
    result = {'press_lead_italic': True, 'press_quote_italic': True, 'press_headings_bold': True, 'section_headings_bold': True}
    if 'email_header_2' in fields:
        result.update(email_pairs=3, emphasis_exact=True)
    return result


class GoogleAPI:
    def __init__(self, oauth, transport=request_json):
        self.oauth = oauth
        self.transport = transport
        self.token = None

    def call(self, method, url, body=None):
        if self.token is None:
            self.token = self.oauth.access_token()
        return self.transport(method, url, body, {'Authorization': 'Bearer ' + self.token})

    def document(self, file_id):
        return self.call('GET', DOCS + '/' + file_id + '?includeTabsContent=true')

    def private(self, file_id):
        result = self.call('GET', DRIVE + '/files/' + file_id + '/permissions?fields=permissions(type,role),nextPageToken')
        if result.get('nextPageToken') or not result.get('permissions') or any(p != {'type': 'user', 'role': 'owner'} for p in result['permissions']):
            raise ValueError('Файл должен быть частным, только у владельца')


class Delivery:
    def __init__(self, store, api):
        self.store, self.api = store, api

    def ensure_file(self, key, metadata, source=None):
        """Не повторять неоднозначный create/copy. Сначала искать исходный файл.

        Google Docs не поддерживает заранее заданный ID нового документа.
        Маркер сохраняется до запроса; после сбоя повтор только восстанавливает
        существующий файл. Если Google ещё не вернул его в поиске, ждём следующей
        доставки. Это предпочтительнее второго файла.
        """
        with self.store.connection(True) as db:
            row = db.execute('SELECT * FROM google_files WHERE key=?', (key,)).fetchone()
            fresh = row is None
            if fresh:
                import uuid
                tag = str(uuid.uuid4())
                db.execute('INSERT INTO google_files(key,tag) VALUES (?,?)', (key, tag))
            else:
                tag = row['tag']
                if row['file_id']:
                    return row['file_id']
        query = "trashed=false and appProperties has { key='formats_delivery' and value='" + tag + "' }"
        found = self.api.call('GET', DRIVE + '/files?' + urllib.parse.urlencode({'q': query, 'fields': 'files(id),nextPageToken', 'spaces': 'drive'}))
        files = found.get('files', [])
        if len(files) > 1 or found.get('nextPageToken'):
            raise ValueError('Обнаружен неоднозначный результат доставки')
        if files:
            file_id = files[0]['id']
        elif fresh:
            body = dict(metadata, appProperties={'formats_delivery': tag})
            url = DRIVE + ('/files/' + source + '/copy' if source else '/files')
            file_id = self.api.call('POST', url + '?fields=id', body)['id']
        else:
            raise GoogleError()  # Never recopy after an ambiguous response.
        with self.store.connection(True) as db:
            db.execute('UPDATE google_files SET file_id=? WHERE key=?', (file_id, key))
        return file_id

    def export(self, job_id, template_id, folder_id):
        from formats import news_prefix
        texts = self.store.accepted_texts(job_id)
        prefix = self.store.news_prefix(job_id)
        self.api.private(folder_id)
        self.api.private(template_id)
        template = self.api.document(template_id)
        if list(texts) != list(document_profile(template)[0]):
            raise ValueError('Сначала сохранить полный проверенный набор')
        template_locations(template)
        brand = 'DemoLabs' if document_profile(template)[0] == LANGUAGES else 'LegacyLabs'
        name = ((prefix['title'] or 'Новость') + ' – материалы ' + job_id[:8]
                if prefix is not None else brand + ' – материалы ' + job_id[:8])
        file_id = self.ensure_file('job:' + job_id, {'name': name, 'parents': [folder_id]}, template_id)
        current = self.api.document(file_id)
        ordinary, offset = news_prefix.view(current, prefix)
        # A completed batch or a crash after it needs no second insertion.
        try:
            verified = verify_export(template, ordinary, texts)
        except ValueError:
            requests = news_prefix.shift_indices(fill_requests(ordinary, texts), offset)
            self.api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {
                'writeControl': {'requiredRevisionId': current['revisionId']}, 'requests': requests})
            current = self.api.document(file_id)
            ordinary, offset = news_prefix.view(current, prefix)
            verified = verify_export(template, ordinary, texts)
        if document_profile(template)[0] == LANGUAGES:
            # Retry after a lost styling response is safe and uses the same file.
            try:
                presentation = verify_russian_styles(template, ordinary, texts)
            except ValueError:
                self.api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {
                    'writeControl': {'requiredRevisionId': current['revisionId']},
                    'requests': news_prefix.shift_indices(russian_style_requests(template, ordinary, texts), offset)})
                current = self.api.document(file_id)
                ordinary, offset = news_prefix.view(current, prefix)
                verified = verify_export(template, ordinary, texts)
                presentation = verify_russian_styles(template, ordinary, texts)
            verified.update(presentation)
        if prefix is not None:
            requests = news_prefix.insertion_requests(current, prefix) if not offset else []
            if offset:
                try:
                    news_prefix.verify(current, prefix)
                except ValueError:
                    requests = news_prefix.style_requests(current, prefix)
            if requests:
                self.api.call('POST', DOCS + '/' + file_id + ':batchUpdate', {
                    'writeControl': {'requiredRevisionId': current['revisionId']}, 'requests': requests})
                current = self.api.document(file_id)
            ordinary, _ = news_prefix.view(current, prefix)
            verified.update(verify_export(template, ordinary, texts))
            verified.update(verify_russian_styles(template, ordinary, texts))
            verified.update(news_prefix.verify(current, prefix))
        self.api.private(file_id)
        with self.store.connection(True) as db:
            db.execute('UPDATE google_files SET verified=1 WHERE key=?', ('job:' + job_id,))
        payload = json.dumps({lang: asdict(t) for lang, t in texts.items()}, ensure_ascii=False).encode()
        return dict(verified, document_id=file_id, url='https://docs.google.com/document/d/' + file_id + '/edit', texts_sha256=hashlib.sha256(payload).hexdigest())
