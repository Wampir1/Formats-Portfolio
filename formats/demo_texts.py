"""Фиксированные демонстрационные материалы. Написаны разработчиком, без AI."""
from formats.text_requirements import LEGACY_EMAIL_BOUNDARIES as EMAIL_BOUNDARIES
from formats.text_validation import LanguageTexts

COPY = {
    'RU': (
        '📣 Демонстрация Formats', '✨ Пять форматов на трёх языках',
        'Это демонстрационный пример LegacyLabs. Он показывает, как одна учебная новость превращается в письмо, посты, пуш и баннер. Все тексты подготовлены заранее и не описывают реальное событие.\n\nОткройте материалы и сравните русский, английский и немецкий варианты.',
        '📣 Как выглядит один комплект материалов\n\nFormats показывает учебную новость сразу в пяти форматах: письмо, пост для Telegram, пост для Instagram, пуш и баннер. В этом примере тексты написаны заранее, без обращения к моделям. Это демонстрация оформления и сохранения материалов, а не объявление реального события.\n\n📄 У каждого языка своя вкладка: RU, EN и DE. Внутри собраны все пять разделов, поэтому письмо и короткие сообщения удобно просмотреть вместе. Заголовки и разделители помогают находить нужный формат.\n\n🔎 Сравните формулировки, посмотрите на длину сообщений и переходите между вкладками. Учебный пример не требует регистрации на мероприятие и не обещает новых услуг.\n\nОткройте демонстрационный документ 📄',
        '📣 Пять форматов в одном примере\n\nЭто учебный комплект LegacyLabs: письмо, Telegram, Instagram, пуш и баннер. Тексты подготовлены заранее и не описывают реальное событие.\n\n📄 Русская, английская и немецкая версии находятся в отдельных вкладках одного документа. Можно сравнить формулировки и посмотреть, как выглядит каждый раздел.\n\nОткройте пример и изучите материалы 📄',
        '📣 Учебный пример', 'Посмотрите пять форматов в документе 📄',
        'Материалы LegacyLabs\nИзучите учебный комплект на трёх языках в одном документе.\nОткрыть пример',
    ),
    'EN': (
        '📣 A Formats demonstration', '✨ Five formats in three languages',
        'This is a LegacyLabs demonstration. It shows how one sample news item becomes an email, social posts, a push notification and banner copy. All texts were prepared in advance and do not describe a real event.\n\nOpen the materials and compare the Russian, English and German versions.',
        '📣 What a complete set of materials looks like\n\nFormats presents one sample news item in five formats: an email, a Telegram post, an Instagram post, a push notification and banner copy. These texts were written in advance without calling AI models. The example demonstrates layout and delivery; it is not an announcement of a real event.\n\n📄 Each language has its own tab: RU, EN and DE. All five sections sit together in each tab, making it easy to review the email alongside the shorter messages. Headings and dividers help you find the format you need.\n\n🔎 Compare the wording and move between the language tabs. This sample does not ask you to register for an event or promise new services.\n\nOpen the demonstration document 📄',
        '📣 Five formats in one example\n\nThis LegacyLabs sample includes an email, Telegram and Instagram posts, a push notification and banner copy. The texts were prepared in advance and do not describe a real event.\n\n📄 Russian, English and German versions appear in separate tabs of one document. Compare the wording and see how each section looks.\n\nOpen the example and explore the materials 📄',
        '📣 A sample to explore', 'See all five formats in one document 📄',
        'LegacyLabs materials\nExplore a sample set in three languages in one document.\nOpen the example',
    ),
    'DE': (
        '📣 Formats im Überblick', '✨ Fünf Formate in drei Sprachen',
        'Dies ist ein Demonstrationsbeispiel von LegacyLabs. Es zeigt, wie aus einer Übungsnachricht eine E-Mail, Beiträge, eine Push-Nachricht und ein Banner entstehen. Alle Texte wurden vorab erstellt und beschreiben kein reales Ereignis.\n\nÖffnen Sie die Materialien und vergleichen Sie die russische, englische und deutsche Fassung.',
        '📣 So sieht ein vollständiger Materialsatz aus\n\nFormats zeigt eine Übungsnachricht in fünf Formaten: E-Mail, Telegram-Beitrag, Instagram-Beitrag, Push-Nachricht und Bannertext. Diese Texte wurden vorab ohne KI-Modelle geschrieben. Das Beispiel zeigt die Gestaltung und Speicherung der Materialien und kündigt kein reales Ereignis an.\n\n📄 Jede Sprache hat einen eigenen Tab: RU, EN und DE. Darin stehen alle fünf Abschnitte zusammen. So lassen sich die E-Mail und die kürzeren Nachrichten bequem gemeinsam ansehen. Überschriften und Trennlinien helfen bei der Orientierung.\n\n🔎 Vergleichen Sie die Formulierungen und wechseln Sie zwischen den Sprachen. Das Beispiel verlangt keine Anmeldung zu einer Veranstaltung und verspricht keine neuen Leistungen.\n\nÖffnen Sie das Beispieldokument 📄',
        '📣 Fünf Formate in einem Beispiel\n\nDieses Übungsbeispiel von LegacyLabs enthält eine E-Mail, Telegram und Instagram-Beiträge, eine Push-Nachricht und einen Bannertext. Die Texte wurden vorab erstellt und beschreiben kein reales Ereignis.\n\n📄 Russische, englische und deutsche Fassungen stehen in eigenen Tabs eines Dokuments. Vergleichen Sie die Texte und die Gestaltung der Abschnitte.\n\nEntdecken Sie die Materialien 📄',
        '📣 Ein Übungsbeispiel', 'Alle fünf Formate in einem Dokument entdecken 📄',
        'Materialien von LegacyLabs\nEntdecken Sie ein Übungsbeispiel in drei Sprachen in einem Dokument.\nBeispiel öffnen',
    ),
}


def demo_texts(language):
    header, preheader, body, telegram, instagram, first, second, banner = COPY[language]
    boundary = EMAIL_BOUNDARIES[language]
    return LanguageTexts(header, preheader, boundary.greeting + '\n\n' + body + '\n\n' + boundary.signature,
                         telegram, instagram, first, second, banner)
