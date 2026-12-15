"""The assistant's own browser: a real browser with a profile of its own, where the user signs in to the
sites the assistant may visit as him. Playwright reaches it through the debugging port, open to this machine only.

The profile is separate on purpose: a page may carry text written to steer an assistant, and here it can
reach only the sites the user signed in to for it, not his mail or bank."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any


class Browser:
    def __init__(self, command: str, profile: str, port: int, spawn: Callable[..., Any] = subprocess.Popen,
                 probe: Callable[[], bool] | None = None, wait_s: float = 15.0) -> None:
        self._command = command
        self._profile = os.path.expanduser(profile)
        self._port = port
        self._spawn = spawn
        self._probe = probe or self._answers
        self._wait_s = wait_s

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def _answers(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.endpoint}/json/version", timeout=1.0) as r:
                return "webSocketDebuggerUrl" in json.load(r)
        except (OSError, ValueError, urllib.error.URLError):
            return False

    def running(self) -> bool:
        return self._probe()

    def argv(self, url: str = "") -> list[str]:
        args = [self._command, f"--user-data-dir={self._profile}", f"--remote-debugging-port={self._port}",
                "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check"]
        return args + ([url] if url else [])

    def open(self, url: str = "") -> tuple[str, bool]:
        """Brings the browser up on the user's screen. Started again while it runs, the browser hands the
        address to its running window and raises it, so one command serves both cases."""
        if url and not url.startswith(("http://", "https://")):
            return "Адрес должен начинаться с http:// или https://.", False
        if shutil.which(self._command) is None and not os.path.isfile(self._command):
            return f"Браузер «{self._command}» не установлен: поправь browser_command в config.toml.", False
        was_running = self.running()
        os.makedirs(self._profile, mode=0o700, exist_ok=True)
        try:
            self._spawn(self.argv(url), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        start_new_session=True)
        except OSError as e:
            return f"Браузер не запустился: {e}", False
        deadline = time.monotonic() + self._wait_s
        while not was_running and not self.running():
            if time.monotonic() >= deadline:
                return ("Окно браузера открылось, но отладочный порт не отвечает: похоже, этот профиль уже открыт "
                        "без порта. Пусть пользователь закроет это окно, потом открой браузер снова."), False
            time.sleep(0.3)
        where = f" на странице {url}" if url else ""
        if was_running:
            return f"Браузер уже работал, вывел его окно вперёд{where}. Инструменты mcp__browser__ с ним связаны.", True
        return (f"Открыл свой браузер на экране пользователя{where}. Входы на сайты в нём сохраняются; где входа нет, "
                "пользователь входит сам в этом окне. Инструменты mcp__browser__ с ним связаны."), True

    def mcp_server(self, output_dir: str) -> dict[str, Any]:
        """Playwright's MCP server, attached to this browser instead of starting one of its own."""
        return {"type": "stdio", "command": "npx",
                "args": ["-y", "@playwright/mcp@latest", "--cdp-endpoint", self.endpoint,
                         "--output-dir", os.path.expanduser(output_dir)]}
