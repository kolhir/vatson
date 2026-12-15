"""Speech to text: what to expect in the speech and the filter that drops what Whisper invents on noise.
The model itself lives in watson/models.py."""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

NO_SPEECH_MAX = 0.6
AVG_LOGPROB_MIN = -1.0

# What Whisper "hears" in silence and noise: leftovers of subtitle credits it was trained on.
_HALLUCINATION_STARTS = (
    "продолжение следует",
    "субтитры сделал",
    "субтитры создавал",
    "субтитры делал",
    "субтитры подготовил",
    "редактор субтитров",
    "спасибо за просмотр",
    "спасибо за внимание",
    "подписывайтесь на канал",
)
_TERMS = [
    "Claude", "CRM", "Linear", "alembic", "pytest", "git push", "коммит", "docker",
    "Celery", "деплой", "миграции", "сессия", "прод",
]
_MAX_PROJECT_NAMES = 40


def _normalise(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def clean_transcript(text: str, no_speech_prob: float, avg_logprob: float) -> str:
    text = text.strip()
    norm = _normalise(text)
    if not norm or no_speech_prob > NO_SPEECH_MAX or avg_logprob < AVG_LOGPROB_MIN:
        return ""
    if norm.startswith(_HALLUCINATION_STARTS):
        return ""
    return text


def build_vocabulary(projects_root: str, extra: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Words Whisper should expect: the usual dev terms, your own (`stt_terms`) and project folder names."""
    root = Path(projects_root).expanduser()
    names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []
    return _TERMS + list(extra) + names[:_MAX_PROJECT_NAMES]


class Transcriber:
    def __init__(self, engine: object, vocabulary: list[str], device: str = "cuda",
                 lead: str = "Разговор с голосовым ассистентом.") -> None:
        """engine: what turns sound into pieces of text — the models' process (watson.models.Models) or a model
        loaded here; a model's name loads it here, for scripts that run on their own. lead: what the speech is, said
        to the model before the words to expect."""
        if isinstance(engine, str):
            from watson.models import Whisper

            engine = Whisper(engine, device)
        self._engine = engine
        self._prompt = (lead + " " + ", ".join(vocabulary) + ".") if vocabulary else None

    def transcribe(self, audio: np.ndarray) -> str:
        """Text of an utterance, with noise and hallucinations filtered out."""
        kept: list[str] = []
        self.rejected: list[str] = []  # what the filter threw away this time, for the log
        for text, no_speech_prob, avg_logprob in self._segments(audio):
            clean = clean_transcript(text, no_speech_prob, avg_logprob)
            if clean:
                kept.append(clean)
            elif text.strip():
                self.rejected.append(text.strip())
        return " ".join(kept)

    def hear(self, audio: np.ndarray) -> str:
        """Unfiltered text: for the wake word check, which does its own matching on a very short clip."""
        return " ".join(text for text, _, _ in self._segments(audio))

    def _segments(self, audio: np.ndarray) -> list[tuple[str, float, float]]:
        return self._engine.segments(audio, self._prompt)
