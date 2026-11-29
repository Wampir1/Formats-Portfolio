from dataclasses import asdict, replace
import unicodedata

import pytest

from formats.text_requirements import EMAIL_BOUNDARIES, LEGACY_LANGUAGES as LANGUAGES, model_requirements
from formats.text_validation import InvalidTexts, accept_texts, validate_texts
from text_samples import sample_texts, sized_text

# Независимые ожидаемые границы: изменение рабочих констант не меняет ожидания.
BOUNDARIES = [
    ("email_header", 0, 70, (69, 70, 71)),
    ("email_preheader", 0, 70, (69, 70, 71)),
    ("telegram", 600, 900, (599, 600, 900, 901)),
    ("instagram", 300, 500, (299, 300, 500, 501)),
    ("push_first", 0, 26, (25, 26, 27)),
    ("push_second", 0, 78, (77, 78, 79)),
]
LENGTH_CASES = [
    pytest.param(language, field, minimum, maximum, length,
                 id=f"{language}-{field}-{length}")
    for language in LANGUAGES
    for field, minimum, maximum, values in BOUNDARIES
    for length in values
]


@pytest.mark.parametrize("language,field,minimum,maximum,length", LENGTH_CASES)
def test_length_boundaries(language, field, minimum, maximum, length):
    original = sample_texts(language)
    texts = replace(original, **{field: sized_text(length)})
    before = asdict(texts)
    issues = validate_texts(language, texts)
    assert asdict(texts) == before
    if minimum <= length <= maximum:
        assert issues == ()
        assert accept_texts(language, texts) is texts
    else:
        assert len(issues) == 1
        issue = issues[0]
        assert (issue.language, issue.field, issue.kind) == (language, field, "length")
        assert (issue.actual_length, issue.minimum, issue.maximum) == (length, minimum, maximum)
        assert language in str(issue) and field in str(issue)
        assert str(length) in str(issue) and f"{minimum}–{maximum}" in str(issue)
        with pytest.raises(InvalidTexts) as error:
            accept_texts(language, texts)
        assert error.value.issues == issues
        assert str(error.value) == str(issue)


@pytest.mark.parametrize("language", LANGUAGES)
def test_fixed_translations_and_unchanged_acceptance(language):
    expected = {
        "RU": ("Уважаемый #NAME!", "С уважением, команда DemoLabs"),
        "EN": ("Dear #NAME!", "Kind regards, the LegacyLabs team"),
        "DE": ("Sehr geehrte/r #NAME!", "Mit freundlichen Grüßen, Ihr LegacyLabs-Team"),
    }
    texts = sample_texts(language)
    assert (EMAIL_BOUNDARIES[language].greeting, EMAIL_BOUNDARIES[language].signature) == expected[language]
    assert texts.email_body.startswith(expected[language][0])
    assert texts.email_body.endswith(expected[language][1])
    before = asdict(texts)
    assert accept_texts(language, texts) is texts
    assert asdict(texts) == before
    assert unicodedata.normalize("NFC", texts.email_body) != texts.email_body
    assert texts.telegram != texts.telegram.strip()


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("change,kind", [
    ("missing_greeting", "start"), ("missing_signature", "end"),
    ("leading_space", "start"), ("trailing_newline", "end"),
    ("name", "start"), ("brand", "end"),
    ("greeting_punctuation", "start"), ("signature_punctuation", "end"),
])
def test_exact_required_strings(language, change, kind):
    texts = sample_texts(language)
    boundary = EMAIL_BOUNDARIES[language]
    body = texts.email_body
    changes = {
        "missing_greeting": body[len(boundary.greeting):],
        "missing_signature": body[:-len(boundary.signature)],
        "leading_space": " " + body,
        "trailing_newline": body + "\n",
        "name": body.replace("#NAME", "#name"),
        "brand": body.replace("DemoLabs", "Demolabs") if language == 'RU' else body.replace("LegacyLabs", "Legacylabs"),
        "greeting_punctuation": body.replace(boundary.greeting, boundary.greeting[:-1]),
        "signature_punctuation": body + ".",
    }
    changed = replace(texts, email_body=changes[change])
    issues = validate_texts(language, changed)
    assert len(issues) == 1
    issue = issues[0]
    expected = boundary.greeting if kind == "start" else boundary.signature
    assert (issue.language, issue.field, issue.kind) == (language, "email_body", kind)
    assert issue.actual_length == len(changed.email_body)
    assert issue.required_text == expected
    assert language in str(issue) and "email_body" in str(issue)
    assert str(len(changed.email_body)) in str(issue) and expected in str(issue)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("layout", ["move_emoji", "no_emoji", "extra_emoji", "paragraphs", "sentences", "push_newline"])
def test_layout_is_not_an_acceptance_rule(language, layout):
    texts = sample_texts(language)
    changed = {
        "move_emoji": replace(texts, telegram=texts.telegram[1:] + texts.telegram[0],
                              instagram=texts.instagram[1:] + texts.instagram[0]),
        "no_emoji": replace(texts, email_header="plain", email_preheader="plain",
                            telegram="a" * 700, instagram="a" * 400,
                            push_first="plain", push_second="plain"),
        "extra_emoji": replace(texts, telegram="a🎉🎉" * 250, instagram="a🎉🎉" * 120),
        "paragraphs": replace(texts, telegram=texts.telegram.replace("\n", " "),
                              instagram=texts.instagram.replace("\n", " "),
                              email_body=texts.email_body.replace("\n", " ")),
        "sentences": replace(texts, telegram=("x." * 350), instagram=("x." * 200), banner="x. x. x."),
        "push_newline": replace(texts, push_first="a\nb", push_second="a\n\nb"),
    }[layout]
    assert changed != texts
    if layout in ("move_emoji", "paragraphs"):
        assert len(changed.telegram) == len(texts.telegram)
        assert len(changed.instagram) == len(texts.instagram)
    assert accept_texts(language, changed) is changed


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_extra_minimum_or_body_banner_limit(language):
    boundary = EMAIL_BOUNDARIES[language]
    texts = replace(sample_texts(language), email_header="", email_preheader="",
                    push_first="", push_second="", banner="",
                    email_body=boundary.greeting + boundary.signature)
    assert accept_texts(language, texts) is texts
    long_texts = replace(texts, email_body=boundary.greeting + "x\n" * 10000 + boundary.signature,
                         banner="🎉\n" * 10000)
    assert accept_texts(language, long_texts) is long_texts


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("field,maximum", [("telegram", 900), ("instagram", 500)])
def test_post_title_cta_and_linebreaks_are_counted(language, field, maximum):
    title, cta = "📣 Title\n", "\nCTA 🎉"
    body = "x" * (maximum + 1 - len(title) - len(cta))
    assert len(body) <= maximum
    texts = replace(sample_texts(language), **{field: title + body + cta})
    issue, = validate_texts(language, texts)
    assert issue.field == field and issue.actual_length == maximum + 1


@pytest.mark.parametrize("language", LANGUAGES)
def test_all_errors_are_reported_without_text_changes(language):
    texts = replace(sample_texts(language), email_header=sized_text(71), email_preheader=sized_text(71),
                    telegram=sized_text(599), instagram=sized_text(501),
                    push_first=sized_text(27), push_second=sized_text(79), email_body="wrong")
    before = asdict(texts)
    issues = validate_texts(language, texts)
    assert len(issues) == 8
    assert all(issue.language == language for issue in issues)
    assert asdict(texts) == before


def test_python_codepoints_include_whitespace_and_composite_emoji():
    assert len("👩‍💻") == 3 and len("🇩🇪") == 2 and len("e\u0301") == 2
    assert len(" \r\n\t") == 4
    texts = replace(sample_texts("RU"), email_header=sized_text(71))
    issue, = validate_texts("RU", texts)
    assert issue.actual_length == 71
    assert len(texts.email_header.encode("utf-8")) > 71


def test_model_requirements_include_shared_limits_and_editorial_rules():
    instructions = model_requirements()
    for field, minimum, maximum, _ in BOUNDARIES:
        assert f"{field}: {minimum}–{maximum}" in instructions
    for boundary in (EMAIL_BOUNDARIES["RU"],):
        assert boundary.greeting in instructions and boundary.signature in instructions
    for required in ("Python len", "заголовок, основной текст и CTA", "Header/Preheader",
                     "одного эмодзи", "начале строк", "CTA заканчивается эмодзи",
                     "первый начинается с эмодзи, второй заканчивается эмодзи",
                     "Header и preheader письма каждый начинаются с эмодзи",
                     "Heading 2", "пять горизонтальных", "один короткий CTA",
                     "Новые факты не придумывай", "разбиение текста"):
        assert required in instructions
