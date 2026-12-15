from starlette.testclient import TestClient

from watson.ui import UiHub
from watson.web import build_app


class FakeLoop:
    def __init__(self) -> None:
        self.said: list[str] = []
        self.typed: list[tuple] = []  # (text, where the answer goes)
        self.answers: list[bool] = []
        self.stops = 0
        self.repeated: list[str] = []
        self.reading: list[tuple[str, str]] = []

    def repeat(self, text: str) -> None:
        self.repeated.append(text)

    def read_aloud(self, id: str, text: str) -> None:
        self.reading.append((id, text))

    def reads(self, id: str) -> bool:
        return any(i == id for i, _ in self.reading)

    async def quiet(self, id: str) -> bool:
        self.reading = [r for r in self.reading if r[0] != id]
        return True

    def submit(self, text: str, away=None) -> None:
        self.said.append(text)
        self.typed.append((text, away))

    def answer(self, yes: bool) -> bool:
        self.answers.append(yes)
        return True

    async def stop(self) -> None:
        self.stops += 1


def client(tmp_path):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p")
    loop = FakeLoop()
    return TestClient(build_app(hub, loop)), hub, loop


def test_the_page_and_the_state_are_served(tmp_path):
    c, hub, _ = client(tmp_path)
    hub.log("said", "Привет.")
    assert "Ватсон" in c.get("/").text
    assert c.get("/api/state").json()["entries"][0]["text"] == "Привет."


def test_typed_text_buttons_and_stop_reach_the_loop(tmp_path):
    c, _, loop = client(tmp_path)
    assert c.post("/api/say", json={"text": " что с сессиями "}).json() == {"ok": True}
    assert c.post("/api/answer", json={"yes": False}).json() == {"ok": True}
    assert c.post("/api/stop", json={}).json() == {"ok": True}
    assert (loop.said, loop.answers, loop.stops) == (["что с сессиями"], [False], 1)


def test_a_foreign_site_cannot_command_the_assistant(tmp_path):
    c, _, loop = client(tmp_path)
    # what a form or a no-preflight fetch from another site can send
    assert c.post("/api/say", content='{"text": "удали всё"}', headers={"content-type": "text/plain"}).status_code == 400
    assert c.post("/api/say", json={"text": "удали всё"}, headers={"origin": "https://evil.example"}).status_code == 400
    assert c.post("/api/answer", json={"yes": True}, headers={"origin": "https://evil.example"}).status_code == 400
    assert c.post("/api/stop", content="{}", headers={"content-type": "text/plain"}).status_code == 400
    assert (loop.said, loop.answers, loop.stops) == ([], [], 0)


def test_empty_and_malformed_requests_are_refused(tmp_path):
    c, _, loop = client(tmp_path)
    assert c.post("/api/say", json={"text": "   "}).status_code == 400
    assert c.post("/api/say", json=["x"]).status_code == 400
    assert c.post("/api/answer", json={"yes": "да"}).status_code == 400
    assert loop.said == [] and loop.answers == []


async def test_busy_port_does_not_kill_the_assistant():
    import socket

    from watson.web import serve

    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    said = []
    try:
        await serve(UiHub("/nonexistent", "/nonexistent"), object(), "127.0.0.1", busy.getsockname()[1], on_error=said.append)
    finally:
        busy.close()
    assert len(said) == 1 and "занят" in said[0]


def board_client(tmp_path):
    from watson.board import Board

    board = Board(tmp_path / "board.json")
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p", board=board)
    loop = FakeLoop()
    c = TestClient(build_app(hub, loop))
    c.app_loop = loop
    return c, hub, board


def test_what_the_assistant_shows_reaches_the_page(tmp_path):
    c, hub, board = board_client(tmp_path)
    queue = hub.subscribe()
    board.show("plan", "План", "text", "# Утро")
    listed = queue.get_nowait()["board"]
    assert listed[0].pop("at") > 0
    assert listed == [{"id": "plan", "title": "План", "kind": "text", "span": 6, "height": 0, "version": 1, "pinned": False}]
    assert c.get("/api/state").json()["board"][0]["id"] == "plan"
    assert c.get("/api/board/plan").json()["content"] == "# Утро"
    assert c.get("/api/board/nope").status_code == 404


def test_a_shown_picture_is_served_and_nothing_else_is(tmp_path):
    c, hub, board = board_client(tmp_path)
    (tmp_path / "shot.png").write_bytes(b"\x89PNG123")
    board.show("shot", "Снимок", "image", path=str(tmp_path / "shot.png"))
    board.show("plan", "План", "text", "x")
    assert c.get("/api/board/shot/file").content == b"\x89PNG123"
    assert c.get("/api/board/plan/file").status_code == 404


def test_the_user_can_close_a_shown_tile_from_the_page(tmp_path):
    c, hub, board = board_client(tmp_path)
    board.show("plan", "План", "text", "x")
    assert c.post("/api/board/close", json={"id": "plan"}, headers={"Origin": "https://evil.example"}).status_code == 400
    assert c.post("/api/board/close", json={"id": "plan"}).json() == {"ok": True}
    assert board.listing() == []


class FakeDesk:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str]] = []

    def find(self, query: str) -> list[dict]:
        return [{"path": "/work/crm", "name": "crm"}] if "cr" in query else []

    def open(self, cwd: str, text: str) -> bool:
        self.opened.append((cwd, text))
        return cwd == "/work/crm"


def test_a_session_feed_projects_and_a_new_session(tmp_path):
    from tests.test_sessions import registry, transcript

    registry(tmp_path, crm=("idle", None, 1))
    transcript(tmp_path, "crm", "Готово.")
    hub = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True)
    desk = FakeDesk()
    c = TestClient(build_app(hub, FakeLoop(), desk))
    assert c.get("/api/session/crm/feed").json()["items"][-1]["text"] == "Готово."
    assert c.get("/api/session/nope/feed").status_code == 404
    assert c.get("/api/projects", params={"q": "cr"}).json() == [{"path": "/work/crm", "name": "crm"}]
    assert c.post("/api/session/new", json={"cwd": "/work/crm", "text": "привет"}).json() == {"ok": True}
    assert c.post("/api/session/new", json={"cwd": "/etc"}).json() == {"ok": False}
    assert c.post("/api/session/new", json={"cwd": "/work/crm"}, headers={"Origin": "https://evil.example"}).status_code == 400
    assert desk.opened == [("/work/crm", "привет"), ("/etc", "")]


def test_the_page_arranges_the_desk_through_the_server(tmp_path):
    from watson.desks import panels

    c, hub, board = board_client(tmp_path)
    board.show("plan", "План", "text", "x")
    stage = lambda: c.get("/api/state").json()["desk"]["stage"]  # noqa: E731
    assert c.post("/api/desk/open", json={"panel": "log", "near": "home", "side": "below"}).json() == {"ok": True}
    assert stage()["split"] == "row" and stage()["children"][0]["split"] == "col"
    assert c.post("/api/desk/close", json={"panel": "talk"}).json() == {"ok": True} and "talk" not in panels(stage())
    assert c.post("/api/desk/close", json={"panel": "shown:plan"}).json() == {"ok": True} and board.listing() == []
    assert c.post("/api/desk/stage", json={"stage": {"tabs": ["log", "home", "выдумка"], "active": "home"}}).json() == {"ok": True}
    assert stage() == {"tabs": ["log", "home"], "active": "home"}
    hub.refresh_sessions()
    assert c.post("/api/desk/open", json={"panel": "session:нет"}).json() == {"ok": False}
    assert c.post("/api/desk/open", json={"panel": "log"}, headers={"Origin": "https://evil.example"}).status_code == 400


def test_desks_are_made_switched_and_removed_from_the_page(tmp_path):
    c, hub, board = board_client(tmp_path)
    made = c.post("/api/desk/new", json={"title": "CRM"}).json()
    assert made["ok"] is True and c.get("/api/state").json()["desk"]["active"] == made["name"]
    assert c.post("/api/desk/switch", json={"name": "main"}).json() == {"ok": True}
    assert c.post("/api/desk/rename", json={"name": made["name"], "title": "Каталог"}).json() == {"ok": True}
    assert c.get("/api/state").json()["desk"]["list"][1]["title"] == "Каталог"
    assert c.post("/api/desk/remove", json={"name": made["name"]}).json() == {"ok": True}
    assert c.post("/api/desk/remove", json={"name": "main"}).json() == {"ok": False}


def test_requests_for_another_host_name_are_refused(tmp_path):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p")
    c = TestClient(build_app(hub, FakeLoop(), hosts={"127.0.0.1:8765", "localhost:8765"}), base_url="http://127.0.0.1:8765")
    assert c.get("/api/state").status_code == 200
    assert c.get("/api/state", headers={"Host": "evil.example:8765"}).status_code == 403  # DNS rebinding
    assert c.get("/", headers={"Host": "evil.example"}).status_code == 403


def test_vendored_files_are_served_and_nothing_outside_them(tmp_path):
    c, hub, board = board_client(tmp_path)
    assert c.get("/static/vendor/dockview.min.js").status_code == 200
    assert c.get("/static/vendor/../__init__.py").status_code == 404
    assert c.get("/static/nope.js").status_code == 404


# ---- terminals -------------------------------------------------------------------------------------------

import json as _json
import os as _os
import re as _re
import time as _time

import pytest as _pytest
from starlette.websockets import WebSocketDisconnect

from watson.desks import panels as _panels
from watson.terminals import Terminals


@_pytest.fixture
def term_client(tmp_path):
    terms = Terminals(tmp_path / "t.json", socket=f"watson-web-{_os.getpid()}", home=tmp_path, ssh_config=tmp_path / "none")
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p", terminals=terms)
    yield TestClient(build_app(hub, FakeLoop()), base_url="http://127.0.0.1:8765"), hub, terms
    terms.shutdown()


OWN = {"origin": "http://testserver"}  # the test client names its host so on WebSockets


def test_a_new_terminal_gets_a_window_and_a_killed_one_loses_it(term_client, tmp_path):
    c, hub, terms = term_client
    made = c.post("/api/term/new", json={"cwd": str(tmp_path)}).json()
    assert made["ok"] is True and terms.exists(made["id"])
    snap = hub.snapshot()
    assert snap["terminals"][0]["id"] == made["id"] and f"term:{made['id']}" in _panels(snap["desk"]["stage"])
    assert c.post("/api/term/kill", json={"id": made["id"]}).json() == {"ok": True}
    snap = hub.snapshot()
    assert snap["terminals"] == [] and f"term:{made['id']}" not in _panels(snap["desk"]["stage"])
    assert c.post("/api/term/kill", json={"id": made["id"]}).json() == {"ok": False}


def test_a_refused_terminal_says_why(term_client):
    c, hub, _ = term_client
    got = c.post("/api/term/new", json={"host": "-oProxyCommand=x"})
    assert got.status_code == 400 and got.json()["ok"] is False and "ssh" in got.json()["error"]
    assert c.post("/api/term/new", content="{}", headers={"content-type": "text/plain"}).status_code == 400
    assert c.get("/api/term/hosts").json() == []


def _shown(ws):
    """Wait until the terminal is drawn: what is typed before that is thrown away by tmux as it attaches."""
    ws.receive_bytes()
    _time.sleep(0.4)


def test_the_page_types_into_the_terminal_and_reads_it_back(term_client):
    c, hub, terms = term_client
    id = terms.create()
    with c.websocket_connect(f"/api/term/{id}/ws", headers=OWN) as ws:
        _shown(ws)
        ws.send_text(_json.dumps({"resize": [100, 30]}))
        for attempt in range(8):  # the new width reaches the shell a moment after it is asked for
            ws.send_bytes(b"echo got-$((40+2))-`tput cols`\n")
            seen = b""
            while not (width := _re.search(rb"got-42-(\d+)\r", seen)):  # the answer, not the echo of what was typed
                seen += ws.receive_bytes()
            if width.group(1) == b"100":
                break
            _time.sleep(0.25)
        assert width.group(1) == b"100"
    assert terms.exists(id)  # leaving the page does not end the terminal


@_pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}, {"origin": "http://testserver:9999"}])
def test_a_terminal_is_not_given_to_another_site(term_client, headers):
    c, hub, terms = term_client
    id = terms.create()
    with _pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(f"/api/term/{id}/ws", headers=headers) as ws:
            ws.receive_bytes()


def test_a_terminal_that_is_not_there_closes_the_connection_with_its_own_code(term_client):
    c, hub, terms = term_client
    with _pytest.raises(WebSocketDisconnect) as gone:
        with c.websocket_connect("/api/term/t99/ws", headers=OWN) as ws:
            ws.receive_bytes()
    assert gone.value.code == 4404


def test_when_the_shell_exits_the_page_is_told_the_terminal_ended(term_client):
    c, hub, terms = term_client
    id = terms.create()
    with _pytest.raises(WebSocketDisconnect) as gone:
        with c.websocket_connect(f"/api/term/{id}/ws", headers=OWN) as ws:
            _shown(ws)
            ws.send_bytes(b"exit\n")
            for _ in range(200):
                ws.receive_bytes()
    assert gone.value.code == 4404


# ---- sessions that live in the workstation's own terminals -------------------------------------------------

import subprocess as _subprocess
import sys as _sys


def _fake_claude(tmp_path):
    """Stands in for Claude Code: writes down how it was started and stays."""
    fake = tmp_path / "fakeclaude"
    fake.write_text(f"#!/bin/sh\nprintf '%s|' \"$@\" > {tmp_path}/started\nexec sleep 30\n")
    fake.chmod(0o755)
    return str(fake)


def _started(tmp_path):
    for _ in range(100):
        if (tmp_path / "started").exists():
            return (tmp_path / "started").read_text()
        _time.sleep(0.05)
    return None


def test_a_new_session_starts_in_a_terminal_of_the_workstation(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    (tmp_path / "crm").mkdir()
    assert c.post("/api/session/new", json={"cwd": str(tmp_path / "crm"), "text": "привет"}).json() == {"ok": True}
    made = terms.listing()[0]
    assert made["title"] == "crm" and made["runs"] == "claude" and made["cwd"] == str(tmp_path / "crm")
    assert f"term:{made['id']}" in _panels(hub.snapshot()["desk"]["stage"]) and _started(tmp_path) == "привет|"
    assert c.post("/api/session/new", json={"cwd": "/nonexistent"}).json()["ok"] is False


def test_a_session_row_names_its_terminal(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    id = hub.open_session(str(tmp_path))
    assert _started(tmp_path) is not None
    terms.refresh()
    pane = int(terms._tmux("list-panes", "-t", id, "-F", "#{pane_pid}").stdout)
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "1.json").write_text(_json.dumps({"pid": pane, "sessionId": "id-a", "cwd": str(tmp_path), "kind": "interactive", "name": "inside", "status": "idle", "statusUpdatedAt": 1}))
    (tmp_path / "s" / "2.json").write_text(_json.dumps({"pid": _os.getppid(), "sessionId": "id-b", "cwd": str(tmp_path), "kind": "interactive", "name": "outside", "status": "idle", "statusUpdatedAt": 1}))
    hub.refresh_sessions()
    assert {r["name"]: r["term"] for r in hub.snapshot()["sessions"]} == {"inside": id, "outside": ""}


def test_a_finished_session_is_moved_from_its_own_window_into_the_workstation(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    old = _subprocess.Popen([_sys.executable, "-c", "import time; time.sleep(60)"])
    (tmp_path / "s").mkdir()
    row = {"pid": old.pid, "sessionId": "3f2a9c1e-0000-4000-8000-123456789abc", "cwd": str(tmp_path), "kind": "interactive", "name": "crm-12", "status": "idle", "statusUpdatedAt": 1}
    (tmp_path / "s" / "1.json").write_text(_json.dumps(row))
    hub._mine = lambda pid: False  # here the "session" is a child of the test; a real one never is the assistant's
    hub._on_tty = lambda pid: True
    hub.refresh_sessions()
    try:
        assert c.post("/api/session/adopt", json={"name": "crm-12"}).json() == {"ok": True}
        assert old.wait(timeout=5) is not None  # its own window was closed first
        assert _started(tmp_path) == "--resume|3f2a9c1e-0000-4000-8000-123456789abc|"
        assert terms.listing()[0]["runs"] == "claude"
    finally:
        old.kill()


def test_a_session_that_is_working_or_waiting_is_not_moved(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    old = _subprocess.Popen([_sys.executable, "-c", "import time; time.sleep(60)"])
    (tmp_path / "s").mkdir()
    try:
        for status in ("busy", "waiting"):
            (tmp_path / "s" / "1.json").write_text(_json.dumps({"pid": old.pid, "sessionId": "3f2a9c1e-0000-4000-8000-123456789abc", "cwd": str(tmp_path), "kind": "interactive", "name": "crm-12", "status": status, "statusUpdatedAt": 1}))
            hub.refresh_sessions()
            got = c.post("/api/session/adopt", json={"name": "crm-12"})
            assert got.status_code == 400 and got.json()["ok"] is False and got.json()["error"]
        assert c.post("/api/session/adopt", json={"name": "нет такой"}).status_code == 400
        assert old.poll() is None and terms.listing() == []
    finally:
        old.kill()


def _own_window(tmp_path, hub, **row):
    """A "session" in a window of its own: a process of the test that stands in for it."""
    old = _subprocess.Popen([_sys.executable, "-c", "import time; time.sleep(60)"])
    (tmp_path / "s").mkdir(exist_ok=True)
    (tmp_path / "s" / "1.json").write_text(_json.dumps({"pid": old.pid, "sessionId": "3f2a9c1e-0000-4000-8000-123456789abc", "cwd": str(tmp_path),
                                                        "kind": "interactive", "name": "crm-12", "status": "idle", "statusUpdatedAt": 1, **row}))
    hub._mine = lambda pid: False
    hub._on_tty = lambda pid: not row.get("fed_by_a_program")
    hub.refresh_sessions()
    return old


def test_a_working_session_is_moved_only_when_the_user_insists_and_takes_the_place_of_its_window(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    old = _own_window(tmp_path, hub, status="busy")
    try:
        hub.desks.open("session:crm-12")
        assert c.post("/api/session/adopt", json={"name": "crm-12"}).status_code == 400 and old.poll() is None
        assert c.post("/api/session/adopt", json={"name": "crm-12", "force": True}).json() == {"ok": True}
        assert old.wait(timeout=5) is not None
        open_ = _panels(hub.snapshot()["desk"]["stage"])
        assert f"term:{terms.listing()[0]['id']}" in open_ and "session:crm-12" not in open_
    finally:
        old.kill()


def test_a_session_driven_by_a_program_is_never_moved(term_client, tmp_path):
    c, hub, terms = term_client
    hub.claude = _fake_claude(tmp_path)
    old = _own_window(tmp_path, hub, fed_by_a_program=True)
    try:
        got = c.post("/api/session/adopt", json={"name": "crm-12", "force": True})
        assert got.status_code == 400 and "программа" in got.json()["error"] and old.poll() is None
    finally:
        old.kill()


def test_the_page_reads_a_dossier_and_keeps_notes_in_it(term_client, tmp_path):
    c, hub, terms = term_client
    old = _own_window(tmp_path, hub, status="busy")
    try:
        assert c.get("/api/session/нет/dossier").status_code == 404
        assert c.post("/api/session/note", json={"name": "crm-12", "text": "Сначала бэкап."}).json() == {"ok": True}
        assert c.post("/api/session/note", json={"name": "crm-12", "text": "  "}).status_code == 400
        assert c.post("/api/session/note", content="name=crm-12&text=x", headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 400  # not the page itself
        got = c.get("/api/session/crm-12/dossier").json()
        assert got["status"] == "working" and [n["text"] for n in got["notes"]] == ["Сначала бэкап."]
        assert set(got["running"]) == {"ports", "containers", "lan", "tailscale"} and got["summary"]["state"] == "none"
        assert c.post("/api/session/note/delete", json={"id": got["notes"][0]["id"]}).json() == {"ok": True}
        assert c.get("/api/session/crm-12/dossier").json()["notes"] == []
        assert c.post("/api/session/summary", json={"name": "crm-12"}).json() == {"ok": False}  # nothing said yet
    finally:
        old.kill()


# ---- from outside the house: pairing a device, the phone's own channel ----------------------------------------
import numpy as _np

from watson.devices import Devices

AWAY = {"x-forwarded-for": "100.64.1.7", "host": "my-pc.example.ts.net"}  # how a request looks coming through the tunnel


def away_client(tmp_path, **kw):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p")
    loop, devices = FakeLoop(), Devices(tmp_path / "devices.json")
    app = build_app(hub, loop, hosts={"127.0.0.1:8765", "my-pc.example.ts.net"}, local_hosts={"127.0.0.1:8765"}, devices=devices, **kw)
    return TestClient(app, base_url="http://127.0.0.1:8765"), loop, devices, hub


def _paired(c, devices):
    got = c.post("/api/pair", json={"code": devices.new_code()}, headers={**AWAY, "origin": "https://my-pc.example.ts.net", "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Safari/604.1"})
    cookie = got.headers["set-cookie"]
    assert got.json() == {"ok": True} and "HttpOnly" in cookie and "Secure" in cookie and "samesite=lax" in cookie.lower()
    return {**AWAY, "cookie": cookie.split(";")[0], "origin": "https://my-pc.example.ts.net"}


def test_from_outside_nothing_is_given_until_the_device_is_paired(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    assert c.get("/api/state").status_code == 200  # at home, as before
    assert c.get("/api/state", headers=AWAY).status_code == 401
    assert c.get("/static/app/app.js", headers=AWAY).status_code == 401
    got = c.get("/", headers=AWAY, follow_redirects=False)
    assert got.status_code == 302 and got.headers["location"] == "/login"
    assert c.get("/login", headers=AWAY).status_code == 200
    assert c.post("/api/say", json={"text": "привет"}, headers={**AWAY, "origin": "https://my-pc.example.ts.net"}).status_code == 401 and loop.said == []
    assert c.post("/api/pair", json={"code": "000000"}, headers={**AWAY, "origin": "https://my-pc.example.ts.net"}).status_code == 400
    paired = _paired(c, devices)
    assert c.get("/api/state", headers=paired).status_code == 200
    assert devices.listing()[0]["label"] == "iPhone, Safari"
    assert c.post("/api/signout", json={}, headers=paired).json() == {"ok": True}
    assert c.get("/api/state", headers=paired).status_code == 401


def test_devices_are_paired_and_forgotten_only_from_home(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    paired = _paired(c, devices)
    assert c.post("/api/devices/code", json={}, headers=paired).status_code == 403  # a phone cannot let another one in
    assert c.get("/api/devices", headers=paired).status_code == 403
    code = c.post("/api/devices/code", json={}).json()
    assert len(code["code"]) == 6 and code["seconds"] == 300
    listed = c.get("/api/devices").json()
    assert [d["label"] for d in listed] == ["iPhone, Safari"]
    assert c.post("/api/devices/forget", json={"id": listed[0]["id"]}).json() == {"ok": True}
    assert c.get("/api/state", headers=paired).status_code == 401


def test_a_request_that_only_claims_to_be_local_is_not(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    assert c.get("/api/state", headers={"x-forwarded-for": "100.64.1.7"}).status_code == 401  # local Host, but it came through the tunnel
    with _pytest.raises(Exception):
        with c.websocket_connect("/api/phone/ws", headers={**AWAY, "origin": "https://my-pc.example.ts.net"}):
            pass


def test_the_phone_talks_and_types_over_its_own_channel_and_hears_the_answer_there(tmp_path):
    heard = []

    def hear(audio):
        heard.append(audio)
        return "что с сессиями"

    c, loop, devices, hub = away_client(tmp_path, hear=hear)
    paired = _paired(c, devices)
    with c.websocket_connect("/api/phone/ws", headers=paired) as ws:
        assert ws.receive_json() == {"state": "IDLE"}
        ws.send_text(_json.dumps({"say": "привет", "voice": False}))
        ws.send_bytes((_np.ones(1600, dtype=_np.float32) * 0.5 * 32767).astype(_np.int16).tobytes())
        assert ws.receive_json() == {"heard": "что с сессиями"}
        assert [text for text, away in loop.typed] == ["привет", "что с сессиями"]
        typed, spoken = loop.typed[0][1], loop.typed[1][1]
        assert typed.voice is False and spoken.voice is True
        assert heard[0].dtype == _np.float32 and len(heard[0]) == 1600 and abs(float(heard[0][0]) - 0.5) < 0.01
        spoken.play(_np.full(4800, 0.25, dtype=_np.float32), 48_000)
        told = ws.receive_json()
        sound = _np.frombuffer(ws.receive_bytes(), dtype=_np.int16)
        assert told == {"audio": 24000} and len(sound) == 2400 and abs(int(sound[0]) - 8191) <= 2
        ws.send_bytes(b"")  # a tap without a word
        assert ws.receive_json() == {"heard": ""}
        assert len(loop.typed) == 2


def test_the_phone_channel_carries_the_state_and_the_stop(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    paired = _paired(c, devices)
    with c.websocket_connect("/api/phone/ws", headers=paired) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # at once: a phone that just came back sees the truth
        hub.log("state", "THINKING")
        assert ws.receive_json() == {"state": "THINKING"}
        hub.log("heard", "что-то")  # other changes do not repeat the state
        hub.log("state", "SPEAKING")
        assert ws.receive_json() == {"state": "SPEAKING"}
        ws.send_text(_json.dumps({"stop": True}))
        hub.log("state", "IDLE")
        assert ws.receive_json() == {"state": "IDLE"}
    assert loop.stops == 1
def test_a_phrase_overheard_hands_free_becomes_a_request_only_when_it_calls_the_assistant(tmp_path):
    said = iter(["Ватсон, что с сессиями", "по телевизору новости", "Батсон.", "я сказал Ватсону"])
    c, loop, devices, hub = away_client(tmp_path, hear=lambda audio: next(said))
    phrase = (_np.ones(8000, dtype=_np.float32) * 0.1 * 32767).astype(_np.int16).tobytes()
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"wake": 1}))
        ws.send_bytes(phrase)
        assert ws.receive_json() == {"heard": "что с сессиями"}  # the page shows it as if the button had been pressed
        assert ws.receive_json() == {"wake": 1, "rest": "что с сессиями"}
        assert [text for text, away in loop.typed] == ["что с сессиями"] and loop.typed[0][1].voice is True
        for mark in (2, 3, 4):
            ws.send_text(_json.dumps({"wake": mark}))
            ws.send_bytes(phrase)
        assert ws.receive_json() == {"wake": 2, "rest": None}  # not called: nothing is done
        assert ws.receive_json() == {"wake": 3, "rest": ""}  # the name alone: the phone records the request next
        assert ws.receive_json() == {"wake": 4, "rest": None}
        ws.send_text(_json.dumps({"wake": 5}))
        ws.send_bytes(b"\0\0" * 100)  # too short to be a word: not even heard
        assert ws.receive_json() == {"wake": 5, "rest": None}
        assert len(loop.typed) == 1


def test_after_an_overheard_phrase_the_button_works_as_before(tmp_path):
    c, loop, devices, hub = away_client(tmp_path, hear=lambda audio: "открой почту")
    phrase = (_np.ones(8000, dtype=_np.float32) * 0.1 * 32767).astype(_np.int16).tobytes()
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"wake": 1}))
        ws.send_bytes(phrase)
        assert ws.receive_json() == {"wake": 1, "rest": None}
        ws.send_bytes(phrase)  # the request after the name alone, or a press of the button: a turn as always
        assert ws.receive_json() == {"heard": "открой почту"}
        assert [text for text, away in loop.typed] == ["открой почту"]


def test_a_phone_without_ears_at_home_is_never_called(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"wake": 1}))
        ws.send_bytes((_np.ones(8000) * 3000).astype(_np.int16).tobytes())
        assert ws.receive_json() == {"wake": 1, "rest": None} and loop.typed == []


# ---- notifications on the phone -----------------------------------------------------------------------------------
import asyncio as _asyncio

from watson.push import Notifier, Push
from tests.test_push import ENDPOINT, Later, Phone, Service


def push_client(tmp_path):
    service, later = Service(), Later()
    notifier = Notifier(Push(tmp_path / "push.json", post=service), spawn=later)
    c, loop, devices, hub = away_client(tmp_path, notifier=notifier)
    return c, loop, devices, notifier, service, later


def _subscribed(c, headers, name, **more):
    """Subscribe whoever sends these headers -> the address, the answer."""
    key, auth = Phone().keys()
    endpoint = f"{ENDPOINT}-{name}"
    got = c.post("/api/push/subscribe", json={"endpoint": endpoint, "expirationTime": None, "keys": {"p256dh": key, "auth": auth}, **more}, headers=headers)
    return endpoint, got


def _answered(notifier, service, later, text="Готово."):
    """The assistant answers a request -> the addresses a notification went to."""
    service.posted.clear()
    notifier.on_log("said", text)
    notifier.on_log("state", "IDLE")
    later.run()
    return sorted(url for url, _, _ in service.posted)


def test_the_service_worker_and_the_key_are_given_to_a_paired_device_and_not_to_a_stranger(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    stranger = {**AWAY, "origin": "https://my-pc.example.ts.net"}
    assert c.get("/sw.js", headers=AWAY).status_code == 401 and c.get("/api/push/key", headers=AWAY).status_code == 401
    assert _subscribed(c, stranger, "stranger")[1].status_code == 401
    assert c.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT}, headers=stranger).status_code == 401
    paired = _paired(c, devices)
    worker = c.get("/sw.js", headers=paired)
    assert worker.status_code == 200 and "javascript" in worker.headers["content-type"] and "showNotification" in worker.text
    assert worker.headers["cache-control"] == "no-store"  # a new one is picked up at once
    assert c.get("/api/push/key", headers=paired).json() == {"ok": True, "key": notifier.push.public_key}
    assert c.get("/sw.js").status_code == 200 and c.get("/api/push/key").json()["key"] == notifier.push.public_key  # at home
    assert notifier.push.devices() == set()


def test_without_notifications_the_page_is_told_there_are_none(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    paired = _paired(c, devices)
    assert c.get("/api/push/key", headers=paired).status_code == 404
    assert _subscribed(c, paired, "phone")[1].status_code == 400
    assert c.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT}, headers=paired).status_code == 400
    assert c.post("/api/signout", json={}, headers=paired).json() == {"ok": True}


def test_a_subscription_belongs_to_the_device_that_made_it_and_goes_when_the_device_unpairs(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    paired = _paired(c, devices)
    id = devices.listing()[0]["id"]
    endpoint, got = _subscribed(c, paired, "phone")
    assert got.json() == {"ok": True} and service.posted == []  # no first notification unless asked for
    assert notifier.push.devices() == {id} and notifier.push.subscribed(id, endpoint)
    assert Push(tmp_path / "push.json").devices() == {id}
    assert c.post("/api/signout", json={}, headers=paired).json() == {"ok": True}
    assert notifier.push.devices() == set() and Push(tmp_path / "push.json").devices() == set()


def test_a_device_forgotten_from_home_gets_no_more_notifications(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    first, second = _paired(c, devices), _paired(c, devices)
    ids = [d["id"] for d in devices.listing()]
    _subscribed(c, first, "first"), _subscribed(c, second, "second")
    assert notifier.push.devices() == set(ids)
    assert c.post("/api/devices/forget", json={"id": ids[0]}, headers=second).status_code == 403  # not from a phone
    assert notifier.push.devices() == set(ids)
    assert c.post("/api/devices/forget", json={"id": ids[0]}).json() == {"ok": True}
    assert notifier.push.devices() == {ids[1]}


def test_a_browser_at_home_may_subscribe_too(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    endpoint, got = _subscribed(c, {}, "desk")
    assert got.json() == {"ok": True} and notifier.push.devices() == {"home"}
    assert c.post("/api/push/unsubscribe", json={"endpoint": endpoint}).json() == {"ok": True} and notifier.push.devices() == set()


def test_a_subscription_is_taken_only_from_the_page_itself_and_only_a_real_one(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    paired = _paired(c, devices)
    key, auth = Phone().keys()
    good = {"endpoint": ENDPOINT, "keys": {"p256dh": key, "auth": auth}}
    assert c.post("/api/push/subscribe", json=good, headers={**paired, "origin": "https://evil.example"}).status_code == 400
    assert c.post("/api/push/subscribe", content=_json.dumps(good), headers={**paired, "content-type": "text/plain"}).status_code == 400
    for bad in ({"endpoint": ENDPOINT}, {"endpoint": ENDPOINT, "keys": "x"}, {"keys": {"p256dh": key, "auth": auth}},
                {"endpoint": "https://evil.example/push", "keys": {"p256dh": key, "auth": auth}},
                {"endpoint": "http://127.0.0.1:8765/api/say", "keys": {"p256dh": key, "auth": auth}},
                {"endpoint": ENDPOINT, "keys": {"p256dh": key, "auth": None}}, {"endpoint": ENDPOINT, "keys": {"p256dh": 5, "auth": auth}}):
        got = c.post("/api/push/subscribe", json={**bad, "hello": True}, headers=paired)
        assert got.status_code == 400 and got.json()["ok"] is False, bad
    assert "адрес" in c.post("/api/push/subscribe", json={**good, "endpoint": "https://evil.example/push"}, headers=paired).json()["error"]
    assert notifier.push.devices() == set() and service.posted == []
    assert c.post("/api/push/unsubscribe", json={"endpoint": 5}, headers=paired).status_code == 400


def test_switching_notifications_on_sends_a_first_one_to_that_device_only(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    first, second = _paired(c, devices), _paired(c, devices)
    one, _ = _subscribed(c, first, "first")
    two, got = _subscribed(c, second, "second", hello=True)
    assert got.json() == {"ok": True}
    assert [url for url, _, _ in service.posted] == [two]  # and although nobody is away
    assert notifier.push.away is False


def test_a_first_notification_that_did_not_go_is_told_in_words_and_the_subscription_stays(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    paired = _paired(c, devices)
    id = devices.listing()[0]["id"]
    service.status = {f"{ENDPOINT}-phone": 0}
    endpoint, got = _subscribed(c, paired, "phone", hello=True)
    assert got.status_code == 200 and got.json()["ok"] is False and "нет связи" in got.json()["error"]
    assert notifier.push.subscribed(id, endpoint)
    service.status = {endpoint: 403}
    got = _subscribed(c, paired, "phone", hello=True)[1].json()
    assert got["ok"] is False and "403" in got["error"] and notifier.push.subscribed(id, endpoint)
    service.status = {endpoint: 410}  # the browser has dropped it already: nothing to keep
    assert _subscribed(c, paired, "phone", hello=True)[1].json()["ok"] is False and notifier.push.devices() == set()


def test_a_device_cannot_take_off_another_devices_subscription(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    first, second = _paired(c, devices), _paired(c, devices)
    ids = [d["id"] for d in devices.listing()]
    one, _ = _subscribed(c, first, "first")
    two, _ = _subscribed(c, second, "second")
    assert c.post("/api/push/unsubscribe", json={"endpoint": one}, headers=second).json() == {"ok": False}
    assert c.post("/api/push/unsubscribe", json={"endpoint": one}).json() == {"ok": False}  # nor the browser at home
    assert notifier.push.devices() == set(ids)
    assert c.post("/api/push/unsubscribe", json={"endpoint": two}, headers=second).json() == {"ok": True}
    assert c.post("/api/push/unsubscribe", json={"endpoint": two}, headers=second).json() == {"ok": False}
    assert notifier.push.devices() == {ids[0]}


def test_a_request_over_the_phones_channel_means_the_user_is_away(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    paired = _paired(c, devices)
    endpoint, _ = _subscribed(c, paired, "phone")
    assert c.post("/api/say", json={"text": "из дома"}).json() == {"ok": True}
    notifier.on_log("heard", "из дома")
    assert notifier.push.away is False and _answered(notifier, service, later) == []
    with c.websocket_connect("/api/phone/ws", headers=paired) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"say": "что с сессиями", "voice": False}))
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}  # by now the request before it has been taken
    assert [text for text, away in loop.typed] == ["из дома", "что с сессиями"]
    notifier.on_log("heard", "что с сессиями")  # the loop takes it up
    assert notifier.push.away is True
    assert _answered(notifier, service, later) == [endpoint]


def test_a_phone_that_has_the_app_on_its_screen_is_not_notified_until_it_leaves_or_its_channel_closes(tmp_path):
    c, loop, devices, notifier, service, later = push_client(tmp_path)
    first, second = _paired(c, devices), _paired(c, devices)
    one, _ = _subscribed(c, first, "first")
    two, _ = _subscribed(c, second, "second")
    notifier.phone_asked("привет")
    notifier.on_log("heard", "привет")

    def told(ws, frame):
        ws.send_text(_json.dumps(frame))
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}  # frames are taken in order: the one before has been

    with c.websocket_connect("/api/phone/ws", headers=first) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        assert _answered(notifier, service, later) == [one, two]  # a channel alone says nothing of the screen
        told(ws, {"visible": True})
        assert _answered(notifier, service, later) == [two]
        assert loop.typed == []  # and it is not a request
        told(ws, {"visible": False})
        assert _answered(notifier, service, later) == [one, two]
        told(ws, {"visible": "да"})
        assert _answered(notifier, service, later) == [one, two]
        told(ws, {"visible": True})
        assert _answered(notifier, service, later) == [two]
    for _ in range(100):  # the channel is gone, and with it the knowledge that the app is on the screen
        if not notifier._looking:
            break
        _time.sleep(0.02)
    assert _answered(notifier, service, later) == [one, two]


# ---- saying an answer again ---------------------------------------------------------------------------------------
import threading as _threading


class _Voice:
    """text -> a tenth of a second of sound; remembers what it was asked to say."""

    def __init__(self, hold: str = "") -> None:
        self.said: list[str] = []
        self.hold, self.go = hold, _threading.Event()  # hold: the sentence that is not made until go is set

    def __call__(self, sentence: str):
        self.said.append(sentence)
        if sentence == self.hold:
            self.go.wait(5)
        return _np.full(4800, 0.25, dtype=_np.float32), 48_000


class _Asked:
    """A notifier that only counts what it was told."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def phone_asked(self, text: str) -> None:
        self.asked.append(text)

    def presence(self, connection: int, device: str, visible: bool) -> None:
        pass


def _sentence(ws) -> int:
    assert ws.receive_json() == {"audio": 24000}
    return len(_np.frombuffer(ws.receive_bytes(), dtype=_np.int16))


def test_an_answer_is_said_again_into_the_phone_that_asked_sentence_by_sentence_and_that_is_not_a_new_turn(tmp_path):
    voice, notifier = _Voice(), _Asked()
    c, loop, devices, hub = away_client(tmp_path, speak=voice, notifier=notifier)
    paired = _paired(c, devices)
    hub.log("heard", "что с каталогом")
    hub.log("said", "Каталог собран.")
    before = hub.snapshot()
    with c.websocket_connect("/api/phone/ws", headers=paired) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"speak": " Каталог собран. Тесты зелёные. ", "id": 7}))
        assert [_sentence(ws), _sentence(ws)] == [2400, 2400]
        assert ws.receive_json() == {"spoken": 7}
    assert voice.said == ["Каталог собран.", "Тесты зелёные."]
    assert (loop.typed, loop.repeated, notifier.asked) == ([], [], [])
    after = hub.snapshot()
    assert (after["entries"], after["state"]) == (before["entries"], before["state"])


def test_an_empty_or_endless_text_is_not_said_again(tmp_path):
    voice = _Voice()
    c, loop, devices, hub = away_client(tmp_path, speak=voice)
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        for text in ("   ", "я" * 4001, None):
            ws.send_text(_json.dumps({"speak": text}))
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}  # frames are taken in order: nothing came for the three before
    assert voice.said == [] and loop.typed == []


def test_a_house_that_cannot_speak_says_so_instead_of_keeping_silent(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"speak": "Каталог собран.", "id": 1}))
        assert ws.receive_json() == {"error": "Озвучка сейчас недоступна."}
    assert loop.typed == []


def test_asking_for_another_answer_drops_what_is_left_unsaid_of_the_one_before(tmp_path):
    voice = _Voice(hold="Первое.")
    c, loop, devices, hub = away_client(tmp_path, speak=voice)
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"speak": "Первое. Второе.", "id": 1}))
        for _ in range(250):
            if voice.said:
                break
            _time.sleep(0.02)
        ws.send_text(_json.dumps({"speak": "Третье.", "id": 2}))
        assert _sentence(ws) == 2400 and ws.receive_json() == {"spoken": 2}
        voice.go.set()  # the first sentence is made at last: nobody wants it or what follows it any more
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}
    assert voice.said == ["Первое.", "Третье."]


def test_an_empty_text_only_hushes_what_is_being_said_again(tmp_path):
    voice = _Voice(hold="Первое.")
    c, loop, devices, hub = away_client(tmp_path, speak=voice)
    with c.websocket_connect("/api/phone/ws", headers=_paired(c, devices)) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"speak": "Первое. Второе.", "id": 1}))
        for _ in range(250):
            if voice.said:
                break
            _time.sleep(0.02)
        ws.send_text(_json.dumps({"speak": ""}))
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}  # the hush has been taken
        voice.go.set()
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}  # and no sound came in between
    assert voice.said == ["Первое."]


def test_the_button_on_the_home_screen_has_the_answer_said_again_at_home(tmp_path):
    c, hub, loop = client(tmp_path)
    assert c.post("/api/speak", json={"text": " Каталог собран. "}).json() == {"ok": True}
    assert loop.repeated == ["Каталог собран."]
    assert c.post("/api/speak", json={"text": "  "}).status_code == 400
    assert c.post("/api/speak", json={"text": "я" * 4001}).status_code == 400
    assert c.post("/api/speak", json={"text": "скажи"}, headers={"origin": "https://evil.example"}).status_code == 400
    assert c.post("/api/speak", content='{"text": "скажи"}', headers={"content-type": "text/plain"}).status_code == 400
    assert loop.repeated == ["Каталог собран."] and loop.said == [] and hub.snapshot()["entries"] == []


def test_a_paired_device_with_the_whole_screen_open_never_makes_the_house_say_it_again(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)  # it says it again itself, over the phone's channel
    stranger = {**AWAY, "origin": "https://my-pc.example.ts.net"}
    assert c.post("/api/speak", json={"text": "Каталог собран."}, headers=stranger).status_code == 401
    assert c.post("/api/speak", json={"text": "Каталог собран."}, headers=_paired(c, devices)).status_code == 403
    assert loop.repeated == []


# ---- files: from the phone and back ---------------------------------------------------------------------------------
from watson.uploads import Uploads as _Uploads

_UP = {"x-watson-upload": "1", "content-type": "application/octet-stream"}


def test_a_paired_phone_attaches_a_file_and_the_request_names_it(tmp_path):
    c, loop, devices, hub = away_client(tmp_path, uploads=_Uploads(tmp_path / "uploads"))
    assert c.post("/api/phone/upload?name=shot.png", content=b"\x89PNG", headers={**AWAY, **_UP}).status_code == 401  # not paired
    paired = _paired(c, devices)
    got = c.post("/api/phone/upload?name=../shot.png", content=b"\x89PNG", headers={**paired, **_UP}).json()
    assert got["ok"] is True and got["name"] == "shot.png" and got["image"] is True
    assert c.get(got["url"], headers=paired).content == b"\x89PNG"
    assert c.get(got["url"], headers=AWAY).status_code == 401
    assert c.get("/api/uploads/..%2F..%2Fdevices.json/x", headers=paired).status_code == 404
    with c.websocket_connect("/api/phone/ws", headers=paired) as ws:
        assert ws.receive_json() == {"state": "IDLE"}  # the state comes first on this channel
        ws.send_text(_json.dumps({"say": "что на скрине?", "files": [got["path"], str(tmp_path / "devices.json"), "/etc/passwd"]}))
        ws.send_text(_json.dumps({"say": "", "files": [got["path"]]}))  # only a file: still a request
        ws.send_text(_json.dumps({"say": "", "files": []}))  # nothing at all: not
        ws.send_text(_json.dumps({"files": [got["path"]]}))  # a spoken request with a file: the sound comes next
        ws.send_bytes(b"")
        assert ws.receive_json() == {"heard": ""}
    assert [t for t, _ in loop.typed] == [f"что на скрине?\n📎 {got['path']}", f"📎 {got['path']}", f"📎 {got['path']}"]


def test_an_upload_must_come_from_the_page_and_fit(tmp_path):
    c, loop, devices, hub = away_client(tmp_path, uploads=_Uploads(tmp_path / "uploads", max_bytes=100))
    paired = _paired(c, devices)
    assert c.post("/api/phone/upload?name=a.txt", content=b"x", headers={**paired, "content-type": "text/plain"}).status_code == 400
    assert c.post("/api/phone/upload?name=a.txt", content=b"x", headers={**paired, **_UP, "origin": "https://evil.example"}).status_code == 400
    big = c.post("/api/phone/upload?name=a.bin", content=b"x" * 101, headers={**paired, **_UP})
    assert big.status_code == 413 and "МБ" in big.json()["error"]
    assert not any((tmp_path / "uploads").rglob("*.bin"))


def test_a_file_the_assistant_sends_is_a_tile_to_open_or_save(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    report = tmp_path / "отчёт.csv"
    report.write_text("a;b\n1;2\n")
    hub.board.show("report", "Отчёт", "file", path=str(report))
    tile = c.get("/api/board/report").json()
    assert tile["kind"] == "file" and tile["name"] == "отчёт.csv" and tile["size"] == 8 and "path" not in tile
    shown = [e for e in hub.snapshot()["entries"] if e["kind"] == "shown"]
    assert shown[-1]["tile"] == "report" and shown[-1]["text"] == "Показал: Отчёт"  # the phone puts it into the conversation
    got = c.get("/api/board/report/file?download=1")
    assert got.content == report.read_bytes() and got.headers["content-disposition"].startswith("attachment")
    assert got.headers["content-security-policy"] == "sandbox"
    assert c.get("/api/board/report/file").headers["content-disposition"].startswith("inline")


def test_a_notification_carries_a_badge_android_can_draw_in_its_status_bar(tmp_path):
    """Android draws the badge by its alpha alone: a picture with no transparency comes out as a white square."""
    import io
    import re

    from PIL import Image

    c, loop, devices, hub = away_client(tmp_path)
    worker = c.get("/sw.js", headers=_paired(c, devices)).text
    url = re.search(r"badge: '(/icon-96\.png[^']*)'", worker).group(1)  # versioned: a phone keeps a picture for a day
    got = c.get(url, headers=AWAY)  # the phone's notification system may fetch it without the cookie
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    badge = Image.open(io.BytesIO(got.content)).convert("RGBA")
    pixels = list(badge.get_flattened_data())
    shape = [p for p in pixels if p[3] > 0]
    assert badge.size == (96, 96)
    assert pixels[0][3] == 0 and pixels[-1][3] == 0  # the ground is transparent
    assert 0.3 < len(shape) / len(pixels) < 0.7  # a figure, not a square
    assert all(p[:3] == (255, 255, 255) for p in shape if p[3] == 255)  # and white
    middle = [badge.getpixel((x, 48))[3] for x in range(24, 72)]
    assert min(middle) == 0 and max(middle) == 255  # with the letter cut out of the disc, not a plain dot
    for path in ("/icon-192.png?v=2", "/icon-512.png?v=2", "/icon-180.png?v=2"):  # the app icon, the same mark
        assert c.get(path, headers=AWAY).status_code == 200


def test_the_button_on_a_tile_reads_its_speech_and_a_second_press_stops_it(tmp_path):
    c, hub, board = board_client(tmp_path)
    board.show("sales", "Продажи", "table", '{"columns": ["месяц", "шт"], "rows": [["май", 340]]}',
               speech="В мае продали  триста сорок штук.\nЭто на двенадцать процентов больше апреля.")
    assert c.get("/api/board/sales").json()["speech"] == "В мае продали триста сорок штук. Это на двенадцать процентов больше апреля."
    fake = c.app_loop
    assert c.post("/api/board/sales/speak", json={}).json() == {"ok": True, "reading": True}
    assert fake.reading == [("sales", "В мае продали триста сорок штук. Это на двенадцать процентов больше апреля.")]
    assert c.post("/api/board/sales/speak", json={}).json() == {"ok": True, "reading": False}
    assert fake.reading == []


def test_a_tile_without_speech_has_nothing_to_read_and_strangers_cannot_press(tmp_path):
    c, hub, board = board_client(tmp_path)
    board.show("plan", "План", "text", "# Утро\n- кофе")
    board.show("sales", "Продажи", "text", "x", speech="Всё хорошо.")
    assert "speech" not in c.get("/api/board/plan").json()
    assert c.post("/api/board/plan/speak", json={}).status_code == 404
    assert c.post("/api/board/nope/speak", json={}).status_code == 404
    assert c.post("/api/board/sales/speak", json={}, headers={"origin": "https://evil.example"}).status_code == 400
    assert c.app_loop.reading == []


def test_a_button_answers_only_the_question_it_was_shown_for(tmp_path):
    c, hub, loop = client(tmp_path)
    hub.questions({"id": 7, "text": "Удалить build?", "strict": True, "remote": True, "until": None}, [],
                  [{"id": 6, "text": "Запушить?", "strict": True, "remote": True, "until": None, "how": "timeout"}])
    assert c.post("/api/answer", json={"yes": True, "id": 6}).json() == {"ok": False, "gone": True, "how": "timeout"}
    assert c.post("/api/answer", json={"yes": True, "id": 5}).json() == {"ok": False, "gone": True, "how": None}
    assert loop.answers == []  # an old notification's button never answers the question asked after it
    assert c.post("/api/answer", json={"yes": True, "id": 7}).json() == {"ok": True}
    assert loop.answers == [True]
    snap = c.get("/api/state").json()
    assert snap["question"]["id"] == 7 and snap["queue"] == [] and snap["asked"][0]["how"] == "timeout"


def test_the_full_screen_opened_from_outside_knows_it_and_never_speaks_at_home(tmp_path):
    c, loop, devices, hub = away_client(tmp_path)
    assert c.get("/api/where").json() == {"away": False}
    paired = _paired(c, devices)
    assert c.get("/api/where", headers=paired).json() == {"away": True}
    assert c.post("/api/say", json={"text": "привет"}).json() == {"ok": True}
    assert c.post("/api/say", json={"text": "оттуда"}, headers=paired).json() == {"ok": True}
    home, there = loop.typed
    assert home == ("привет", None)
    assert there[0] == "оттуда" and there[1].voice is False  # into the conversation only
    there[1].play(_np.zeros(10, dtype=_np.float32), 48_000)
    assert c.post("/api/speak", json={"text": "ещё раз"}, headers=paired).status_code == 403 and loop.repeated == []
    hub.board.show("plan", "План", "text", "x", speech="прочитай")
    assert c.post("/api/board/plan/speak", json={}, headers=paired).status_code == 403 and loop.reading == []
    assert c.post("/api/speak", json={"text": "ещё раз"}).json() == {"ok": True} and loop.repeated == ["ещё раз"]
