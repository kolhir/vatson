"""The voice loop: wake word -> utterance -> brain -> speech, driven by microphone frames.

Microphone frames are the only clock: every timeout is counted in frames, so the loop behaves the same
in tests and in real time. Three things run concurrently: the frame handler (this file's `_on_frame`),
the brain turn (`_turn`) and the speech worker (`_speech_worker`).
"""
from __future__ import annotations

import asyncio
import math
import re
import time
from collections import deque
from collections.abc import Callable
from enum import Enum
from typing import Any

import numpy as np

from watson.brain import BrainError
from watson.config import Config
from watson.confirm import is_confirmation, is_refusal
from watson.recorder import RecResult, UtteranceRecorder
from watson.speakable import SentenceChunker
from watson.wake import heard_wake_word

_FRAME_S = 0.08
_STOP_WORDS = frozenset({"стоп", "отмена", "отмени", "хватит", "замолчи", "тихо", "отбой"})
NO_CONNECTION = "Нет связи с Claude."

LogFn = Callable[[str, str], None]
_OWN_NAME_TAIL_S = 1.0  # the wake word is confirmed a little after it was heard


def _says_name(sentence: str, name: str) -> bool:
    return heard_wake_word(sentence, name)


class State(Enum):
    IDLE = "IDLE"            # waiting for the wake word
    RECORDING = "RECORDING"  # capturing a command after the wake word
    THINKING = "THINKING"    # the brain is working, nothing is being said
    SPEAKING = "SPEAKING"
    FOLLOW_UP = "FOLLOW_UP"  # capturing a reply to Watson's question, no wake word needed
    CONFIRMING = "CONFIRMING"  # capturing "подтверждаю" for a risky action


_DROPPED = "\x00dropped"  # what a confirmation resolves to when it is taken off: the turn stopped, the user moved on
_TIMEOUT = "\x00timeout"  # nobody answered in time
_REASKS = 2  # how many times a confirmation is explained and asked again
_EXPLAIN_TIMEOUT_S = 12.0
_CAPTURING = (State.RECORDING, State.FOLLOW_UP, State.CONFIRMING)


def _without_name(text: str, name: str) -> str:
    """Drop the wake word from the start of a phrase: it was said to get attention, it is not the request."""
    words = text.split()
    while words and heard_wake_word(words[0], name):
        words = words[1:]
    return " ".join(words)


class _Quiet:
    """Where a turn goes while the user is away and nobody asked from a phone (a session finished): into the
    conversation only. Said at home it would talk to an empty room; the phone gets it as a notification."""
    voice = False

    def play(self, pcm: Any, sample_rate: int) -> None:
        pass


QUIET = _Quiet()


def _is_stop_command(text: str, name: str) -> bool:
    words = [w for w in re.findall(r"[а-яёa-z]+", text.lower()) if not heard_wake_word(w, name)]
    return bool(words) and all(w in _STOP_WORDS for w in words)


class VoiceLoop:
    def __init__(self, cfg: Config, mic: Any, wake: Any, vad: Any, stt: Any, speaker: Any, player: Any, brain: Any,
                 log: LogFn | None = None) -> None:
        self._cfg = cfg
        self._mic, self._wake, self._vad, self._stt = mic, wake, vad, stt
        self._speaker, self._player, self._brain = speaker, player, brain
        self._log: LogFn = log or (lambda kind, text: None)
        self.state = State.IDLE
        self._recorder: UtteranceRecorder | None = None
        self._speech: asyncio.Queue[tuple[int, str, Any]] = asyncio.Queue()
        self._generation = 0  # bumped on barge-in: queued speech of older generations is dropped
        self._turn_task: asyncio.Task | None = None
        self._turn_active = False
        self._last_sentence = ""
        self._confirm_future: asyncio.Future[str] | None = None
        self._announcements: deque[str] = deque()
        self._repeats: deque[str] = deque()
        self._reads: deque[tuple[str, str]] = deque()  # (tile id, text): tiles waiting to be read aloud
        self._read_now: str | None = None  # the tile being read aloud right now
        self.on_reading: Callable[[dict | None], None] | None = None  # {"id", "now": bool}: which tile is read or waits
        self.on_mic: Callable[[np.ndarray], None] | None = None  # every frame heard while listening, for the screen
        self.on_voice: Callable[[np.ndarray, int], None] | None = None  # every sound said aloud at home, as it starts
        self._events: deque[tuple[str, str]] = deque()  # (full news for the brain, what to say of it in one breath)
        self._event_current: Callable[[str], bool] | None = None
        self._told_short: list[str] = []  # news said in one breath mid-conversation: the brain hears it with the next turn
        self._deaf_until = 0.0  # a note is dictated on a screen at home: what is heard till then is not for us
        self._own_name_until = 0.0  # we are saying our own name aloud: the raw microphone hears it, it is not a barge-in
        self._typed: deque[tuple[str, Any]] = deque()
        # Where the current turn is answered when it was asked from outside the house (a phone): an object with
        # .voice and .play(pcm, sample_rate). The speakers, the signals and the microphone at home stay out of it.
        self._away: Any = None
        self._away_deadline = 0.0
        self._confirm_remote = False  # the question waiting now was put to the phone: only its button answers
        self.user_away: Callable[[], bool] = lambda: False  # the user was last heard from a phone
        self._quiet_frames = 0
        self._tick_frames = math.ceil(cfg.thinking_tick_after_s / _FRAME_S - 1e-9)
        self._heard_at = 0.0
        self._background: set[asyncio.Task] = set()

    # ---- public -------------------------------------------------------------------------------

    async def run(self) -> None:
        worker = asyncio.create_task(self._speech_worker())
        try:
            async for frame in self._mic.frames():
                await self._on_frame(frame)
        finally:
            for task in (worker, self._turn_task, *self._background):
                if task is not None:
                    task.cancel()
            self._resolve_confirmation(_DROPPED)

    async def confirm(self, spoken: str, strict: bool = True, explain=None) -> bool:
        return await self.ask(spoken, strict, explain) == "yes"

    async def ask(self, spoken: str, strict: bool = True, explain=None, remote: bool = False,
                  wait_s: float = 1800.0) -> str:
        """Put the question, wait for the answer -> yes, no, timeout (nobody answered) or dropped (the turn was
        stopped, or the user moved on to something else).

        At home: say it and listen without a wake word. strict: only "подтверждаю" is a yes; otherwise a plain
        "да" will do. Silence is a timeout, a "нет" a no. explain: async (what the user said) -> a spoken
        explanation. With it, an answer that is neither yes nor no ("что ты удаляешь?") is answered and the
        question is asked again, at most twice.
        remote: the user is away. The question is not said at home (a turn asked from the phone still hears it
        there); only the buttons answer it, for wait_s at most.
        """
        generation = self._generation
        question = spoken
        for attempt in range(_REASKS + 1):
            asked = asyncio.Event()
            if remote and self._away is None:
                self._log("said", question)  # into the conversation, and to the phone; not aloud in an empty house
            else:
                self._say(question)
            self._speech.put_nowait((generation, "call", asked.set))
            await asked.wait()
            if generation != self._generation:
                return "dropped"
            self._confirm_future = asyncio.get_running_loop().create_future()
            self._confirm_remote = remote or self._away is not None
            self._away_deadline = time.monotonic() + wait_s
            self._capture(State.CONFIRMING, self._cfg.confirm_timeout_s)
            answer = await self._confirm_future
            self._confirm_remote = False
            if not self._turn_active and self.state is State.THINKING:
                # The session asked on its own, between turns: no turn will end this THINKING, and whatever it says
                # next comes as an announcement, which waits for IDLE.
                self._set_state(State.IDLE)
            if answer == _DROPPED:
                self._log("heard", "(подтверждение) вопрос снят")
                return "dropped"
            if answer in ("", _TIMEOUT):
                self._log("heard", "(подтверждение) нет ответа")
                return "timeout"
            self._log("heard", f"(подтверждение) {answer}")
            if is_confirmation(answer, strict):
                return "yes"
            if explain is None or is_refusal(answer) or attempt == _REASKS or generation != self._generation:
                return "no"
            try:
                told = str(await asyncio.wait_for(explain(answer), timeout=_EXPLAIN_TIMEOUT_S)).strip()
            except Exception:
                told = ""
            if generation != self._generation:
                return "dropped"
            ending = "Скажи «подтверждаю» или «нет»." if strict else "Можно?"
            question = f"{told} {ending}" if told else spoken
        return "no"

    @property
    def idle(self) -> bool:
        """Neither talking nor about to: nothing would be cut short by a pause now."""
        return self.state is State.IDLE and not (self._typed or self._events or self._announcements or self._repeats
                                                 or self._reads)

    def announce(self, text: str) -> None:
        """Say something on Watson's own initiative, as soon as nobody is talking."""
        self._announcements.append(text)

    def repeat(self, text: str) -> None:
        """Say again what was said before (the button next to an answer), as soon as nobody is talking. It is in
        the conversation already, so it is not written there a second time, and no reply is waited for."""
        if text not in self._repeats:  # an impatient second press is not a wish to hear it twice
            self._repeats.append(text)

    def read_aloud(self, id: str, text: str) -> None:
        """The button on a tile: read what the assistant wrote for it, as soon as nobody is talking. Like an answer said
        again, it is neither a turn nor written into the conversation; whatever is being said now is not cut short."""
        if id != self._read_now and all(id != queued for queued, _ in self._reads):
            self._reads.append((id, text))
            self._reading_changed()

    async def quiet(self, id: str) -> bool:
        """The same button pressed again: the tile is not read any more, and only it: a turn or an answer goes on.
        False when the tile was neither read nor waiting."""
        if id == self._read_now:
            await self.stop()
            return True
        waiting = [r for r in self._reads if r[0] == id]
        for r in waiting:
            self._reads.remove(r)
        self._reading_changed()
        return bool(waiting)

    @property
    def reading(self) -> dict | None:
        """{"id", "now"}: the tile read aloud now (now: True), else the first one waiting for its turn; None: neither."""
        if self._read_now is not None:
            return {"id": self._read_now, "now": True}
        return {"id": self._reads[0][0], "now": False} if self._reads else None

    def reads(self, id: str) -> bool:
        return id == self._read_now or any(id == queued for queued, _ in self._reads)

    def _reading_changed(self) -> None:
        if self.on_reading is not None:
            self.on_reading(self.reading)

    def event(self, text: str, current: Callable[[str], bool] | None = None, short: str = "") -> None:
        """Something happened outside (a session finished): the brain retells it as soon as nobody is talking.
        While a conversation goes on, the news is not held back till it is over: `short` is said right after the
        current answer, and the brain gets the whole of it with the user's next request.
        current: asked right before telling; False means the news went stale while it waited, and it is dropped."""
        self._events.append((text, short))
        if current is not None:
            self._event_current = current

    def unsaid(self) -> list[list[str]]:
        """The news not told yet: handed over to the next run when the assistant restarts itself."""
        return [list(item) for item in self._events]

    def deafen(self, seconds: float) -> None:
        """The user dictates a note into a screen at home: for `seconds` the microphone here neither waits for the name
        nor goes on listening without it (0 ends it). Typed requests and the phones are not affected."""
        self._deaf_until = time.monotonic() + seconds if seconds > 0 else 0.0
        if seconds > 0 and self.state is State.FOLLOW_UP:
            self._recorder = None
            self._wake.reset()
            self._set_state(State.IDLE)

    def deaf(self) -> bool:
        return time.monotonic() < self._deaf_until

    def submit(self, text: str, away: Any = None) -> None:
        """A request typed on the screen: a turn like a spoken one, as soon as nobody is talking.
        away: the request came from a phone; the answer goes there (see _away)."""
        self._typed.append((text, away))

    def answer(self, yes: bool) -> bool:
        """The confirm / refuse button. False when no question is waiting for an answer."""
        if self.state is not State.CONFIRMING or self._confirm_future is None:
            return False
        self._wake.reset()
        self._set_state(State.THINKING)
        self._resolve_confirmation("подтверждаю" if yes else "нет")
        return True

    async def stop(self) -> None:
        """The stop button: shut up, drop the turn, do not listen for a command."""
        if self.state is State.IDLE:
            return
        await self._interrupt()
        self._set_state(State.IDLE)

    # ---- frame handling -------------------------------------------------------------------------

    async def _on_frame(self, frame: np.ndarray) -> None:
        if self._typed and (self._typed[0][1] is not None or self.state is State.CONFIRMING) \
                and self.state not in (State.IDLE, State.FOLLOW_UP):
            # Asked from the phone: the user is away, so whatever goes on at home (a turn, a recording started by
            # the TV saying something like the name, an earlier question from the phone) gives way at once. A
            # request typed while a question waits is the user moving on: the question is taken off (and he is
            # told so), instead of the request waiting behind it for half an hour.
            await self._interrupt()
            self._set_state(State.IDLE)
        if self._typed and self.state in (State.IDLE, State.FOLLOW_UP):
            text, away = self._typed.popleft()
            self._log("heard", text)
            self._wake.reset()
            self._start_turn(text, away)
        elif self._confirm_remote and self.state is State.CONFIRMING:
            # the question was put to the phone: its button answers, or nobody does; talk at home is not an answer
            if time.monotonic() > self._away_deadline:
                self._set_state(State.THINKING)
                self._resolve_confirmation(_TIMEOUT)
        elif self.state is State.FOLLOW_UP and self.deaf():
            self._recorder = None
            self._set_state(State.IDLE)
        elif self.state in _CAPTURING:
            if self.on_mic is not None and not self._confirm_remote:
                self.on_mic(frame)
            await self._on_capture_frame(frame)
        elif self.state is State.IDLE and self.deaf():
            pass  # dictation: not even what waits to be said, it would be dictated too
        elif self.state is State.IDLE:
            if self._wake.feed(frame):
                self._listen_for_command()
            elif self._repeats:
                self._start_repeat(self._repeats.popleft())
            elif self._reads:
                self._start_reading(*self._reads.popleft())
            elif self._announcements:
                self._start_announcement(self._announcements.popleft())
            elif self._events:
                text, _ = self._events.popleft()
                if not self._fresh(text):
                    return
                self._log("event", text)
                if self.user_away():  # nobody at home to hear it: it goes to the phone as a notification
                    self._start_turn(text, QUIET)
                else:
                    self._beep("notify")
                    self._start_turn(text)
        elif self._away is not None:
            pass  # a turn asked from the phone: a name heard at home (the TV) must not cut it; the phone's stop does
        else:  # THINKING or SPEAKING
            # With echo cancellation the main microphone goes deaf while we speak; the raw one still hears the name.
            raw = getattr(self._mic, "barge_frame", None)
            if self.deaf():
                pass
            elif self._wake.feed(frame if raw is None else raw):
                if time.monotonic() < self._own_name_until:
                    self._log("info", "Услышал своё имя в собственной речи, не прерываюсь.")
                else:
                    await self._barge_in()
            elif self.state is State.THINKING:
                self._quiet_frames += 1
                if self._quiet_frames >= self._tick_frames:
                    self._quiet_frames = 0
                    self._beep("tick")

    async def _on_capture_frame(self, frame: np.ndarray) -> None:
        assert self._recorder is not None
        result = self._recorder.feed(frame, self._vad.is_speech(frame))
        if result is RecResult.CONTINUE:
            return
        kind = self.state
        text = ""
        rejected: list[str] = []
        if result is RecResult.DONE:
            self._beep("accepted")
            self._heard_at = time.perf_counter()
            audio = self._recorder.audio()
            # Peak level of the phrase: quiet speech (below about -35 dB) is the usual reason for misses.
            self._log("level", f"{20 * math.log10(max(float(np.abs(audio).max()), 1e-5)):.0f} дБ")
            text = self._stt.transcribe(audio)
            rejected = list(getattr(self._stt, "rejected", []))
            if kind is State.RECORDING:
                text = _without_name(text, self._cfg.wake_word)
        self._wake.reset()
        if kind is State.CONFIRMING:
            self._set_state(State.THINKING)
            self._resolve_confirmation(text)
            return
        if text:
            self._log("heard", text)
        elif rejected:
            self._log("heard", f"(не разобрал: «{' '.join(rejected)}»)")
        elif kind is State.RECORDING:
            self._log("heard", "(тишина)")
        if not text or _is_stop_command(text, self._cfg.wake_word):
            self._set_state(State.IDLE)
        else:
            self._start_turn(text)

    # ---- transitions ----------------------------------------------------------------------------

    def _set_state(self, state: State) -> None:
        if state is not self.state:
            self.state = state
            self._quiet_frames = 0
            self._log("state", state.value)

    def _capture(self, state: State, no_speech_timeout_s: float) -> None:
        self._recorder = UtteranceRecorder(self._cfg.silence_end_s, self._cfg.max_utterance_s, no_speech_timeout_s)
        if hasattr(self._vad, "reset"):
            self._vad.reset()
        self._set_state(state)

    def _listen_for_command(self) -> None:
        self._beep("wake")
        self._capture(State.RECORDING, self._cfg.no_speech_timeout_s)
        # People say "Ватсон, как дела" in one breath: the words right after the name are already in the
        # wake detector's window, so the recording starts from it.
        heard = getattr(self._wake, "heard_audio", None)
        if heard is not None and len(heard):
            self._recorder.seed(heard)

    def _start_turn(self, text: str, away: Any = None) -> None:
        self._away = away
        self._turn_active = True
        self._last_sentence = ""
        self._set_state(State.THINKING)
        self._turn_task = asyncio.create_task(self._turn(text, self._generation))

    def _start_announcement(self, text: str) -> None:
        self._last_sentence = ""
        self._beep("notify")
        chunker = SentenceChunker(self._cfg.max_spoken_chars)
        for sentence in chunker.feed(text) + chunker.flush():
            self._say(sentence)
        self._last_sentence = ""  # an announcement never opens a follow-up window
        self._speech.put_nowait((self._generation, "end", None))
        self._set_state(State.SPEAKING)

    def _start_repeat(self, text: str, read: str | None = None) -> None:
        self._last_sentence = ""  # nothing new was asked: no follow-up window
        chunker = SentenceChunker(max(self._cfg.max_spoken_chars, 2 * len(text)))  # all of it: it was cut when first said
        for sentence in chunker.feed(text) + chunker.flush():
            self._speech.put_nowait((self._generation, "again", sentence))
        if read is not None:
            self._speech.put_nowait((self._generation, "read", read))  # the tile is read to the end
        self._speech.put_nowait((self._generation, "end", None))
        self._set_state(State.SPEAKING)

    def _start_reading(self, id: str, text: str) -> None:
        self._read_now = id
        self._reading_changed()
        self._start_repeat(text, read=id)

    async def _barge_in(self) -> None:
        await self._interrupt()
        self._listen_for_command()

    async def _interrupt(self) -> None:
        self._away = None
        if self._read_now is not None:  # cut short: its "read" mark is dropped with the rest of the queue
            self._read_now = None
            self._reading_changed()
        self._generation += 1
        self._player.stop()
        task, self._turn_task, self._turn_active = self._turn_task, None, False
        await self._brain.interrupt()
        if task is not None:
            task.cancel()
        self._resolve_confirmation(_DROPPED)

    def _resolve_confirmation(self, text: str) -> None:
        future, self._confirm_future = self._confirm_future, None
        if future is not None and not future.done():
            future.set_result(text)

    def _fresh(self, text: str) -> bool:
        if self._event_current is not None and not self._event_current(text):
            self._log("info", "Событие устарело, пока ждало очереди, не пересказываю: " + text[:120])
            return False
        return True

    def _interject(self) -> bool:
        """The conversation goes on (a follow-up is coming) and news has come meanwhile: say it in one breath now,
        instead of letting it wait for a silence that may not come. True: something was said, the follow-up comes
        after it."""
        if not self._events or self.user_away():
            return False
        said = []
        while self._events:
            text, short = self._events.popleft()
            if not self._fresh(text):
                continue
            self._log("event", text)
            self._told_short.append(text)
            said.append(short or text.removeprefix("[событие]").strip())
        if not said:
            return False
        self._speech.put_nowait((self._generation, "beep", "notify"))
        chunker = SentenceChunker(self._cfg.max_spoken_chars)
        for sentence in chunker.feed("Кстати: " + " ".join(said)) + chunker.flush():
            self._speech.put_nowait((self._generation, "say", sentence))
        self._speech.put_nowait((self._generation, "end", None))
        return True

    def _after_speech(self) -> None:
        """Everything queued for this turn has been said."""
        asks = self._last_sentence.rstrip().endswith("?")
        away, self._away = self._away, None
        if away is not None:
            self._set_state(State.IDLE)  # nobody at home to go on aloud; the phone asks again itself
        elif self._last_sentence and (asks or self._cfg.follow_up_always):
            if self._interject():
                return
            self._capture(State.FOLLOW_UP, self._cfg.follow_up_s)
        else:
            self._set_state(State.IDLE)

    # ---- brain turn and speech ------------------------------------------------------------------

    def _say(self, text: str) -> None:
        chunker = SentenceChunker(self._cfg.max_spoken_chars)
        for sentence in chunker.feed(text) + chunker.flush():
            self._last_sentence = sentence
            self._speech.put_nowait((self._generation, "say", sentence))

    async def _turn(self, text: str, generation: int) -> None:
        chunker = SentenceChunker(self._cfg.max_spoken_chars)

        def say(sentences: list[str]) -> None:
            for sentence in sentences:
                self._last_sentence = sentence
                self._speech.put_nowait((generation, "say", sentence))

        try:
            if self._told_short and not text.startswith("[событие]"):
                told, self._told_short = self._told_short, []
                text = ("[события, о которых пользователю уже коротко сказано посреди разговора; подробности, "
                        "если спросит]\n" + "\n".join(told) + "\n\n" + text)
            async for delta in self._brain.ask(text):
                say(chunker.feed(delta))
            say(chunker.flush())
        except BrainError as e:
            self._log("error", str(e))
            self._speech.put_nowait((generation, "beep", "error"))
            self._speech.put_nowait((generation, "say", NO_CONNECTION))
            self._last_sentence = ""
        finally:
            if generation == self._generation:
                self._turn_active = False
                self._speech.put_nowait((generation, "end", None))

    async def _speech_worker(self) -> None:
        while True:
            generation, kind, payload = await self._speech.get()
            if generation != self._generation:
                continue  # stale: the user interrupted
            if kind == "say":
                if self.state is State.THINKING:
                    self._set_state(State.SPEAKING)
                    if self._heard_at:
                        self._log("timing", f"{time.perf_counter() - self._heard_at:.1f} с до начала ответа")
                        self._heard_at = 0.0
                away = self._away
                if away is not None:
                    self._log("said", payload)
                    if away.voice:
                        pcm, sample_rate = self._speaker.synth(payload)
                        if len(pcm):
                            away.play(pcm, sample_rate)
                else:
                    pcm, sample_rate = self._speaker.synth(payload)
                    self._log("said", payload)
                    if len(pcm):
                        if _says_name(payload, self._cfg.wake_word):
                            self._own_name_until = time.monotonic() + len(pcm) / sample_rate + _OWN_NAME_TAIL_S
                        self._voiced(pcm, sample_rate)
                        await self._player.play(pcm, sample_rate)
                if generation == self._generation and self._speech.empty() and self.state is State.SPEAKING \
                        and self._turn_active:
                    self._set_state(State.THINKING)
            elif kind == "again":  # said once already: aloud at home, but not into the conversation a second time
                pcm, sample_rate = self._speaker.synth(payload)
                if len(pcm):
                    self._voiced(pcm, sample_rate)
                    await self._player.play(pcm, sample_rate)
            elif kind == "read":
                if self._read_now == payload:
                    self._read_now = None
                    self._reading_changed()
            elif kind == "beep":
                if payload in self._cfg.beeps and self._away is None:
                    await self._player.beep(payload)
            elif kind == "call":
                payload()
            elif kind == "end" and self.state in (State.THINKING, State.SPEAKING):
                self._after_speech()

    def _voiced(self, pcm: np.ndarray, sample_rate: int) -> None:
        if self.on_voice is not None:
            try:
                self.on_voice(pcm, sample_rate)
            except Exception:  # the screen's drawing must never cost the voice a sentence
                pass

    def _beep(self, kind: str) -> None:
        if kind in self._cfg.beeps and self._away is None:
            self._spawn(self._player.beep(kind))

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
