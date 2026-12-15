import pytest

from watson.confirm import is_confirmation


@pytest.mark.parametrize("text", ["подтверждаю", "Подтверждаю.", "да, подтверждаю", "джарвис подтверждаю"])
def test_confirms(text):
    assert is_confirmation(text) is True


@pytest.mark.parametrize(
    "text", ["не подтверждаю", "подтверждаю? нет, стоп", "да", "давай", "ок", "", "подтверди"]
)
def test_rejects(text):
    assert is_confirmation(text) is False


@pytest.mark.parametrize("text", ["да", "Да.", "давай", "ок", "окей", "можно", "делай", "ага", "да, давай", "подтверждаю"])
def test_lenient_mode_accepts_a_plain_yes(text):
    assert is_confirmation(text, strict=False) is True


@pytest.mark.parametrize("text", ["нет", "да нет", "не надо", "стоп", "", "подожди", "да нет, не надо"])
def test_lenient_mode_still_refuses(text):
    assert is_confirmation(text, strict=False) is False


@pytest.mark.parametrize("text", ["Отверждаю.", "потверждаю", "подтвержаю", "Подтверждаю-подтверждаю", "да, подверждаю"])
def test_the_word_misheard_by_a_letter_or_two_still_confirms(text):
    assert is_confirmation(text, strict=True)


@pytest.mark.parametrize("text", ["подтверди", "утверждение", "подтверждение нужно?", "не отверждаю", "Это тут же да."])
def test_other_words_do_not_pass_for_it(text):
    assert not is_confirmation(text, strict=True)
