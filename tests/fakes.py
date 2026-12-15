"""Fakes for VoiceLoop tests. Frames are the clock: the first sample of a frame says what it is."""
from __future__ import annotations

import asyncio

import numpy as np

from watson.brain import BrainError

FRAME = 1280
SILENCE, SPEECH, WAKE = 0.0, 0.5, 0.9


def frame(kind: float) -> np.ndarray:
    return np.full(FRAME, kind, dtype=np.float32)


class FakeMic:
    """Plays a script: ("silence", n) | ("speech", n) | ("wake",) | ("wait", predicate) | ("do", callable).

    ("wait", p) feeds silence until p() is true (fails the test after 2000 frames).
    """

    def __init__(self, script: list[tuple]) -> None:
        self.script = script

    async def frames(self):
        for step in self.script:
            if step[0] == "wake":
                yield frame(WAKE)
                await asyncio.sleep(0)
            elif step[0] in ("silence", "speech"):
                for _ in range(step[1]):
                    yield frame(SILENCE if step[0] == "silence" else SPEECH)
                    await asyncio.sleep(0)
            elif step[0] == "do":
                step[1]()
            elif step[0] == "wait":
                for _ in range(2000):
                    if step[1]():
                        break
                    yield frame(SILENCE)
                    await asyncio.sleep(0)
                else:
                    raise AssertionError(f"condition never became true: {step[1]}")


class FakeWake:
    def __init__(self) -> None:
        self.resets = 0
        self.heard_audio = np.full(FRAME * 3, WAKE, dtype=np.float32)  # what was said while the name was spotted

    def feed(self, f: np.ndarray) -> bool:
        return float(f[0]) == np.float32(WAKE)

    def reset(self) -> None:
        self.resets += 1


class FakeVad:
    def is_speech(self, f: np.ndarray) -> bool:
        return float(f[0]) == np.float32(SPEECH)

    def reset(self) -> None:
        pass


class FakeTranscriber:
    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)
        self.calls = 0
        self.audios: list[np.ndarray] = []
        self.rejected: list[str] = []

    def transcribe(self, audio: np.ndarray) -> str:
        self.calls += 1
        self.audios.append(audio)
        return self.texts.pop(0) if self.texts else ""


class FakeSpeaker:
    def __init__(self) -> None:
        self.sentences: list[str] = []

    def synth(self, sentence: str) -> tuple[np.ndarray, int]:
        self.sentences.append(sentence)
        return np.zeros(480, dtype=np.float32), 48_000


class FakePlayer:
    def __init__(self, hold: bool = False) -> None:
        self.hold = hold  # True: play() lasts until stop() is called
        self.beeps: list[str] = []
        self.played = 0
        self.stops = 0
        self._stop = asyncio.Event()

    async def play(self, pcm: np.ndarray, sample_rate: int) -> None:
        self.played += 1
        self._stop = asyncio.Event()
        if self.hold:
            await self._stop.wait()
        else:
            await asyncio.sleep(0)

    def stop(self) -> None:
        self.stops += 1
        self._stop.set()

    async def beep(self, kind: str) -> None:
        self.beeps.append(kind)


class FakeBrain:
    """One scripted answer per turn. An answer is a list of steps:

    str -> yielded as a text delta; ("confirm", question) -> asks loop.confirm and yields "Сделал." / "Отменил.";
    ("hang", event) -> waits for the event; ("error", message) -> raises BrainError.
    """

    def __init__(self, answers: list[list]) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []
        self.interrupts = 0
        self.confirm = None  # set to VoiceLoop.confirm by the test
        self.confirm_results: list[bool] = []
        self.explained: list[str] = []  # what the user asked back at a confirmation

    async def ask(self, text: str):
        self.asked.append(text)
        for step in (self.answers.pop(0) if self.answers else []):
            if isinstance(step, str):
                yield step
            elif step[0] == "confirm_explained":
                async def explain(question: str) -> str:
                    self.explained.append(question)
                    return step[2]

                ok = await self.confirm(step[1], strict=True, explain=explain)
                self.confirm_results.append(ok)
                yield "Сделал." if ok else "Отменил."
            elif step[0] in ("confirm", "confirm_lenient"):
                ok = await self.confirm(step[1], strict=step[0] == "confirm")
                self.confirm_results.append(ok)
                yield "Сделал." if ok else "Отменил."
            elif step[0] == "hang":
                await step[1].wait()
            elif step[0] == "error":
                raise BrainError(step[1])
            await asyncio.sleep(0)

    async def interrupt(self) -> None:
        self.interrupts += 1
