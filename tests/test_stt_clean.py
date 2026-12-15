import pytest

from watson.stt import clean_transcript

GOOD = dict(no_speech_prob=0.1, avg_logprob=-0.3)


def test_normal_phrase_passes_trimmed():
    assert clean_transcript("  прогони тесты в CRM ", **GOOD) == "прогони тесты в CRM"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "...",
        "?!",
        "Продолжение следует...",
        "продолжение следует",
        "Субтитры сделал DimaTorzok",
        "Субтитры создавал DimaTorzok.",
        "Спасибо за просмотр!",
        "Редактор субтитров А.Семкин",
        "Редактор субтитров А.Семкин Корректор А.Егорова",
    ],
)
def test_hallucinations_and_empty_dropped(text):
    assert clean_transcript(text, **GOOD) == ""


def test_probably_not_speech_dropped():
    assert clean_transcript("прогони тесты", no_speech_prob=0.61, avg_logprob=-0.3) == ""


def test_low_confidence_dropped():
    assert clean_transcript("прогони тесты", no_speech_prob=0.1, avg_logprob=-1.01) == ""


def test_phrase_mentioning_subtitles_is_kept():
    text = "добавь субтитры в ролик про ремонт"
    assert clean_transcript(text, **GOOD) == text


def test_transcriber_keeps_what_it_discarded():
    from watson.stt import Transcriber

    t = Transcriber.__new__(Transcriber)
    t._segments = lambda audio: [("Проверь тесты.", 0.1, -0.3), ("Well, I guess what?", 0.1, -5.0)]
    assert t.transcribe(None) == "Проверь тесты."
    assert t.rejected == ["Well, I guess what?"]
