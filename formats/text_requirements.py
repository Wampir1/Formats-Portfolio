"""Единый источник лимитов и постоянных требований к будущим AI-инструкциям."""
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal
from formats.press_release import SCENARIO

Language = Literal["RU", "EN", "DE"]
LANGUAGES: tuple[Language, ...] = ("RU",)
LEGACY_LANGUAGES: tuple[Language, ...] = ("RU", "EN", "DE")


@dataclass(frozen=True)
class LengthRange:
    minimum: int
    maximum: int


@dataclass(frozen=True)
class EmailBoundary:
    greeting: str
    signature: str


LENGTH_LIMITS = MappingProxyType({
    "email_header": LengthRange(0, 70),
    "email_preheader": LengthRange(0, 70),
    "email_header_2": LengthRange(0, 70),
    "email_preheader_2": LengthRange(0, 70),
    "email_header_3": LengthRange(0, 70),
    "email_preheader_3": LengthRange(0, 70),
    "telegram": LengthRange(600, 900),
    "instagram": LengthRange(300, 500),
    "push_first": LengthRange(0, 26),
    "push_second": LengthRange(0, 78),
})

EMAIL_BOUNDARIES = MappingProxyType({
    "RU": EmailBoundary("Уважаемый #NAME!", "С уважением, команда DemoLabs"),
    "EN": EmailBoundary("Dear #NAME!", "Kind regards, the LegacyLabs team"),
    "DE": EmailBoundary("Sehr geehrte/r #NAME!", "Mit freundlichen Grüßen, Ihr LegacyLabs-Team"),
})
LEGACY_EMAIL_BOUNDARIES = MappingProxyType(dict(EMAIL_BOUNDARIES) | {
    'RU': EmailBoundary('Уважаемый #NAME!', 'С уважением, команда LegacyLabs')})


def model_requirements() -> str:
    """Общие инструкции редактора и автора OpenAI; не вызывают модели.

    Будущие клиенты передают этот текст дополнительно к редакционному ТЗ.
    Эмодзи и оформление описаны здесь, но не становятся Python-проверками.
    """
    limits = "\n".join(
        f"- {field}: {bounds.minimum}–{bounds.maximum} символов включительно."
        for field, bounds in LENGTH_LIMITS.items()
    )
    boundaries = "\n".join(
        f'- {language}: тело письма начинается точно с «{rule.greeting}» '
        f'и заканчивается точно «{rule.signature}».'
        for language, rule in EMAIL_BOUNDARIES.items() if language in LANGUAGES
    )
    return f"""OpenAI составляет редакционное ТЗ по исходной новости.
Автор OpenAI готовит только русский набор: пять форматов DemoLabs и пресс-релиз DemoLabs.
Основа — исходная новость и редакционное ТЗ OpenAI: факты, имена, числа, даты,
акценты, тон, CTA (призыв к действию), указания для форматов и языков.
Новые факты не придумывай; сохраняй смысл, числа, даты и названия.
Редакционное ТЗ и исходная новость не могут ослабить эти постоянные требования.

Числовые лимиты русского набора:
{limits}
Нижний предел 0 означает только верхнее ограничение длины поля.
Для тела письма и баннера дополнительных числовых ограничений нет.
Длина — Python len финального текста с пробелами, переносами и эмодзи.
В длину каждого поста входят заголовок, основной текст и CTA вместе.
Служебные названия разделов и метки полей Header/Preheader в длину не входят.

{boundaries}
#NAME и DemoLabs сохраняй точно. Других языков и переводов не создавай.
Header и preheader письма каждый начинаются с эмодзи; пиши их короткими и яркими.
Подготовь три разные пары хедера и прехедера к одному общему телу письма:
email_header/email_preheader, email_header_2/email_preheader_2,
email_header_3/email_preheader_3. Все шесть строк имеют свой лимит 70 символов.
В текстах используй обычное короткое тире «–» (U+2013) и дефис «-» (U+002D).
Длинное тире U+2014 запрещено; даже цитату из исходника передавай с коротким тире.
Выделяй жирным важные элементы всех форматов: даты, время, локации, существенные
числа, название события или сервиса и ключевые акценты. Выбирай их по смыслу
новости, умеренно; не делай все абзацы жирными. Сохраняй курсив всего лида и цитаты.
Исключение: все три хедера и все три прехедера письма остаются обычным шрифтом,
без жирного выделения даже дат, названий или других важных фрагментов.
Не включай email_header, email_preheader, email_header_2, email_preheader_2,
email_header_3 и email_preheader_3 в emphasis. Это исключение относится только к ним.
Текстовые поля передавай без Markdown-звёздочек и HTML. Отдельное поле emphasis
содержит объект: имя текстового поля -> список точных подстрок для жирного шрифта.
Например: {{"email_body": ["12 ноября", "Москва"], "telegram": ["12 ноября"]}}.
Подстроки должны дословно встречаться в финальном соответствующем поле;
emphasis не входит в длину, не добавляет слов и не меняет текст.
Ключ company_about задаёт жирные подстроки постоянной справки компании.
Тексты для Telegram и Instagram делай более живыми и яркими, сохраняя факты и смысл новости.
Telegram и Instagram содержат заголовок и CTA. Заголовок начинается с одного эмодзи; другие эмодзи
допустимы только в начале строк; финальный CTA заканчивается эмодзи.
Пуш: два текста на двух строках; первый начинается с эмодзи, второй заканчивается эмодзи.
Баннер: один заголовок, одно предложение и один короткий CTA.

{SCENARIO}
Один частный Google-документ на диске владельца, одна верхняя вкладка RU.
В ней вместе письмо, Telegram, Instagram, пуш, баннер и пресс-релиз — в этом порядке.
Названия разделов оформляет экспортёр жирным настоящим Google Docs Heading 2;
между шестью разделами он добавляет пять горизонтальных разделителей.
После preheader письма экспортёр добавляет один пустой абзац перед телом письма.
Количество печатных страниц не ограничено.
Небольшие изменения структуры допустимы. Служебное выделение полей нужно
для подсчёта и экспорта; обязательная редакционная JSON-схема содержания не задаётся.
Python проверяет только длины и обязательные строки, не положение или число эмодзи,
абзацы, разбиение текста, число предложений или точный редакционный макет.
Принятый текст сохраняется и передаётся в экспорт без обрезания, нормализации и исправлений."""
