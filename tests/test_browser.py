import subprocess

from watson.browser import Browser
from watson.screen import Screen
from watson.ui import UiHub


class Spawned:
    """Stands in for the browser process: it answers on its port from the moment it is started."""

    def __init__(self, comes_up: bool = True) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.up = False
        self._comes_up = comes_up

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        self.up = self._comes_up

    def probe(self) -> bool:
        return self.up


def browser(tmp_path, spawned, command="true"):
    return Browser(command, str(tmp_path / "profile"), 9444, spawn=spawned, probe=spawned.probe, wait_s=0.5)


def test_opening_starts_the_browser_on_its_own_profile_with_a_local_debugging_port(tmp_path):
    spawned = Spawned()
    text, ok = browser(tmp_path, spawned).open("https://shop.example")
    assert ok and "Открыл" in text
    argv, kwargs = spawned.calls[0]
    assert argv[0] == "true" and argv[-1] == "https://shop.example"
    assert f"--user-data-dir={tmp_path / 'profile'}" in argv
    assert "--remote-debugging-port=9444" in argv and "--remote-debugging-address=127.0.0.1" in argv
    assert kwargs["start_new_session"] is True and kwargs["stdout"] is subprocess.DEVNULL
    assert (tmp_path / "profile").stat().st_mode & 0o777 == 0o700


def test_opening_a_running_browser_raises_its_window_instead_of_waiting(tmp_path):
    spawned = Spawned()
    spawned.up = True
    text, ok = browser(tmp_path, spawned).open()
    assert ok and "уже работал" in text and len(spawned.calls) == 1
    assert not spawned.calls[0][0][-1].startswith("http")


def test_a_browser_that_never_answers_is_reported_not_waited_for_forever(tmp_path):
    text, ok = browser(tmp_path, Spawned(comes_up=False)).open()
    assert ok is False and "порт не отвечает" in text


def test_only_web_addresses_are_opened_and_a_missing_browser_is_named(tmp_path):
    spawned = Spawned()
    assert browser(tmp_path, spawned).open("file:///etc/passwd")[1] is False
    assert browser(tmp_path, spawned).open("--proxy-server=evil")[1] is False
    text, ok = browser(tmp_path, spawned, command="no-such-browser-xyz").open()
    assert ok is False and "не установлен" in text
    assert spawned.calls == []


def test_a_real_process_is_started_detached(tmp_path):
    seen = tmp_path / "seen"
    script = tmp_path / "fake-browser"
    script.write_text(f'#!/bin/sh\necho "$@" > {seen}\n')
    script.chmod(0o755)
    b = Browser(str(script), str(tmp_path / "profile"), 9444, probe=lambda: seen.exists(), wait_s=5.0)
    text, ok = b.open("https://example.com")
    assert ok, text
    assert "--remote-debugging-port=9444" in seen.read_text() and "https://example.com" in seen.read_text()


def test_playwright_is_attached_to_this_browser_not_to_one_of_its_own(tmp_path):
    server = browser(tmp_path, Spawned()).mcp_server(str(tmp_path / "out"))
    assert server["command"] == "npx" and "@playwright/mcp@latest" in server["args"]
    at = server["args"].index("--cdp-endpoint")
    assert server["args"][at + 1] == "http://127.0.0.1:9444"
    assert server["args"][server["args"].index("--output-dir") + 1] == str(tmp_path / "out")


def test_the_screen_opens_the_browser_and_says_so_when_there_is_none(tmp_path):
    hub = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True)
    spawned = Spawned()
    assert Screen(hub, browser(tmp_path, spawned)).browser("https://ozon.ru")[1] is True
    text, ok = Screen(hub).browser()
    assert ok is False and "выключен" in text
