"""Wake word in two stages.

Stage 1 (VoskSpotter) is cheap and eager: a tiny Russian model constrained to the wake word. It rarely
misses, but it also fires on similar-sounding speech. Stage 2 asks Whisper what was actually said in the
last couple of seconds and only then reports a wake-up. Whisper runs only on stage-1 hits.
"""
from __future__ import annotations

import difflib
import json
import math
import re
import urllib.request
import zipfile
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import numpy as np

VOSK_MODEL = "vosk-model-small-ru-0.22"
_VOSK_URL = f"https://alphacephei.com/vosk/models/{VOSK_MODEL}.zip"
_FRAME_S = 0.08


# Other ways Whisper spells the same name.
ALIASES = {"джарвис": ["jarvis"], "ватсон": ["watson", "уотсон", "вотсон"]}
_SIMILARITY = 0.8  # "джарвиз", "жарвис", "джервис" pass; "сервис", "дарвин" do not


def heard_wake_word(text: str, word: str) -> bool:
    """Did Whisper's transcript contain the wake word, allowing for its usual misspellings?"""
    targets = [word, *ALIASES.get(word, [])]
    return any(
        difflib.SequenceMatcher(None, w, t).ratio() >= _SIMILARITY
        for w in re.findall(r"\w+", text.lower())
        for t in targets
    )


_NAME_WITHIN = 2  # "эй, Ватсон" and "слушай, Ватсон" call it; "я сказал Ватсону" is talk about it


def after_wake_word(text: str, word: str, within: int = _NAME_WITHIN) -> str | None:
    """A phrase heard by a phone listening for the name: None when it does not call the assistant (no name, or the
    name only further in), else what was said after the name ("" for the name alone), as it was written."""
    targets = [word, *ALIASES.get(word, [])]
    for i, found in enumerate(re.finditer(r"\w+", text)):
        if i >= within:
            return None
        w = found.group().lower()
        if any(difflib.SequenceMatcher(None, w, t).ratio() >= _SIMILARITY for t in targets):
            return text[found.end():].lstrip(" \t\n,.!?:;—–-…").strip()
    return None


class Spotter(Protocol):
    def feed(self, frame: np.ndarray) -> bool: ...
    def reset(self) -> None: ...


class VoskSpotter:
    def __init__(self, models_dir: Path, word: str) -> None:
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        path = models_dir / VOSK_MODEL
        if not path.is_dir():
            models_dir.mkdir(parents=True, exist_ok=True)
            archive, _ = urllib.request.urlretrieve(_VOSK_URL)
            with zipfile.ZipFile(archive) as z:
                z.extractall(models_dir)
        self._word = word
        self._model = Model(str(path))
        self._grammar = json.dumps([word, "[unk]"], ensure_ascii=False)
        self._new_recognizer = lambda: KaldiRecognizer(self._model, 16000, self._grammar)
        self._rec = self._new_recognizer()

    def feed(self, frame: np.ndarray) -> bool:
        pcm = (np.clip(frame, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        if self._rec.AcceptWaveform(pcm):
            text = json.loads(self._rec.Result())["text"]
        else:
            text = json.loads(self._rec.PartialResult())["partial"]
        return self._word in text

    def reset(self) -> None:
        # A fresh recognizer, not Reset(): after Reset() the constrained grammar "hears" the word in silence.
        self._rec = self._new_recognizer()


class WakeDetector:
    def __init__(
        self,
        spotter: Spotter,
        confirm: Callable[[np.ndarray], str],
        word: str = "ватсон",
        window_s: float = 2.0,
        tail_s: float = 0.32,
        on_reject: Callable[[str], None] | None = None,
    ) -> None:
        self._spotter = spotter
        self._confirm = confirm
        self._word = word.lower()
        self._on_reject = on_reject  # told what Whisper heard when the spotter fired but the name was not there
        self.heard_audio = np.zeros(0, dtype=np.float32)  # the window of the last accepted wake word
        self._recent: deque[np.ndarray] = deque(maxlen=math.ceil(window_s / _FRAME_S - 1e-9))
        # The spotter fires before the word has finished; Whisper needs the rest of it.
        self._tail_frames = math.ceil(tail_s / _FRAME_S - 1e-9)
        self._countdown: int | None = None

    def feed(self, frame: np.ndarray) -> bool:
        self._recent.append(frame)
        if self._countdown is None:
            if self._spotter.feed(frame):
                self._countdown = self._tail_frames
            if self._countdown != 0:
                return False
        else:
            self._countdown -= 1
            if self._countdown > 0:
                return False
        window = np.concatenate(self._recent)
        heard = self._confirm(window)
        self.reset()
        if heard_wake_word(heard, self._word):
            self.heard_audio = window
            return True
        if self._on_reject is not None:
            self._on_reject(heard)
        return False

    def reset(self) -> None:
        self._recent.clear()
        self._countdown = None
        self._spotter.reset()
