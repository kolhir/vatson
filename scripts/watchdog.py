"""The keeper: starts the assistant, brings it back when it dies or hangs, and falls back to the last code that
worked when an edit leaves it unable to start.

It stands outside the `watson` package on purpose and uses the standard library only: an edit that breaks the
assistant must not be able to break the one who brings it back. Run it instead of `python -m watson`:

    .venv/bin/python scripts/watchdog.py

What it does:
- the assistant exits or is killed -> it is started again (with a growing pause while it keeps failing);
- the assistant is alive but its screen has not answered for `unhealthy_s` -> it is killed and started again;
- the assistant has answered for `healthy_s` on code that has not changed since it came up -> that code is copied
  aside as "the last that worked";
- the assistant fails to come up `crash_limit` times in a row on code that differs from that copy -> it is started
  from the copy ("safe mode"), told what happened, and the edited tree is left as it is to be repaired;
- the tree changes again in safe mode and loads -> the tree gets one more try; a failure goes straight back to the copy.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_CODE = ("watson", "config.toml")  # what an edit can break, and so what the copy holds
_NOT_LINKED = {".git", ".pytest_cache", ".ruff_cache", "__pycache__", *_CODE}
_IMPORTS = ("import importlib, pkgutil, watson\n"
            "for m in pkgutil.walk_packages(watson.__path__, 'watson.'):\n"
            "    if not m.name.endswith('__main__'):\n"
            "        importlib.import_module(m.name)\n")


@dataclass
class Settings:
    root: Path = ROOT
    state_dir: Path = Path.home() / ".local" / "state" / "watson"
    python: str = ""  # the interpreter the assistant runs on; the project's own by default
    url: str = "http://127.0.0.1:8765"  # the assistant's screen; "" — do not ask it, only watch the process
    poll_s: float = 5.0
    health_timeout_s: float = 5.0
    unhealthy_s: float = 180.0  # alive but silent this long (a start with the models loading fits in) -> hung
    healthy_s: float = 120.0  # answering this long -> this start has succeeded
    crash_limit: int = 3
    pauses_s: tuple = (2.0, 5.0, 15.0, 30.0, 60.0)  # before the next start, by the number of failures in a row
    quiet_s: float = 20.0  # in safe mode: the edits have settled when the tree has not changed this long
    stop_s: float = 10.0  # how long a child may take to leave before it is killed outright
    check_s: float = 120.0  # how long the "does it load" check may take
    argv: tuple = ()  # what to pass on to `python -m watson`

    def __post_init__(self) -> None:
        self.root, self.state_dir = Path(self.root), Path(self.state_dir)
        if not self.python:
            own = self.root / ".venv" / "bin" / "python"
            self.python = str(own) if own.exists() else sys.executable


def stamp(root: Path) -> str:
    """The state of the code under root: changes whenever a file of the package or the config does."""
    seen = hashlib.sha1()
    files = [root / "config.toml"]
    for folder, dirs, names in os.walk(root / "watson"):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        files += [Path(folder) / n for n in names if not n.endswith(".pyc")]
    for path in sorted(files):
        try:
            stat = path.stat()
        except OSError:
            continue
        seen.update(f"{path.relative_to(root)}|{stat.st_mtime_ns}|{stat.st_size}\n".encode())
    return seen.hexdigest()[:16]


class Copy:
    """The last code that worked: a folder that looks like the project, with the code copied and the rest linked."""

    def __init__(self, root: Path, state_dir: Path) -> None:
        self._root, self.dir, self._mark = root, state_dir / "good", state_dir / "good" / ".stamp"

    def stamp(self) -> str:
        try:
            return self._mark.read_text("utf-8").strip()
        except OSError:
            return ""

    def save(self, code_stamp: str) -> None:
        fresh, old = self.dir.with_name("good.new"), self.dir.with_name("good.old")
        for leftover in (fresh, old):
            shutil.rmtree(leftover, ignore_errors=True)
        fresh.mkdir(parents=True)
        shutil.copytree(self._root / "watson", fresh / "watson", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        if (self._root / "config.toml").exists():
            shutil.copy2(self._root / "config.toml", fresh / "config.toml")
        for entry in self._root.iterdir():  # the models, the state, the logs, the environment: the very same ones
            if entry.name not in _NOT_LINKED:
                (fresh / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
        (fresh / ".stamp").write_text(code_stamp, "utf-8")
        if self.dir.exists():
            self.dir.rename(old)
        fresh.rename(self.dir)
        shutil.rmtree(old, ignore_errors=True)


@dataclass
class Status:
    mode: str = "normal"  # normal | safe
    failures: int = 0  # starts in a row that did not succeed
    restarts: int = 0  # since the keeper itself started
    last_error: str = ""
    broken: str = ""  # the stamp of the tree that would not start
    since: float = field(default_factory=time.time)


class Keeper:
    def __init__(self, settings: Settings, clock=time.monotonic, sleep=time.sleep) -> None:
        self.s, self._clock, self._sleep = settings, clock, sleep
        self.copy = Copy(settings.root, settings.state_dir)
        self.status = Status()
        self.child: subprocess.Popen | None = None
        self._stopping = False
        self._started = self._last_ok = 0.0
        self._up_since: float | None = None  # answering without a gap since then
        self._loaded = ""  # the stamp of the tree when the running code was read
        self._good = False  # this start has succeeded
        self._probation = False  # the tree is being given one more try after safe mode
        self._told = False  # the assistant in safe mode has been told why
        self._tree, self._tree_at, self._checked = "", 0.0, ""
        self._next_start = 0.0
        settings.state_dir.mkdir(parents=True, exist_ok=True)
        self._log_path = settings.state_dir / "watchdog.log"
        self._out_path = settings.state_dir / "child.log"

    # --- telling

    def log(self, text: str) -> None:
        line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {text}"
        print(line, flush=True)
        with self._log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def _publish(self) -> None:
        data = {"mode": self.status.mode, "failures": self.status.failures, "restarts": self.status.restarts,
                "last_error": self.status.last_error, "broken": self.status.broken, "since": self.status.since,
                "pid": self.child.pid if self.child else None, "good": self.copy.stamp(), "at": time.time()}
        target = self.s.state_dir / "status.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        tmp.replace(target)

    def _tail(self) -> str:
        """Why the child left, in its own words: the end of what it printed."""
        try:
            lines = [ln for ln in self._out_path.read_text("utf-8", "replace").splitlines() if ln.strip()]
        except OSError:
            return ""
        return " | ".join(ln.strip() for ln in lines[-3:])[:600]

    # --- the child

    def _spawn(self) -> None:
        safe = self.status.mode == "safe"
        cwd = self.copy.dir if safe else self.s.root
        env = dict(os.environ, WATSON_KEEPER="1", WATSON_ROOT=str(self.s.root))
        if safe:
            env["WATSON_SAFE"] = "1"
        else:
            env.pop("WATSON_SAFE", None)
        self._loaded = self.copy.stamp() if safe else stamp(self.s.root)
        out = self._out_path.open("w", encoding="utf-8")
        try:
            self.child = subprocess.Popen([self.s.python, "-m", "watson", *self.s.argv], cwd=str(cwd), env=env,
                                          stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                          start_new_session=True)
        finally:
            out.close()
        now = self._clock()
        self._started, self._last_ok, self._up_since, self._good, self._told = now, now, None, False, False
        self.log(f"Запустил Ватсона ({'безопасный режим, прежний код' if safe else 'обычный режим'}), pid {self.child.pid}.")
        self._publish()

    def _stop_child(self) -> None:
        child = self.child
        if child is None:
            return
        for sig, wait in ((signal.SIGTERM, self.s.stop_s), (signal.SIGKILL, 5.0)):
            if child.poll() is not None:
                break
            try:  # the child alone: what it started either leaves with it (the microphone reader, the Claude process,
                child.send_signal(sig)  # both on its pipes) or is meant to outlive it (the models, the terminals, the browser)
            except ProcessLookupError:
                pass
            try:
                child.wait(wait)
            except subprocess.TimeoutExpired:
                continue
        self.child = None

    def _health(self) -> str:
        """'ok'; 'closed' — nobody listens there (it is starting, or restarting itself); 'silent' — no answer in time."""
        if not self.s.url:
            return "ok"
        try:
            with urllib.request.urlopen(self.s.url.rstrip("/") + "/api/state", timeout=self.s.health_timeout_s) as r:
                return "ok" if r.status == 200 else "silent"
        except urllib.error.HTTPError:
            return "silent"
        except urllib.error.URLError as e:
            return "closed" if isinstance(e.reason, ConnectionRefusedError) else "silent"
        except (OSError, ValueError):
            return "silent"

    def _say(self, text: str) -> bool:
        """Tell the assistant itself, as a typed line: it will say it aloud and can act on it."""
        if not self.s.url:
            return False
        request = urllib.request.Request(self.s.url.rstrip("/") + "/api/say", method="POST",
                                         data=json.dumps({"text": text}, ensure_ascii=False).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.s.health_timeout_s) as r:
                return r.status == 200
        except (OSError, urllib.error.URLError, ValueError):
            return False

    def _loads(self) -> str:
        """Does the tree's code at least load? '' if so, else what went wrong."""
        try:
            done = subprocess.run([self.s.python, "-c", _IMPORTS], cwd=str(self.s.root), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=self.s.check_s)
        except (OSError, subprocess.TimeoutExpired) as e:
            return f"проверка не выполнилась: {type(e).__name__}"
        if done.returncode == 0:
            return ""
        lines = [ln for ln in done.stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
        return lines[-1].strip()[:300] if lines else "код не загрузился"

    # --- what happened, and what to do about it

    def _failed(self, why: str) -> None:
        """The child is gone (or was put down) before or after its start succeeded."""
        s = self.status
        s.restarts += 1
        s.last_error = why
        if self._good:
            s.failures = 0
            self._next_start = self._clock()
            self.log(f"Ватсон остановился: {why or 'без объяснений'}. Поднимаю снова.")
            return
        s.failures += 1
        tree = stamp(self.s.root)
        have_copy = bool(self.copy.stamp()) and self.copy.stamp() != tree
        if s.mode == "normal" and have_copy and (self._probation or s.failures >= self.s.crash_limit):
            s.mode, s.broken, s.since, s.failures = "safe", tree, time.time(), 0
            self._tree, self._tree_at, self._checked = tree, self._clock(), tree
            self._next_start = self._clock()
            self.log(f"Ватсон не запускается на изменённом коде ({why}). Перехожу на последний рабочий.")
        else:
            pause = self.s.pauses_s[min(s.failures, len(self.s.pauses_s)) - 1]
            self._next_start = self._clock() + pause
            self.log(f"Ватсон не запустился ({s.failures} раз подряд): {why or 'без объяснений'}. Пробую через {pause:g} с.")
        self._probation = False

    def _watch_tree(self, now: float) -> None:
        """In safe mode: once the edited tree has changed, settled and loads, give it one more try."""
        tree = stamp(self.s.root)
        if tree != self._tree:
            self._tree, self._tree_at = tree, now
            return
        if tree == self._checked or now - self._tree_at < self.s.quiet_s:
            return
        self._checked = tree
        broken = self._loads()
        if broken:
            self.log(f"Код изменился, но всё ещё не загружается: {broken}")
            if self._up_since is not None:
                self._say(f"[событие] Сторож: код изменился, но всё ещё не загружается: {broken}. Остаюсь на прежнем коде.")
            return
        self.log("Код изменился и загружается: пробую вернуться на него.")
        self._stop_child()
        self.status.mode, self.status.since, self.status.failures = "normal", time.time(), 0
        self._probation = True
        self._next_start = now

    def step(self) -> None:
        """One look: at the child, at its health, at the tree."""
        now = self._clock()
        if self.child is None:
            if now >= self._next_start:
                self._spawn()
            return
        code = self.child.poll()
        if code is not None:
            self.child = None
            self._failed(f"вышел с кодом {code}: {self._tail()}" if self._tail() else f"вышел с кодом {code}")
            self._publish()
            return
        health = self._health()
        if health == "ok":
            if self._up_since is None:
                self._up_since = now
            self._last_ok = now
        else:
            if health == "closed" and self._up_since is not None:
                # It was up and its screen is gone: it is restarting itself onto the code as it is now. That is a
                # new start, to be judged anew. (A screen that is merely slow to answer says nothing of the kind.)
                self._good = False
                if self.status.mode != "safe":
                    self._loaded = stamp(self.s.root)
            self._up_since = None
            if now - self._last_ok >= self.s.unhealthy_s:
                self._stop_child()
                self._failed(f"не отвечал {self.s.unhealthy_s:g} с, остановлен")
                self._publish()
                return
        up_for = now - self._up_since if self._up_since is not None else 0.0
        if not self._good and up_for >= self.s.healthy_s:
            self._good, self._probation, self.status.failures = True, False, 0
            self.log("Ватсон работает.")
            self._publish()
        if self.status.mode == "safe":
            if self._up_since is not None and not self._told:
                self._told = self._say(
                    "[событие] Сторож: после правок Ватсон не смог запуститься, поэтому сейчас он работает в безопасном "
                    f"режиме на последнем рабочем коде. Ошибка при запуске: {self.status.last_error or 'неизвестна'}. "
                    f"Сломанные правки лежат в {self.s.root} и ждут исправления; когда код там снова начнёт загружаться, "
                    "сторож сам перезапустит Ватсона на нём.")
            self._watch_tree(now)
        elif self._good and up_for >= self.s.healthy_s and self._loaded != self.copy.stamp() \
                and stamp(self.s.root) == self._loaded:
            try:
                self.copy.save(self._loaded)
                self.log("Запомнил этот код как последний рабочий.")
            except OSError as e:
                self.log(f"Не смог сохранить рабочий код: {e}")
                self._loaded = ""  # not again until the next start
            self._publish()

    def stop(self, *_: object) -> None:
        self._stopping = True

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        self.log(f"Сторож запущен, слежу за {self.s.root}.")
        try:
            while not self._stopping:
                self.step()
                self._sleep(self.s.poll_s if self.child is not None else min(self.s.poll_s, 1.0))
        finally:
            self._stop_child()
            self._publish()
            self.log("Сторож остановлен.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Сторож Ватсона: поднимает его после падения и плохой правки.")
    parser.add_argument("--url", default=Settings.url, help="адрес экрана Ватсона; пустая строка — не опрашивать")
    parser.add_argument("--state-dir", default=str(Settings.state_dir))
    parser.add_argument("rest", nargs="*", help="что передать самому Ватсону (после --)")
    args = parser.parse_args()
    Keeper(Settings(url=args.url, state_dir=Path(args.state_dir), argv=tuple(args.rest))).run()


if __name__ == "__main__":
    main()
