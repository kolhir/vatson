import numpy as np

from watson.wake import WakeDetector

FRAME = 1280


class FakeSpotter:
    def __init__(self, hit_on: set[int]):
        self.hit_on, self.n, self.resets = hit_on, 0, 0

    def feed(self, frame):
        self.n += 1
        return self.n in self.hit_on

    def reset(self):
        self.resets += 1


def frame(value):
    return np.full(FRAME, value, dtype=np.float32)


def make(hit_on, heard):
    calls = []

    def confirm(audio):
        calls.append(audio)
        return heard

    return WakeDetector(FakeSpotter(hit_on), confirm, word="джарвис", window_s=2.0, tail_s=0.32), calls


def test_fires_after_tail_when_spotter_hits_and_whisper_agrees():
    det, calls = make({3}, "Слушай, Джарвис.")
    # the spotter fires mid-word; the detector waits 4 more frames (0.32 s) so Whisper hears the whole word
    assert [det.feed(frame(0.1)) for _ in range(8)] == [False] * 6 + [True, False]
    assert len(calls) == 1


def test_spotter_hit_rejected_when_whisper_hears_something_else():
    det, calls = make({3}, "Дай мне сервис.")
    assert not any(det.feed(frame(0.1)) for _ in range(10))
    assert len(calls) == 1


def test_whisper_not_consulted_without_spotter_hit():
    det, calls = make(set(), "Джарвис")
    assert not any(det.feed(frame(0.1)) for _ in range(50))
    assert calls == []


def test_confirmation_gets_recent_window_including_tail():
    det, calls = make({40}, "джарвис")
    for i in range(44):
        det.feed(frame(float(i)))
    audio = calls[0]
    assert len(audio) == 25 * FRAME  # 2.0 s
    assert audio[-1] == 43.0 and audio[0] == 19.0


def test_state_cleared_after_any_hit():
    det, calls = make({2, 4}, "что-то другое")
    spotter = det._spotter
    for i in range(6):
        det.feed(frame(1.0))
    assert spotter.resets == 1 and len(calls) == 1
    for i in range(6):
        det.feed(frame(2.0))
    assert len(calls) == 2
    assert len(calls[1]) == 6 * FRAME  # buffer restarted after the rejected hit


import pytest  # noqa: E402

from watson.wake import heard_wake_word  # noqa: E402


@pytest.mark.parametrize("text", ["Джарвис.", "Слушай, Jarvis!", "джарвиз", "Жарвис, стоп", "Эй, Джервис"])
def test_wake_word_variants_accepted(text):
    assert heard_wake_word(text, "джарвис") is True


@pytest.mark.parametrize(
    "text", ["Дай мне сервис.", "и жар-птицу.", "Дай мне серый.", "Чарльз Дарвин", "Джарли.", "", "Жаль."]
)
def test_similar_sounding_speech_rejected(text):
    assert heard_wake_word(text, "джарвис") is False


def test_detector_accepts_latin_spelling_from_whisper():
    det, _ = make({1}, "Слушай, Jarvis!")
    assert any(det.feed(frame(0.1)) for _ in range(6))


@pytest.mark.parametrize("text", ["Ватсон.", "Слушай, Уотсон!", "Watson, привет", "вотсон", "Доктор Ватсон, вы тут?"])
def test_watson_spellings_accepted(text):
    assert heard_wake_word(text, "ватсон") is True


@pytest.mark.parametrize("text", ["Товарный вагон.", "Купи батон.", "Это не сон.", "Ват сто, не больше."])
def test_words_similar_to_watson_rejected(text):
    assert heard_wake_word(text, "ватсон") is False


def test_audio_around_the_name_is_kept_for_the_recorder():
    det, _ = make({3}, "Джарвис, как")
    hits = [det.feed(frame(i)) for i in range(1, 8)]
    assert hits.index(True) == 6
    assert det.heard_audio.size == FRAME * 7 and float(det.heard_audio[0]) == 1.0


def test_rejected_name_is_reported():
    told = []
    det = WakeDetector(FakeSpotter({1}), lambda audio: "вагон", "ватсон", tail_s=0.0, on_reject=told.append)
    assert det.feed(frame(0)) is False
    assert told == ["вагон"]


# ---- a phone listening hands-free: is it called, and what for ----------------------------------------------------
from watson.wake import after_wake_word  # noqa: E402


@pytest.mark.parametrize("text, rest", [
    ("Ватсон, открой почту.", "открой почту."),
    ("Батсон открой почту", "открой почту"),  # the ways the name comes out of Whisper
    ("Уотсон! Сколько времени?", "Сколько времени?"),
    ("Watson, what's up", "what's up"),
    ("Латсон, стоп", "стоп"),
    ("Вадсон — что с сессиями", "что с сессиями"),
    ("Эй, Ватсон, стоп", "стоп"),  # a word or two before the name still calls it
    ("Ватсон.", ""),  # the name alone: the request comes next
    ("Вотсон", ""),
])
def test_a_phrase_that_starts_with_the_name_calls_the_assistant(text, rest):
    assert after_wake_word(text, "ватсон") == rest


@pytest.mark.parametrize("text", [
    "я вчера говорил Ватсону про это",  # talk about it, not to it
    "я сказал Ватсону",
    "Ватсап открой", "сервис", "Фотон", "", "Продолжение следует...",
])
def test_a_phrase_that_does_not_call_the_assistant_is_not_taken(text):
    assert after_wake_word(text, "ватсон") is None
