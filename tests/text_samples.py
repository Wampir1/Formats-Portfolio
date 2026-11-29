"""Фиксированные синтетические примеры. Не результат AI и не новость владельца."""
from formats.text_requirements import EMAIL_BOUNDARIES, LEGACY_EMAIL_BOUNDARIES
from formats.text_validation import LanguageTexts


def sized_text(length):
    # Python len: пробел, CRLF, составной эмодзи, флаг, разложенный акцент, tab.
    prefix = " \r\n👩‍💻🇩🇪e\u0301\t"
    assert len(prefix) == 11
    return prefix + "я" * (length - len(prefix))


def sample_texts(language, *, legacy=False):
    boundary = (LEGACY_EMAIL_BOUNDARIES if legacy else EMAIL_BOUNDARIES)[language]
    return LanguageTexts(
        email_header="📣 LegacyLabs",
        email_preheader="✨ RU / EN / DE",
        email_header_2='📣 Второй хедер', email_preheader_2='✨ Второй прехедер',
        email_header_3='📣 Третий хедер', email_preheader_3='✨ Третий прехедер',
        email_body=boundary.greeting + "\r\n\nLegacyLabs: e\u0301, ё, 👩‍💻.  \n\n" + boundary.signature,
        telegram="📣 LegacyLabs\n\n" + sized_text(610) + "\nCTA 🎉 ",
        instagram="📣 LegacyLabs\n\n" + sized_text(310) + "\nCTA 🎉 ",
        push_first="📣 LegacyLabs",
        push_second="LegacyLabs 🎉 ",
        banner=' LegacyLabs\r\n\n«e\u0301» 👩‍💻.\tCTA 🎉  ',
        press_title='DemoLabs представляет учебное обновление',
        press_lead='Учебный лид без нового фактического сообщения.',
        press_intro='Учебный вводный абзац.',
        press_heading_one='Как работает обновление', press_body_one='Учебное описание работы.',
        press_heading_two='Применение для клиента', press_body_two='Учебное описание применения.',
        press_quote='«Учебная цитата представителя», – представитель DemoLabs.',
    )
