"""Только Python len и точные границы письма. Без сетевых вызовов."""
from dataclasses import dataclass, field

from formats.text_requirements import EMAIL_BOUNDARIES, LEGACY_EMAIL_BOUNDARIES, LENGTH_LIMITS, Language


@dataclass(frozen=True)
class LanguageTexts:
    """Финальные тексты одного языка, без служебных заголовков и меток.

    Пост хранится целиком с заголовком и CTA. Баннер тоже хранится целиком:
    деление его на предложения или строки не является условием приёмки.
    Это внутреннее представление для подсчёта и хранения, не формат ответа AI.
    """
    email_header: str
    email_preheader: str
    email_body: str
    telegram: str
    instagram: str
    push_first: str
    push_second: str
    banner: str
    # Empty defaults allow reading immutable historical payloads without migration.
    press_title: str = ''
    press_lead: str = ''
    press_intro: str = ''
    press_heading_one: str = ''
    press_body_one: str = ''
    press_heading_two: str = ''
    press_body_two: str = ''
    press_quote: str = ''
    email_header_2: str = ''
    email_preheader_2: str = ''
    email_header_3: str = ''
    email_preheader_3: str = ''
    emphasis: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class TextIssue:
    language: Language
    field: str
    kind: str
    actual_length: int
    minimum: int | None = None
    maximum: int | None = None
    required_text: str | None = None

    def __str__(self):
        measured = f"{self.language}: поле {self.field}, фактическая длина {self.actual_length}."
        if self.kind == "length":
            return f"{measured} Требуется {self.minimum}–{self.maximum} символов включительно."
        position = "начинаться" if self.kind == "start" else "заканчиваться"
        return f"{measured} Текст должен {position} точно строкой «{self.required_text}»."


class InvalidTexts(ValueError):
    def __init__(self, issues: tuple[TextIssue, ...]):
        self.issues = issues
        super().__init__("\n".join(map(str, issues)))


def validate_texts(language: Language, texts: LanguageTexts, *, legacy=False) -> tuple[TextIssue, ...]:
    """Собрать все измеренные ошибки, не меняя ни одного символа.

    Неподдерживаемый язык — ошибка вызывающего кода (KeyError), а не новая
    редакционная проверка. Типы полей задаются внутренним Python-интерфейсом.
    """
    boundary = (LEGACY_EMAIL_BOUNDARIES if legacy else EMAIL_BOUNDARIES)[language]
    issues = []
    for field, bounds in LENGTH_LIMITS.items():
        length = len(getattr(texts, field))
        if not bounds.minimum <= length <= bounds.maximum:
            issues.append(TextIssue(language, field, "length", length, bounds.minimum, bounds.maximum))
    for kind, required, matches in (
        ("start", boundary.greeting, texts.email_body.startswith(boundary.greeting)),
        ("end", boundary.signature, texts.email_body.endswith(boundary.signature)),
    ):
        if not matches:
            issues.append(TextIssue(language, "email_body", kind, len(texts.email_body), required_text=required))
    return tuple(issues)


def accept_texts(language: Language, texts: LanguageTexts, *, legacy=False) -> LanguageTexts:
    """Вернуть тот же неизменяемый объект либо ошибки для следующей попытки."""
    issues = validate_texts(language, texts, legacy=legacy)
    if issues:
        raise InvalidTexts(issues)
    return texts
