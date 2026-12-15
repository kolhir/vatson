"""Text to speech: how a sentence is spelled for the voice and what is done to the sound afterwards.
The model itself (Silero v5, CPU) lives in watson/models.py."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from watson.pronounce import prepare
from watson.voice_fx import PRESETS, process

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
SAMPLE_RATE = 48_000


class Speaker:
    def __init__(self, engine: object, voice: str, model: str = "v5_6_ru", rate: str = "110%", pitch: str = "low",
                 preset: str = "warm", accentor: bool = True) -> None:
        """engine: what turns a spelled-out text into sound — the models' process (watson.models.Models) or a model
        loaded here; the word "silero" loads the model here, for scripts that run on their own."""
        if preset not in PRESETS:
            raise ValueError(f"unknown voice preset {preset!r}; available: {', '.join(PRESETS)}")
        if isinstance(engine, str):
            if engine != "silero":
                raise ValueError(f"unsupported tts engine: {engine!r} (only 'silero' is built in)")
            from watson.models import Silero

            engine = Silero(model, accentor)
        if voice not in engine.speakers:
            raise ValueError(f"unknown voice {voice!r}; {model} has: {', '.join(engine.speakers)}")
        self._engine = engine
        self._voice, self._rate, self._pitch, self._preset = voice, rate, pitch, preset

    def synth(self, sentence: str) -> tuple[np.ndarray, int]:
        audio = self._engine.speak(prepare(sentence), self._voice, self._rate, self._pitch)
        if not len(audio):  # nothing pronounceable in the sentence
            return np.zeros(0, dtype=np.float32), SAMPLE_RATE
        return process(audio, SAMPLE_RATE, self._preset), SAMPLE_RATE
