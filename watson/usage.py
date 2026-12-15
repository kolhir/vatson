"""How much of the Claude subscription is used: the limit lines of `claude -p "/usage"`, read and kept for a while.

The command answers with lines like
    Current session: 99% used · resets Dec 10, 3pm (Europe/Berlin)
    Current week (all models): 43% used · resets Dec 14, 6pm (Europe/Berlin)
and then a long story about what eats the limit; only the limit lines are taken."""
from __future__ import annotations

import asyncio
import re
import subprocess
import time
from typing import Awaitable, Callable

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_LINE = re.compile(r"^[ \t]*(?P<what>[^:\n]{1,80}?)[ \t]*:[ \t]*(?P<used>\d{1,3})[ \t]*%[ \t]*used"
                   r"(?:[ \t]*[·•|,-][ \t]*resets[ \t]+(?P<resets>[^\n]*?))?[ \t]*$", re.MULTILINE | re.IGNORECASE)
_ZONE = re.compile(r"\s*\([^()]*\)\s*$")  # "(Europe/Berlin)" at the end: the phone is in the same zone anyway


def _label(what: str) -> str:
    if what.lower() == "current session":
        return "5 часов"
    week = re.fullmatch(r"current week(?:\s*\((?P<who>[^()]+)\))?", what, re.IGNORECASE)
    if week is None:
        return what  # a limit not known yet: under its own name
    who = (week["who"] or "").strip()
    if not who:
        return "Неделя"
    return "Неделя, все модели" if who.lower() == "all models" else f"Неделя, {who}"


def parse(text: str) -> list[dict]:
    """The limits in the command's answer, in its order: [{"label", "used" (percent), "resets"}]. Nothing for junk."""
    items = []
    for m in _LINE.finditer(_ANSI.sub("", text or "")):
        items.append({"label": _label(m["what"].strip()), "used": min(100, int(m["used"])),
                      "resets": _ZONE.sub("", m["resets"] or "").strip()})
    return items


async def read_usage(timeout: float = 90.0, claude: str = "claude", cwd: str | None = None) -> str:
    """The text `claude -p "/usage"` answers. Raises RuntimeError with the reason on failure."""
    try:
        proc = await asyncio.create_subprocess_exec(claude, "-p", "/usage", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, cwd=cwd, start_new_session=True)
    except OSError as e:
        raise RuntimeError(f"claude не запустился: {e}") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as e:
        proc.kill()
        raise RuntimeError("claude не ответил вовремя") from e
    except asyncio.CancelledError:
        proc.kill()
        raise
    text = out.decode("utf-8", "ignore").strip()
    if proc.returncode != 0 or not text:
        raise RuntimeError((err.decode("utf-8", "ignore").strip() or text or "пустой ответ")[:200])
    return text


class Usage:
    """The limits, asked of claude at most once every `every` seconds (a press of "refresh" may ask sooner, but not
    more often than once every `fresh_every`), one run at a time. When a run fails the last good answer is given,
    with the error and the time it was taken."""

    def __init__(self, run: Callable[[], Awaitable[str]] = read_usage, every: float = 300.0, fresh_every: float = 30.0,
                 clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time) -> None:
        self._run, self._every, self._fresh_every, self._clock, self._now = run, every, fresh_every, clock, now
        self._items: list[dict] = []
        self._at: float | None = None  # when the items were taken (seconds since the epoch)
        self._error = ""
        self._tried: float | None = None  # when the last run started (clock)
        self._running: asyncio.Task | None = None

    def _answer(self) -> dict:
        return {"ok": not self._error, "at": self._at, "items": list(self._items), "error": self._error}

    async def _refresh(self) -> None:
        try:
            items = parse(await self._run())
            if not items:
                raise RuntimeError("в ответе claude нет лимитов")
        except Exception as e:
            self._error = str(e)[:200] or type(e).__name__
            return
        self._items, self._at, self._error = items, self._now(), ""

    async def get(self, fresh: bool = False) -> dict:
        """{"ok", "at", "items", "error"}; fresh: the user asked to look again."""
        if self._running is None:
            wait = self._fresh_every if fresh else self._every
            if self._tried is None or self._clock() - self._tried >= wait:
                self._tried = self._clock()
                self._running = asyncio.create_task(self._refresh())
                self._running.add_done_callback(lambda _: setattr(self, "_running", None))
        if self._running is not None:
            await asyncio.shield(self._running)  # whoever stops waiting does not stop the run for the others
        return self._answer()
