"""Collect one spoken utterance from a stream of fixed-size frames and VAD flags. Pure logic, no audio I/O."""
from __future__ import annotations

import math
from collections import deque
from enum import Enum

import numpy as np

_PREROLL_S = 0.3  # audio kept from before the first speech frame, so the first syllable is not clipped


class RecResult(Enum):
    CONTINUE = "continue"
    DONE = "done"
    NO_SPEECH = "no_speech"


def _frames(seconds: float, frame_s: float) -> int:
    return math.ceil(seconds / frame_s - 1e-9)


class UtteranceRecorder:
    def __init__(
        self, silence_end_s: float, max_utterance_s: float, no_speech_timeout_s: float, frame_s: float = 0.08
    ) -> None:
        self._silence_frames = _frames(silence_end_s, frame_s)
        self._max_frames = _frames(max_utterance_s, frame_s)
        self._no_speech_frames = _frames(no_speech_timeout_s, frame_s)
        self._preroll: deque[np.ndarray] = deque(maxlen=_frames(_PREROLL_S, frame_s))
        self.reset()

    def reset(self) -> None:
        self._preroll.clear()
        self._utterance: list[np.ndarray] = []
        self._lead: list[np.ndarray] = []
        self._waited = 0
        self._silence_run = 0
        self._seed: list[np.ndarray] = []

    def seed(self, audio: np.ndarray) -> None:
        """Audio from just before recording began (the wake word and whatever followed it in the same breath)."""
        self._seed = [audio]

    def feed(self, frame: np.ndarray, is_speech: bool) -> RecResult:
        if not self._utterance:
            if not is_speech:
                self._preroll.append(frame)
                self._waited += 1
                return RecResult.NO_SPEECH if self._waited >= self._no_speech_frames else RecResult.CONTINUE
            self._lead = list(self._preroll)
        self._utterance.append(frame)
        self._silence_run = 0 if is_speech else self._silence_run + 1
        if self._silence_run >= self._silence_frames or len(self._utterance) >= self._max_frames:
            return RecResult.DONE
        return RecResult.CONTINUE

    def audio(self) -> np.ndarray:
        frames = self._seed + self._lead + self._utterance
        if not self._utterance:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames).astype(np.float32, copy=False)
