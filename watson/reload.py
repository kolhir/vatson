"""Picking up edits while the assistant runs, so that it need not be restarted by hand after every change.

Three kinds of files, three ways:
- the page (html, js, css): the page is told its build has changed and reloads itself;
- the voice prompt: the brain is reconnected to the same conversation with the new prompt;
- the code and the config: the assistant restarts itself, since replacing code inside a running process leaves
  half of the objects old. It waits until the edits have settled and it is neither talking nor working, checks
  that the new code at least loads, and only then goes.
"""
from __future__ import annotations

import asyncio
import hashlib
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

_CHECK = ("import importlib, pkgutil, watson\n"
          "for m in pkgutil.walk_packages(watson.__path__, 'watson.'):\n"
          "    if not m.name.endswith('__main__'):\n"
          "        importlib.import_module(m.name)\n")


async def imports_ok(root: Path, timeout: float = 60.0) -> str:
    """Does every module of the code under root load? '' if so, else the last line of what went wrong."""
    try:
        proc = await asyncio.create_subprocess_exec(sys.executable, "-c", _CHECK, cwd=str(root), stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (OSError, asyncio.TimeoutError) as e:
        return f"проверка не выполнилась: {e or type(e).__name__}"
    if proc.returncode == 0:
        return ""
    lines = [line for line in err.decode("utf-8", "replace").strip().splitlines() if line.strip()]
    where = next((line.strip() for line in reversed(lines) if line.lstrip().startswith("File ")), "")
    return (f"{lines[-1].strip()} ({where})" if where else lines[-1].strip())[:300] if lines else "код не загрузился"


def _stamp(paths: Iterable[Path]) -> str:
    seen = hashlib.sha1()
    for path in sorted(paths):
        try:
            stat = path.stat()
        except OSError:
            continue
        seen.update(f"{path}|{stat.st_mtime_ns}|{stat.st_size}\n".encode())
    return seen.hexdigest()[:16]


class Reloader:
    def __init__(self, root: Path, set_build: Callable[[str], None], is_idle: Callable[[], bool],
                 on_prompt: Callable[[], Awaitable[None]], on_restart: Callable[[], None],
                 log: Callable[[str, str], None], check: Callable[[Path], Awaitable[str]] = imports_ok,
                 quiet_s: float = 6.0, idle_s: float = 3.0) -> None:
        self._root, self._set_build, self._is_idle = root, set_build, is_idle
        self._on_prompt, self._on_restart, self._log, self._check = on_prompt, on_restart, log, check
        self._quiet_s, self._idle_s = quiet_s, idle_s
        self._build: str | None = None
        self._code, self._prompt = self._code_stamp(), self._prompt_stamp()
        self._code_due = self._prompt_due = False
        self._changed_at = 0.0
        self._idle_since: float | None = None
        self._checked = ""  # the state of the code that was checked last

    def _code_stamp(self) -> str:
        return _stamp([*(self._root / "watson").rglob("*.py"), self._root / "config.toml"])

    def _prompt_stamp(self) -> str:
        return _stamp([self._root / "watson" / "voice_prompt.md"])

    def _page_stamp(self) -> str:
        web = self._root / "watson" / "web"
        return _stamp([web / "index.html", *(web / "app").glob("*")])

    async def tick(self, now: float) -> bool:
        """One look at the files; True when the assistant should restart now (on_restart has been called)."""
        page = self._page_stamp()
        if page != self._build:
            self._build = page
            self._set_build(page)
        code, prompt = self._code_stamp(), self._prompt_stamp()
        if code != self._code:
            self._code, self._code_due, self._changed_at = code, True, now
        if prompt != self._prompt:
            self._prompt, self._prompt_due, self._changed_at = prompt, True, now
        if not self._is_idle():
            self._idle_since = None
            return False
        if self._idle_since is None:
            self._idle_since = now
        if now - self._changed_at < self._quiet_s or now - self._idle_since < self._idle_s:
            return False
        if self._code_due:
            if self._checked != code:
                self._checked = code
                broken = await self._check(self._root)
                if broken:
                    self._code_due = False  # until the next edit
                    self._log("error", f"Код изменился, но не загружается, работаю на прежнем: {broken}")
                    return False
            self._code_due = self._prompt_due = False  # a restart reads the prompt anew as well
            self._on_restart()
            return True
        if self._prompt_due:
            self._prompt_due = False
            await self._on_prompt()
        return False

    async def run(self, poll_s: float = 1.0) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(poll_s)
            try:
                if await self.tick(loop.time()):
                    return
            except Exception as e:  # a watcher that dies silently would leave stale code running unnoticed
                self._log("error", f"Слежение за правками споткнулось: {e}")
