"""The one line of questions: whatever the assistant wants a yes for waits here, and only one is put at a time.

At home the question is said aloud and the answer is heard (VoiceLoop). While the user is away (his last word came
from a phone) it is not said at home at all: it goes to his phone, with the buttons, and waits there up to half an
hour. Nothing in the line is dropped without a word: an answer that did not come, or a question taken off because
the user moved on, is written into the conversation (and sent to the phone while he is away), and the assistant is
told why the action was not done.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

AWAY_WAIT_S = 30 * 60.0  # how long a question put to the phone waits for its button
_ENDED_KEPT = 10  # questions already answered, for a phone that opens one from an old notification

# Why the assistant's action was not done: what the session is told in place of a yes.
REFUSED = "Пользователь не подтвердил это действие. Не повторяй попытку, скажи, что отменил."
UNANSWERED = ("Пользователь не ответил на вопрос о подтверждении вовремя. Действие не выполнено. Не повторяй попытку "
              "сама: скажи, что не дождался ответа и не стал этого делать.")
DROPPED = ("Вопрос о подтверждении снят: пользователь перебил или дал новую команду. Действие не выполнено, "
           "не повторяй его.")

_ENDINGS = ("Скажи «подтверждаю» или «нет».", "Скажи «подтверждаю».", "Можно?")


def bare(text: str) -> str:
    """The question without the spoken ending that says how to answer: on a screen the buttons say it."""
    text = text.strip()
    for ending in _ENDINGS:
        text = text.removesuffix(ending).rstrip()
    return text


class Answer:
    """What a question came to: true only for a yes. how: yes, no, timeout (nobody answered), dropped (taken off
    because the user stopped it or moved on). reason: for the assistant, why its action was not done."""

    def __init__(self, how: str) -> None:
        self.how = how

    def __bool__(self) -> bool:
        return self.how == "yes"

    @property
    def reason(self) -> str:
        return {"timeout": UNANSWERED, "dropped": DROPPED}.get(self.how, REFUSED)

    def __repr__(self) -> str:
        return f"Answer({self.how!r})"


@dataclass
class Question:
    id: int
    text: str
    strict: bool
    explain: Any = None
    remote: bool = False  # put to the phone, not said at home
    until: float | None = None  # wall clock: when a question put to the phone stops waiting
    how: str = ""  # how it ended
    asked_at: float = field(default_factory=time.time)

    def view(self) -> dict:
        return {"id": self.id, "text": bare(self.text), "strict": self.strict, "remote": self.remote,
                "until": int(self.until) if self.until else None}


# (question, strict, explain, remote, wait_s) -> yes / no / timeout / dropped
PutFn = Callable[[str, bool, Any, bool, float], Awaitable[str]]


class Asks:
    """put: how one question is put and its answer waited for (VoiceLoop.ask). away: is the user away right now.
    log: the journal, for what the user is told about a question that ended without his answer.
    on_change: (current question | None, the ones waiting, the last ones ended) every time the line changes.
    on_put: a question became the current one; on_end: (question, how) it is over."""

    def __init__(self, put: PutFn, away: Callable[[], bool] = lambda: False,
                 log: Callable[[str, str], None] | None = None, wait_s: float = AWAY_WAIT_S) -> None:
        self._put, self._away, self._wait_s = put, away, wait_s
        self._log = log or (lambda kind, text: None)
        self._ids = itertools.count(1)
        self._line: list[Question] = []  # the first one is being asked
        self._turn = asyncio.Lock()
        self._now: Question | None = None
        self.ended: deque[dict] = deque(maxlen=_ENDED_KEPT)
        self.on_change: Callable[[dict | None, list[dict], list[dict]], None] | None = None
        self.on_put: Callable[[Question], None] | None = None
        self.on_end: Callable[[Question, str], None] | None = None

    @property
    def current(self) -> Question | None:
        return self._now

    def waiting(self) -> list[Question]:
        now = self.current
        return [q for q in self._line if q is not now and q.how == ""]

    async def ask(self, text: str, strict: bool = True, explain: Any = None) -> Answer:
        question = Question(next(self._ids), text, strict, explain)
        self._line.append(question)
        self._changed()
        try:
            async with self._turn:
                if question.how:  # taken off while it waited for its turn
                    return Answer(question.how)
                self._now = question
                question.remote = bool(self._away())
                question.until = time.time() + self._wait_s if question.remote else None
                self._changed()
                if self.on_put is not None:
                    self.on_put(question)
                how = "dropped"  # cancelled: the turn that asked is gone
                try:
                    how = await self._put(text, strict, explain, question.remote, self._wait_s)
                except Exception:
                    how = "no"
                finally:
                    self._now = None
                    if not question.how:
                        self._end(question, how)
                if how == "dropped":  # the user stopped it, or moved on: the rest of the line goes with it
                    for other in self.waiting():
                        self._end(other, "dropped")
                return Answer(question.how)
        finally:
            if question in self._line:
                self._line.remove(question)
            self._changed()

    def _end(self, question: Question, how: str) -> None:
        question.how = how
        self.ended.append({**question.view(), "how": how})
        text = bare(question.text)
        if how == "timeout":
            wait = f"{round(self._wait_s / 60)} мин" if self._wait_s >= 60 else f"{round(self._wait_s)} с"
            self._log("notice", f"Не дождался ответа ({wait}), не стал делать: {text}" if question.remote
                      else f"Не дождался ответа, не стал делать: {text}")
        elif how == "dropped":
            self._log("notice", f"Вопрос снят, не стал делать: {text}")
        if self.on_end is not None:
            self.on_end(question, how)

    def _changed(self) -> None:
        if self.on_change is not None:
            now = self.current
            self.on_change(now.view() if now else None, [q.view() for q in self.waiting()], list(self.ended))
