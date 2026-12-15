"""The user's projects and a way to start a new Claude Code session in one of them, in a terminal window."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from watson.sessions import PROJECTS_DIR

# An interactive shell, so the session gets the same environment (proxy, PATH) as one started by hand.
_START = 'exec claude "$@"'


class Desk:
    def __init__(self, home: Path = Path.home(), root: Path | None = None, projects_dir: Path = PROJECTS_DIR,
                 terminal: str = "gnome-terminal", run: Callable[[list[str]], object] | None = None) -> None:
        self._home, self._root = home.resolve(), (root or home / "developing")
        self._projects_dir, self._terminal = projects_dir, terminal
        self._run = run or (lambda cmd: subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                         stderr=subprocess.DEVNULL, start_new_session=True))

    def _folders(self) -> list[Path]:
        found = [self._home]
        try:
            for top in sorted(self._root.iterdir()):
                if not top.is_dir() or top.name.startswith("."):
                    continue
                found.append(top)
                try:
                    found += [p for p in sorted(top.iterdir()) if (p / ".git").exists()]
                except OSError:
                    pass
        except OSError:
            pass
        return found

    def _used(self, folder: Path) -> float:
        try:
            return (self._projects_dir / re.sub(r"[^A-Za-z0-9]", "-", str(folder))).stat().st_mtime
        except OSError:
            return 0.0

    def find(self, query: str = "", limit: int = 20) -> list[dict]:
        """Folders a session can start in, those Claude worked in most recently first."""
        needle = query.strip().lower()
        rows = []
        for folder in self._folders():
            name = "~" if folder == self._home else str(folder.relative_to(self._root))
            if needle in name.lower():
                rows.append((-self._used(folder), name.lower(), {"path": str(folder), "name": name}))
        return [row for _, _, row in sorted(rows, key=lambda r: r[:2])[:limit]]

    def open(self, cwd: str, text: str = "") -> bool:
        try:
            folder = Path(cwd).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return False
        if not folder.is_dir() or not folder.is_relative_to(self._home):
            return False
        text = text.strip()
        try:
            self._run([self._terminal, f"--working-directory={folder}", "--", "bash", "-ic", _START, "claude",
                       *([text] if text else [])])
        except OSError:
            return False
        return True
