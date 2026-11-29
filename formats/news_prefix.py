"""Immutable rich News prefix; existing six-format template and text stay unchanged."""
import copy

from formats.google_export import paragraph_text, paragraphs, utf16


def segments(prefix):
    result = []
    if prefix['title']:
        result.append((prefix['title'], True, False))
        result.append(('\n', False, False))
    for paragraph in prefix['paragraphs']:
        result.extend((run['text'], run['bold'], run['italic']) for run in paragraph['runs'])
        result.append(('\n', False, False))
    result.append(('\n', False, False))
    return result


def text(prefix):
    return ''.join(value for value, _, _ in segments(prefix))


def shift_indices(value, delta):
    result = copy.deepcopy(value)

    def visit(item):
        if isinstance(item, dict):
            for key, val in item.items():
                if key in ('startIndex', 'endIndex', 'index') and type(val) is int:
                    item[key] = val + delta
                else:
                    visit(val)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(result)
    return result


def view(document, prefix):
    """Return the ordinary six-format view with original indices, plus prefix size."""
    if prefix is None:
        return document, 0
    expected = text(prefix)
    actual = ''.join(paragraph_text(p) for p in paragraphs(document['tabs'][0]))
    if not actual.startswith(expected):
        headings = [p for p in paragraphs(document['tabs'][0])
                    if p.get('paragraphStyle', {}).get('namedStyleType') == 'HEADING_2']
        if headings and headings[0]['elements'][0]['startIndex'] != 1:
            raise ValueError('An existing initial News prefix changed')
        return document, 0
    size = utf16(expected)
    boundary = 1 + size
    result = copy.deepcopy(document)
    content = []
    for item in result['tabs'][0]['documentTab']['body']['content']:
        start, end = item.get('startIndex', 0), item.get('endIndex', 0)
        if end <= 1:
            content.append(item)  # The leading Google Docs section break.
        elif start >= boundary:
            content.append(shift_indices(item, -size))
        elif start < 1 or end > boundary:
            raise ValueError('News prefix must end at a paragraph boundary')
    result['tabs'][0]['documentTab']['body']['content'] = content
    return result, size


def style_requests(document, prefix):
    tab_id = document['tabs'][0]['tabProperties']['tabId']
    span = {'tabId': tab_id, 'startIndex': 1, 'endIndex': 1 + utf16(text(prefix))}
    requests = [
        {'updateParagraphStyle': {'range': span, 'paragraphStyle': {
            'namedStyleType': 'NORMAL_TEXT', 'lineSpacing': 115,
            'spaceAbove': {'magnitude': 6, 'unit': 'PT'}, 'spaceBelow': {'magnitude': 0, 'unit': 'PT'}},
            'fields': 'namedStyleType,lineSpacing,spaceAbove,spaceBelow'}},
        {'updateTextStyle': {'range': span, 'textStyle': {'bold': False, 'italic': False,
            'weightedFontFamily': {'fontFamily': 'Arial'}, 'fontSize': {'magnitude': 11, 'unit': 'PT'}},
            'fields': 'bold,italic,weightedFontFamily,fontSize'}},
    ]
    start = 1
    for value, bold, italic in segments(prefix):
        end = start + utf16(value)
        if end > start:
            requests.append({'updateTextStyle': {'range': dict(span, startIndex=start, endIndex=end),
                'textStyle': {'bold': bold, 'italic': italic}, 'fields': 'bold,italic'}})
        start = end
    return requests


def insertion_requests(document, prefix):
    return [{'insertText': {'location': {'tabId': document['tabs'][0]['tabProperties']['tabId'], 'index': 1},
                            'text': text(prefix)}}] + style_requests(document, prefix)


def verify(document, prefix):
    _, size = view(document, prefix)
    if not size:
        raise ValueError('Initial News was not delivered exactly')
    actual = {}
    for p in paragraphs(document['tabs'][0]):
        for element in p.get('elements', []):
            run = element.get('textRun')
            if run is None:
                continue
            start = element['startIndex']
            if start > size:
                continue
            if p.get('paragraphStyle', {}).get('namedStyleType', 'NORMAL_TEXT') != 'NORMAL_TEXT':
                raise ValueError('Initial News paragraph style changed')
            raw = run.get('content', '').encode('utf-16-le')
            for offset in range(0, len(raw), 2):
                actual[start + offset // 2] = (raw[offset:offset+2], run.get('textStyle', {}))
    start = 1
    for value, bold, italic in segments(prefix):
        raw = value.encode('utf-16-le')
        for offset in range(0, len(raw), 2):
            pos = start + offset // 2
            item = actual.get(pos)
            if item is None or item[0] != raw[offset:offset+2]:
                raise ValueError('Initial News was not delivered exactly')
            if item[0] != b'\n\x00' and (bool(item[1].get('bold', False)) != bold or bool(item[1].get('italic', False)) != italic):
                raise ValueError('Initial News inline formatting changed')
        start += len(raw) // 2
    return {'news_exact': True, 'news_inline_formatting_exact': True}
