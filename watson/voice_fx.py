"""Post-processing of synthesized speech: the same chain as the voice-lab page (scripts/voice_lab.html).

high-pass -> 6-band equaliser -> compressor + make-up gain -> soft saturation -> volume.
A preset here is what the page's "Скопировать настройки" button produces.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage, signal

# (type, frequency Hz) of the equaliser bands, in the order of Preset.eq_db
BANDS = [("lowshelf", 120), ("peaking", 300), ("peaking", 900), ("peaking", 2800), ("peaking", 6000),
         ("highshelf", 10000)]
_PEAK_Q = 1.0


@dataclass(frozen=True)
class Preset:
    eq_db: tuple[float, float, float, float, float, float] = (0, 0, 0, 0, 0, 0)
    highpass_hz: float = 20.0
    comp: float = 0.0   # 0..100, as on the page
    drive: float = 0.0  # 0..100
    volume: float = 100.0


PRESETS: dict[str, Preset] = {
    "plain": Preset(),
    "warm": Preset(eq_db=(4, 1, 0, -3, -2, 1), highpass_hz=60, comp=40, drive=10),
}


def _biquad(kind: str, hz: float, gain_db: float, sr: int) -> tuple[np.ndarray, np.ndarray]:
    """Audio EQ Cookbook filters, matching the Web Audio BiquadFilterNode the page uses."""
    a_lin, w = 10 ** (gain_db / 40), 2 * np.pi * hz / sr
    cos, sin = np.cos(w), np.sin(w)
    if kind == "peaking":
        alpha = sin / (2 * _PEAK_Q)
        b = [1 + alpha * a_lin, -2 * cos, 1 - alpha * a_lin]
        a = [1 + alpha / a_lin, -2 * cos, 1 - alpha / a_lin]
    else:
        s = 2 * np.sqrt(a_lin) * (sin / 2 * np.sqrt(2))  # shelf slope 1
        sign = 1 if kind == "lowshelf" else -1
        b = [a_lin * ((a_lin + 1) - sign * (a_lin - 1) * cos + s),
             sign * 2 * a_lin * ((a_lin - 1) - sign * (a_lin + 1) * cos),
             a_lin * ((a_lin + 1) - sign * (a_lin - 1) * cos - s)]
        a = [(a_lin + 1) + sign * (a_lin - 1) * cos + s,
             -sign * 2 * ((a_lin - 1) + sign * (a_lin + 1) * cos),
             (a_lin + 1) + sign * (a_lin - 1) * cos - s]
    return np.array(b) / a[0], np.array(a) / a[0]


def equalize(x: np.ndarray, sr: int, preset: Preset) -> np.ndarray:
    y = x.astype(np.float64)
    if preset.highpass_hz > 20:
        y = signal.lfilter(*signal.butter(2, preset.highpass_hz / (sr / 2), "highpass"), y)
    for (kind, hz), gain in zip(BANDS, preset.eq_db):
        if gain:
            y = signal.lfilter(*_biquad(kind, hz, gain, sr), y)
    return y


def _compress(x: np.ndarray, sr: int, amount: float) -> np.ndarray:
    c = amount / 100
    threshold_db, ratio, makeup_db = -6 - 30 * c, 1 + 7 * c, 10 * c
    attack, release = max(1, int(0.005 * sr)), 0.12 * sr
    peak = ndimage.maximum_filter1d(np.abs(x), size=attack, mode="constant")
    env = signal.lfilter([1 - np.exp(-1 / release)], [1, -np.exp(-1 / release)], peak)
    env = np.maximum(env, peak)  # instant attack, smooth release
    level_db = 20 * np.log10(np.maximum(env, 1e-9))
    over = np.maximum(level_db - threshold_db, 0.0)
    gain_db = -over * (1 - 1 / ratio) + makeup_db
    return x * 10 ** (gain_db / 20)


def process(pcm: np.ndarray, sr: int, preset_name: str) -> np.ndarray:
    if preset_name not in PRESETS:
        raise ValueError(f"unknown voice preset {preset_name!r}; available: {', '.join(PRESETS)}")
    preset = PRESETS[preset_name]
    if preset == PRESETS["plain"] or len(pcm) == 0:
        return pcm
    y = equalize(pcm, sr, preset)
    if preset.comp > 0:
        y = _compress(y, sr, preset.comp)
    if preset.drive > 0:
        k = 1 + preset.drive / 100 * 5
        y = np.tanh(k * y) / np.tanh(k)
    y = y * (preset.volume / 100)
    return np.clip(y, -1.0, 1.0).astype(np.float32)
