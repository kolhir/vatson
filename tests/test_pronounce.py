import re

import pytest

from watson.pronounce import prepare
from watson.speakable import to_speakable


@pytest.mark.parametrize(
    "text,want",
    [
        ("Тесты прошли", "Т+эсты прошли"),
        ("прогнал тестов десять", "прогнал т+эстов десять"),
        ("один тест упал", "один т+эст упал"),
        ("тестовый стенд", "т+эстовый стенд"),
        ("надо протестировать", "надо протэстировать"),
        ("тестирую сборку", "тэстирую сборку"),
        ("Пушить пока не стал", "П+ушить пока не стал"),
        ("Запушить?", "Зап+ушить?"),
        ("запушу после подтверждения", "зап+ушу после подтверждения"),
        ("я закоммитил правки", "я зак+оммитил правки"),
        ("последний коммит", "последний к+оммит"),
        ("замесил тесто", "замесил тесто"),
        ("Ватсон на связи.", "Ватсон на св+язи."),
        ("Скажи: удали или оставь.", "Скажи: удал+и или оставь."),
        ("Удалите файл", "Удал+ите файл"),
        ("в связи с этим", "в связ+и с этим"),
        ("нет связи с сервером", "нет св+язи с сервером"),
        ("уже зап+ушил", "уже зап+ушил"),
        ("Какой у нас стек?", "Какой у нас ст+эк?"),
        ("в стеке вызовов, без стека и со стеками", "в ст+эке вызовов, без ст+эка и со ст+эками"),
        ("Стектрейс длинный", "Ст+эктрейс длинный"),
        ("разбил стекло, вода стекает, стёк", "разбил стекло, вода стекает, стёк"),
    ],
)
def test_jargon_gets_the_stress_the_user_expects(text, want):
    assert prepare(text) == want


@pytest.mark.parametrize(
    "text,want",
    [
        ("git push в main", "гит пуш в мэйн"),
        ("Проект CRM готов", "Проект си эр +эм готов"),
        ("запускаю Docker", "запускаю д+окер"),
    ],
)
def test_known_latin_terms_are_spelled_in_russian(text, want):
    assert prepare(text) == want


@pytest.mark.parametrize("text", ["открой foobar", "файл config_loader", "сервис XYZQ упал", "версия v2"])
def test_no_latin_or_digits_reach_the_synthesizer(text):
    out = prepare(text)
    assert not re.search(r"[A-Za-z0-9]", out)
    assert len(out) >= len("открой ")


@pytest.mark.parametrize(
    "text,want",
    [
        ("15 ошибок", "пятнадцать ошибок"),
        ("обновила 42 файла", "обновила сорок два файла"),
        ("версия 3.14", "версия три точка четырнадцать"),
        ("прошло 100%", "прошло сто процентов"),
    ],
)
def test_numbers_are_spoken_as_words(text, want):
    assert prepare(text) == want


def test_question_emphasis_marks_survive():
    assert prepare("*Запушить* в мэйн?") == "*Зап+ушить* в мэйн?"


def test_speakable_keeps_tts_marks_on_single_words_but_drops_markdown_bold():
    # *слово* = question focus, **слово** = emphasis (Silero v5.6); bold over a phrase is just markdown
    assert to_speakable("**Готово.** *Запушить* в мэйн?") == "Готово. *Запушить* в мэйн?"
    assert to_speakable("Это **очень** плохая идея!") == "Это **очень** плохая идея!"
    assert to_speakable("**Важно: не трогай прод**") == "Важно: не трогай прод"


def test_emphasis_marks_survive_pronunciation_rules():
    assert prepare("**Тесты** упали!") == "**Т+эсты** упали!"


@pytest.mark.parametrize("word, spoken", [
    ("projects", "пр+аджэктс"), ("feedback", "ф+идбэк"), ("timeout", "т+аймаут"), ("dashboard", "д+эшборд"),
    ("memory", "м+эмэри"), ("Windows", "В+индоуз"),
])
def test_english_words_are_spoken_the_way_they_sound(word, spoken):
    assert prepare(word) == spoken


@pytest.mark.parametrize("word, spoken", [("zzyqx", "ззиккс"), ("chatdb", "чатдб"), ("jira", "джира"), ("watson", "в+атсон")])
def test_unknown_latin_words_are_transliterated_letter_by_letter(word, spoken):
    assert prepare(word) == spoken


def test_no_latin_letter_survives():
    import re

    assert not re.search(r"[A-Za-z]", prepare("Sure, everything is deployed: feedback_prod_readonly_allowed, comss.ru"))
