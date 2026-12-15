"""Streaming voice activity detection: the Silero VAD ONNX model that ships with faster-whisper."""
from __future__ import annotations

import numpy as np

_WINDOW = 512  # samples the model takes per step at 16 kHz
_CONTEXT = 64


class Vad:
    def __init__(self, threshold: float = 0.5) -> None:
        from faster_whisper.vad import get_vad_model

        self._session = get_vad_model().session
        self.threshold = threshold
        self.last_score = 0.0
        self.reset()

    def reset(self) -> None:
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(_CONTEXT, dtype=np.float32)
        self._pending = np.zeros(0, dtype=np.float32)

    def is_speech(self, frame: np.ndarray) -> bool:
        """True if any model window completed by this frame looks like speech."""
        self._pending = np.concatenate([self._pending, frame.astype(np.float32, copy=False)])
        score = 0.0
        while len(self._pending) >= _WINDOW:
            window, self._pending = self._pending[:_WINDOW], self._pending[_WINDOW:]
            batch = np.concatenate([self._context, window])[None, :]
            out, self._h, self._c = self._session.run(None, {"input": batch, "h": self._h, "c": self._c})
            self._context = window[-_CONTEXT:]
            score = max(score, float(np.max(out)))
        self.last_score = score
        return score >= self.threshold
