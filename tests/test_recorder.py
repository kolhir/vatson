import numpy as np

from watson.recorder import RecResult, UtteranceRecorder

FRAME = 1280


def frame(value: float = 0.0) -> np.ndarray:
    return np.full(FRAME, value, dtype=np.float32)


def make() -> UtteranceRecorder:
    return UtteranceRecorder(silence_end_s=1.0, max_utterance_s=30.0, no_speech_timeout_s=5.0)


def feed_many(rec, n, is_speech, value=0.0):
    return [rec.feed(frame(value), is_speech) for _ in range(n)]


def test_done_after_one_second_of_silence():
    rec = make()
    assert set(feed_many(rec, 5, True, 0.5)) == {RecResult.CONTINUE}
    results = feed_many(rec, 13, False)
    assert results[:12] == [RecResult.CONTINUE] * 12
    assert results[12] is RecResult.DONE


def test_short_pause_does_not_end_utterance():
    rec = make()
    feed_many(rec, 5, True, 0.5)
    assert set(feed_many(rec, 6, False)) == {RecResult.CONTINUE}  # 0.48 s pause
    assert set(feed_many(rec, 5, True, 0.5)) == {RecResult.CONTINUE}
    results = feed_many(rec, 13, False)
    assert results[11] is RecResult.CONTINUE
    assert results[12] is RecResult.DONE


def test_max_utterance_cuts_continuous_speech():
    rec = make()
    results = feed_many(rec, 375, True, 0.5)
    assert set(results[:374]) == {RecResult.CONTINUE}
    assert results[374] is RecResult.DONE


def test_no_speech_times_out():
    rec = make()
    results = feed_many(rec, 63, False)
    assert set(results[:62]) == {RecResult.CONTINUE}
    assert results[62] is RecResult.NO_SPEECH


def test_audio_contains_speech_and_short_preroll():
    rec = make()
    feed_many(rec, 20, False, 0.0)  # 1.6 s of silence before speaking
    feed_many(rec, 5, True, 0.5)
    feed_many(rec, 13, False, 0.0)
    audio = rec.audio()
    assert audio.dtype == np.float32
    assert int(np.count_nonzero(audio == 0.5)) == 5 * FRAME
    first_speech = int(np.argmax(audio == 0.5))
    assert first_speech == 4 * FRAME  # 0.32 s kept before the first speech frame
    assert len(audio) <= 38 * FRAME


def test_reset_clears_state():
    rec = make()
    feed_many(rec, 5, True, 0.5)
    rec.reset()
    assert len(rec.audio()) == 0
    results = feed_many(rec, 63, False)
    assert results[62] is RecResult.NO_SPEECH


def test_seed_audio_is_put_before_the_utterance():
    rec = UtteranceRecorder(1.0, 30.0, 5.0)
    rec.seed(np.full(FRAME * 2, 0.9, dtype=np.float32))
    assert rec.audio().size == 0  # nothing was said after the name: nothing to transcribe
    for _ in range(3):
        rec.feed(np.full(FRAME, 0.5, dtype=np.float32), True)
    audio = rec.audio()
    assert audio.size == FRAME * 5 and float(audio[0]) == np.float32(0.9) and float(audio[-1]) == 0.5
