"""The keeper against real processes: a tiny stand-in for the assistant that it starts, kills and falls back from."""
import importlib.util
import json
import os
import signal
import socket
import sys
import time
import urllib.request
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("watchdog", Path(__file__).resolve().parent.parent / "scripts" / "watchdog.py")
assert _spec and _spec.loader
watchdog = importlib.util.module_from_spec(_spec)
sys.modules["watchdog"] = watchdog
_spec.loader.exec_module(watchdog)

# The stand-in: answers /api/state with the version of its code and where it runs from, writes down what it is told.
_MAIN = '''
import json, os, signal, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from watson.core import VERSION, start

start()
ROOT = Path(__file__).resolve().parent.parent
REAL = Path(os.environ["WATSON_ROOT"])

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = json.dumps({"version": VERSION, "root": str(ROOT), "safe": os.environ.get("WATSON_SAFE", ""),
                           "pid": os.getpid(), "state": (ROOT / "ui" / "x.txt").read_text()}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        text = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"]
        with (REAL / "told.txt").open("a") as f: f.write(text + "\\n")
        self.send_response(200); self.end_headers(); self.wfile.write(b"{}")

HTTPServer.allow_reuse_address = True
server = HTTPServer(("127.0.0.1", int(os.environ["FAKE_PORT"])), H)

def again(*a):  # restarting itself in place takes a while, and the screen is gone meanwhile
    server.socket.close()
    time.sleep(0.5)
    os.execv(sys.executable, [sys.executable, "-m", "watson"])

signal.signal(signal.SIGUSR1, again)
server.serve_forever()
'''
_GOOD = "VERSION = {v}\ndef start():\n    pass\n"
_CRASHES = "VERSION = {v}\ndef start():\n    raise RuntimeError('сломано в версии {v}')\n"
_NO_LOAD = "VERSION = {v}\ndef start(:\n"
_HANGS = "import time\nVERSION = {v}\ndef start():\n    time.sleep(600)\n"

_tick = [0]


def write_code(root: Path, template: str, version: int) -> None:
    """An edit: the mtime always moves on, even when two edits fall into one tick of the clock."""
    path = root / "watson" / "core.py"
    path.write_text(template.format(v=version), "utf-8")
    _tick[0] += 1
    moment = time.time() + _tick[0]
    os.utime(path, (moment, moment))


@pytest.fixture
def world(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "watson").mkdir(parents=True)
    (root / "ui").mkdir()
    (root / "ui" / "x.txt").write_text("state")
    (root / "config.toml").write_text("")
    (root / "watson" / "__init__.py").write_text("")
    (root / "watson" / "__main__.py").write_text(_MAIN)
    write_code(root, _GOOD, 1)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("FAKE_PORT", str(port))
    settings = watchdog.Settings(root=root, state_dir=tmp_path / "state", python=sys.executable,
                                 url=f"http://127.0.0.1:{port}", poll_s=0.05, health_timeout_s=0.5, unhealthy_s=2.0,
                                 healthy_s=0.4, crash_limit=3, pauses_s=(0.05, 0.05, 0.1), quiet_s=0.3, stop_s=2.0,
                                 check_s=20.0)
    keeper = watchdog.Keeper(settings)
    keeper.log = lambda text: logged.append(text)
    logged: list[str] = []
    keeper.logged = logged
    yield keeper
    keeper._stop_child()


def seen(keeper) -> dict | None:
    try:
        with urllib.request.urlopen(keeper.s.url + "/api/state", timeout=0.5) as r:
            return json.loads(r.read())
    except OSError:
        return None


def until(keeper, cond, timeout=20.0):
    """Let the keeper look around until cond holds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        keeper.step()
        got = cond()
        if got:
            return got
        time.sleep(keeper.s.poll_s)
    raise AssertionError(f"не дождался; журнал: {keeper.logged}")


def running(keeper, version: int, safe: bool = False):
    def cond():
        got = seen(keeper)
        return got if got and got["version"] == version and bool(got["safe"]) == safe else None
    return until(keeper, cond)


def test_starts_the_assistant_and_brings_it_back_when_it_is_killed(world):
    first = running(world, 1)
    os.kill(first["pid"], signal.SIGKILL)
    second = until(world, lambda: (got := seen(world)) and got["pid"] != first["pid"] and got)
    assert second["version"] == 1 and world.status.restarts == 1 and world.status.mode == "normal"


def test_code_that_has_worked_is_put_aside_with_the_rest_linked(world):
    running(world, 1)
    until(world, lambda: world.copy.stamp())
    good = world.copy.dir
    assert (good / "watson" / "core.py").read_text() == _GOOD.format(v=1) and not (good / "watson").is_symlink()
    assert (good / "ui").is_symlink() and (good / "ui" / "x.txt").read_text() == "state"
    assert world.copy.stamp() == watchdog.stamp(world.s.root)


def test_an_edit_that_cannot_start_falls_back_to_the_code_that_worked(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    write_code(world.s.root, _CRASHES, 2)
    os.kill(first["pid"], signal.SIGKILL)  # as if it restarted itself onto the edit
    back = running(world, 1, safe=True)
    assert back["root"] == str(world.copy.dir) and back["state"] == "state"
    assert world.status.mode == "safe" and "сломано в версии 2" in world.status.last_error
    told = until(world, lambda: (world.s.root / "told.txt").exists() and (world.s.root / "told.txt").read_text())
    assert "безопасном" in told and "сломано в версии 2" in told and told.count("\n") == 1
    assert (world.s.root / "watson" / "core.py").read_text() == _CRASHES.format(v=2)  # the edit is left to be repaired
    status = json.loads((world.s.state_dir / "status.json").read_text())
    assert status["mode"] == "safe" and status["broken"] == watchdog.stamp(world.s.root)


def test_a_repair_brings_it_back_onto_the_tree_and_becomes_the_new_good_code(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    old = world.copy.stamp()
    write_code(world.s.root, _CRASHES, 2)
    os.kill(first["pid"], signal.SIGKILL)
    running(world, 1, safe=True)
    write_code(world.s.root, _GOOD, 3)
    back = running(world, 3)
    assert back["root"] == str(world.s.root) and world.status.mode == "normal"
    until(world, lambda: world.copy.stamp() != old)
    assert (world.copy.dir / "watson" / "core.py").read_text() == _GOOD.format(v=3)


def test_a_repair_that_does_not_load_is_not_even_tried(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    write_code(world.s.root, _CRASHES, 2)
    os.kill(first["pid"], signal.SIGKILL)
    safe = running(world, 1, safe=True)
    write_code(world.s.root, _NO_LOAD, 3)
    until(world, lambda: any("всё ещё не загружается" in line for line in world.logged))
    assert seen(world)["pid"] == safe["pid"] and world.status.mode == "safe"


def test_a_repair_that_loads_but_dies_gets_one_try_only(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    write_code(world.s.root, _CRASHES, 2)
    os.kill(first["pid"], signal.SIGKILL)
    running(world, 1, safe=True)
    before = world.status.restarts
    write_code(world.s.root, _CRASHES, 3)
    until(world, lambda: "сломано в версии 3" in world.status.last_error)
    running(world, 1, safe=True)
    assert world.status.restarts == before + 1 and world.status.mode == "safe"


def test_a_hung_assistant_is_put_down_and_started_again(world):
    write_code(world.s.root, _HANGS, 1)
    until(world, lambda: world.child is not None)
    pid = world.child.pid
    until(world, lambda: any("не отвечал" in line for line in world.logged))
    until(world, lambda: world.child is not None and world.child.pid != pid)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_failing_on_the_very_code_that_worked_does_not_pretend_to_fall_back(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    (world.s.root / "watson" / "__main__.py").write_text("raise SystemExit(3)\n")
    world.copy.save(watchdog.stamp(world.s.root))  # the tree and the copy are the same code: the trouble is elsewhere
    os.kill(first["pid"], signal.SIGKILL)
    until(world, lambda: world.status.failures >= 4)
    assert world.status.mode == "normal"


def test_an_edit_the_assistant_has_not_picked_up_is_not_taken_for_working_code(world):
    running(world, 1)
    until(world, lambda: world.copy.stamp())
    old = world.copy.stamp()
    write_code(world.s.root, _CRASHES, 2)  # edited, but the running one is still the old code
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        world.step()
        time.sleep(world.s.poll_s)
    assert world.copy.stamp() == old and (world.copy.dir / "watson" / "core.py").read_text() == _GOOD.format(v=1)


def test_code_it_restarted_itself_onto_becomes_the_good_code_once_it_has_worked(world):
    first = running(world, 1)
    until(world, lambda: world.copy.stamp())
    old = world.copy.stamp()
    write_code(world.s.root, _GOOD, 2)
    os.kill(first["pid"], signal.SIGUSR1)  # it restarts itself in place: the same process, the keeper is not asked
    second = running(world, 2)
    assert second["pid"] == first["pid"] and world.status.restarts == 0
    until(world, lambda: world.copy.stamp() != old)
    assert (world.copy.dir / "watson" / "core.py").read_text() == _GOOD.format(v=2)


def test_a_copy_of_the_real_code_loads_and_finds_the_real_models_and_state(tmp_path):
    import subprocess

    root = watchdog.ROOT
    (root / "models").mkdir(exist_ok=True)  # a fresh clone has none until the first start downloads them
    (root / "ui").mkdir(exist_ok=True)
    copy = watchdog.Copy(root, tmp_path)
    copy.save(watchdog.stamp(root))
    probe = watchdog._IMPORTS + ("import watson.cli as c, watson.tts as t, watson.models as m\n"
                                 "print(c.ROOT); print(t.MODELS_DIR.resolve()); print(m.SOCKET.parent.resolve())\n")
    done = subprocess.run([watchdog.Settings(root=root).python, "-c", probe], cwd=str(copy.dir), capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.split() == [str(copy.dir), str(root / "models"), str(root / "ui")]
