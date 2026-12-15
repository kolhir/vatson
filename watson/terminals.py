"""Terminals of the workstation: shells and SSH connections that live in tmux, on a tmux server of their own
(socket `watson`), so they survive a page reload and a restart of the assistant. The page attaches to one
through a pty (see watson/web); nothing here types into a terminal."""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

_HOST = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*", re.ASCII)
_RECENT = 12
_AFTER_SSH = '"$1" -- "$2"; code=$?; printf "\\n[ssh завершился, код %s] Enter — закрыть окно. " "$code"; read _'
_SETUP = [("status", "off"), ("mouse", "on"), ("history-limit", "20000"), ("escape-time", "10"),
          ("default-terminal", "xterm-256color"), ("focus-events", "on")]


class TerminalError(ValueError):
    """Said to whoever asked, as is."""


def _clean_env() -> dict[str, str]:
    """The shell is the user's, not the assistant's: without its virtualenv."""
    env = dict(os.environ)
    venv = env.pop("VIRTUAL_ENV", None)
    if venv:
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if not p.startswith(venv))
    env.pop("TMUX", None)
    return env


_FOREIGN = "u."  # ids of terminals that live in the user's own tmux; a tmux session name never has a dot
_TMUX_NAME = re.compile(r"[\w@%+=,-]{1,80}")


class Terminals:
    def __init__(self, path: Path | None = None, socket: str = "watson", home: Path | None = None,
                 ssh_config: Path | None = None) -> None:
        self._path, self._socket = path, socket
        self._home = home or Path.home()
        self._ssh_config = ssh_config or Path.home() / ".ssh" / "config"
        self.ssh = "ssh"
        self.on_change: Callable[[], None] = lambda: None
        self._seq, self._terms, self._recent = 0, {}, []
        if path and path.is_file():
            try:
                saved = json.loads(path.read_text("utf-8"))
                self._seq = int(saved.get("seq", 0))
                self._terms = {str(k): dict(v) for k, v in saved.get("terms", {}).items()}
                self._recent = [str(h) for h in saved.get("recent", [])]
            except (ValueError, TypeError, AttributeError):
                pass
        self._alive: set[str] = set()
        self._panes: dict[int, str] = {}  # pid of what a terminal started -> the terminal
        self._own = ["tmux"]  # the user's own tmux, where sessions he started himself may live
        self._theirs: set[str] = set()  # the sessions of that tmux
        self.refresh(announce=False)

    # ---- tmux ---------------------------------------------------------------------------------

    def _argv(self, *args: str) -> list[str]:
        return ["tmux", "-L", self._socket, "-f", "/dev/null", *args]

    def _tmux(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self._argv(*args), capture_output=True, text=True, env=_clean_env(), timeout=10)

    def attach(self, id: str) -> list[str]:
        """The command whose terminal shows this one."""
        if id.startswith(_FOREIGN):
            return [*self._own, "attach-session", "-t", "=" + id[len(_FOREIGN):]]
        return self._argv("attach-session", "-t", id)

    def foreign(self, where: str) -> str | None:
        """The id under which a pane of the user's own tmux (as a session's registry names it: name:@window.%pane)
        is shown here. Such a terminal is only looked into: it is not listed as ours and never ended by us."""
        name = where.split(":", 1)[0]
        return _FOREIGN + name if name in self._theirs and _TMUX_NAME.fullmatch(name) else None

    def shutdown(self) -> None:
        """Ends every terminal. For tests; the assistant leaves them running."""
        self._tmux("kill-server")
        with contextlib.suppress(OSError):  # tmux leaves the socket file behind
            (Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / self._socket).unlink()

    # ---- what is there --------------------------------------------------------------------------

    def _save(self) -> None:
        if self._path:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": self._seq, "terms": self._terms, "recent": self._recent}, ensure_ascii=False, indent=1), "utf-8")
            tmp.replace(self._path)

    def refresh(self, announce: bool = True) -> bool:
        """Look at tmux again; True if a terminal has ended since the last look."""
        try:
            got = self._tmux("list-panes", "-a", "-F", "#{session_name} #{pane_pid}")
        except (OSError, subprocess.TimeoutExpired):
            return False
        try:
            theirs = subprocess.run([*self._own, "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True,
                                    env=_clean_env(), timeout=10)
            self._theirs = set(theirs.stdout.splitlines()) if theirs.returncode == 0 else set()
        except (OSError, subprocess.TimeoutExpired):
            self._theirs = set()
        rows = [line.split() for line in got.stdout.splitlines()] if got.returncode == 0 else []
        self._alive = {row[0] for row in rows if row}
        self._panes = {int(row[1]): row[0] for row in rows if len(row) == 2 and row[1].isdigit()}
        gone = [id for id in self._terms if id not in self._alive]
        for id in gone:
            del self._terms[id]
        if gone:
            self._save()
            if announce:
                self.on_change()
        return bool(gone)

    def exists(self, id: str) -> bool:
        if id.startswith(_FOREIGN):
            return id[len(_FOREIGN):] in self._theirs
        return id in self._terms and id in self._alive

    def listing(self) -> list[dict]:
        return [{"id": id, "runs": "", **meta} for id, meta in self._terms.items() if id in self._alive]

    def owner(self, pid: int) -> str | None:
        """The terminal this process runs in (it or one of its parents is what the terminal started)."""
        for _ in range(12):
            if pid <= 1:
                return None
            if pid in self._panes:
                return self._panes[pid] if self._panes[pid] in self._terms else None
            try:
                pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                return None
        return None

    def hosts(self) -> list[str]:
        """Hosts to offer: the ones used from here, newest first, then the ones named in the ssh config."""
        named: set[str] = set()
        try:
            for line in self._ssh_config.read_text("utf-8", "replace").splitlines():
                words = line.split("#")[0].replace("=", " ").split()
                if len(words) > 1 and words[0].lower() == "host":
                    named.update(w for w in words[1:] if _HOST.fullmatch(w))
        except OSError:
            pass
        return self._recent + sorted(named - set(self._recent), key=str.lower)

    # ---- changes --------------------------------------------------------------------------------

    def create(self, cwd: str = "", host: str = "", title: str = "", command: list[str] | None = None, runs: str = "") -> str:
        """command: a program to run instead of a shell (never taken from the page as is); runs: what it is."""
        host = host.strip()
        if host and (len(host) > 255 or not _HOST.fullmatch(host)):
            raise TerminalError("Имя сервера — как для ssh: host или user@host, без пробелов и ключей.")
        folder = Path(cwd).expanduser() if cwd.strip() else self._home
        if not folder.is_absolute() or not folder.is_dir():
            raise TerminalError(f"Папки {cwd} нет.")
        self._seq += 1
        id = f"t{self._seq}"
        command = ["sh", "-c", _AFTER_SSH, "sh", self.ssh, host] if host else list(command or [])
        setup = [word for key, value in _SETUP for word in (";", "set-option", "-g", key, value)]
        try:
            made = self._tmux("new-session", "-d", "-s", id, "-x", "120", "-y", "32", "-c", str(folder), *command, *setup)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise TerminalError(f"tmux не запустился: {e}") from e
        if made.returncode != 0:
            raise TerminalError(f"tmux не запустился: {made.stderr.strip()[:200]}")
        self._terms[id] = {"title": " ".join(title.split())[:60] or host or ("~" if folder == self._home else folder.name or "/"), "host": host, "cwd": str(folder), "runs": runs}
        if host:
            self._recent = [host, *[h for h in self._recent if h != host]][:_RECENT]
        self._alive.add(id)
        self._save()
        self.on_change()
        return id

    def kill(self, id: str) -> bool:
        if id not in self._terms:
            return False
        self._tmux("kill-session", "-t", id)
        del self._terms[id]
        self._alive.discard(id)
        self._save()
        self.on_change()
        return True
