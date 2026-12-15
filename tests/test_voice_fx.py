import numpy as np
import pytest

from watson.voice_fx import PRESETS, equalize, process

SR = 48_000


def tone(hz: float, amp: float = 0.1, seconds: float = 1.0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def gain_db(fn, hz: float) -> float:
    x = tone(hz)
    y = fn(x)
    half = len(x) // 2  # skip the filter's settling
    return float(20 * np.log10(np.sqrt(np.mean(y[half:] ** 2)) / np.sqrt(np.mean(x[half:] ** 2))))


@pytest.mark.parametrize(
    "hz,low,high",
    [
        (30, -30.0, -4.0),   # rumble below the 60 Hz cut is removed
        (100, 2.0, 4.5),     # warmth: low shelf +4 dB
        (900, -1.0, 1.0),    # mids untouched
        (2800, -3.6, -2.4),  # harshness: -3 dB
        (6000, -3.0, -1.5),   # sibilance: -2 dB plus the tail of the 2.8 kHz cut
        (14000, 0.3, 1.6),   # air: +1 dB
    ],
)
def test_warm_equaliser_curve(hz, low, high):
    assert low <= gain_db(lambda x: equalize(x, SR, PRESETS["warm"]), hz) <= high


def test_plain_preset_leaves_audio_untouched():
    x = tone(440, 0.3)
    np.testing.assert_array_equal(process(x, SR, "plain"), x)


def test_compressor_narrows_the_gap_between_loud_and_quiet():
    loud, quiet = process(tone(900, 0.9), SR, "warm"), process(tone(900, 0.02), SR, "warm")
    rms = lambda a: float(np.sqrt(np.mean(a[len(a) // 2:] ** 2)))  # noqa: E731
    assert rms(loud) / rms(quiet) < (0.9 / 0.02) * 0.6
    assert rms(quiet) > 0.02 / np.sqrt(2)  # quiet speech is lifted by make-up gain, not lowered


def test_output_is_safe_to_play():
    rng = np.random.default_rng(0)
    x = (rng.normal(0, 0.5, SR)).astype(np.float32)
    y = process(x, SR, "warm")
    assert y.dtype == np.float32 and y.shape == x.shape
    assert np.isfinite(y).all() and float(np.abs(y).max()) <= 1.0


def test_silence_and_empty_input():
    assert not process(np.zeros(SR, np.float32), SR, "warm").any()
    assert process(np.zeros(0, np.float32), SR, "warm").shape == (0,)


def test_unknown_preset_is_an_error():
    with pytest.raises(ValueError, match="nope"):
        process(tone(440), SR, "nope")
