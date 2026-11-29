"""Text and presentation are separate: lengths count only the final strings."""
from markupsafe import Markup, escape

EMAIL_VARIANTS = (('email_header', 'email_preheader'),
                  ('email_header_2', 'email_preheader_2'),
                  ('email_header_3', 'email_preheader_3'))
EXTRA_EMAIL_FIELDS = tuple(f for pair in EMAIL_VARIANTS[1:] for f in pair)
EMAIL_SUBJECT_FIELDS = frozenset(f for pair in EMAIL_VARIANTS for f in pair)
EDITORIAL_TEMPLATE_KEY = 'template:ru-editorial:v1'


def field_text(texts, field):
    if field == 'company_about':
        from formats.press_release import ABOUT_TEXT
        return ABOUT_TEXT
    return getattr(texts, field)


def short_dashes(value):
    # Applied before Python validation and persistence, never to accepted rows.
    return value.replace('\u2014', '\u2013')


def bold_spans(texts, field):
    """Literal phrases chosen by the model; ignore stale references, merge overlaps."""
    if field in EMAIL_SUBJECT_FIELDS:
        return []
    text = field_text(texts, field)
    spans = []
    phrases = texts.emphasis.get(field, [])
    if field == 'company_about' and not phrases:
        phrases = ['инструменты редакторской работы', 'демонстрационные проекты']
    for phrase in phrases:
        if not phrase:
            continue
        start = 0
        while (start := text.find(phrase, start)) >= 0:
            spans.append((start, start+len(phrase)))
            start += len(phrase)
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def style_segments(texts, field):
    text = field_text(texts, field)
    always_bold = field in ('press_title', 'press_heading_one', 'press_heading_two')
    italic = field in ('press_lead', 'press_quote')
    spans = [(0, len(text))] if always_bold and text else bold_spans(texts, field)
    result, cursor = [], 0
    for start, end in spans:
        if cursor < start:
            result.append((cursor, start, False, italic))
        result.append((start, end, True, italic)); cursor = end
    if cursor < len(text):
        result.append((cursor, len(text), False, italic))
    return result


def rich_text(texts, field):
    value = field_text(texts, field)
    result = Markup('')
    for start, end, bold, italic in style_segments(texts, field):
        part = escape(value[start:end])
        if bold: part = Markup('<strong>')+part+Markup('</strong>')
        if italic: part = Markup('<em>')+part+Markup('</em>')
        result += part
    return result


def rich_press_blocks(texts):
    from formats.press_release import press_blocks
    names = ('press_title', None, 'press_lead', None, 'press_intro',
             'press_heading_one', 'press_body_one', 'press_heading_two',
             'press_body_two', 'press_quote', None, 'company_about')
    return [rich_text(texts, name) if name else
            (Markup('<strong>')+escape(value)+Markup('</strong>') if style=='bold' else escape(value))
            for name,(value,style) in zip(names,press_blocks(texts))]
