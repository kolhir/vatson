import json
import os
import subprocess

import pytest

from watson.sessions import (SessionStatus, SessionWatcher, asks_user, last_reply, read_sessions, typed_into,
                             watch_marker)


def registry(tmp_path, **sessions):
    """sessions: name -> (status, waitingFor, statusUpdatedAt). Shapes are those of ~/.claude/sessions/<pid>.json."""
    d = tmp_path / "sessions"
    d.mkdir(exist_ok=True)
    for i, (name, (status, waiting_for, updated)) in enumerate(sessions.items()):
        row = {"pid": 100 + i, "sessionId": f"id-{name}", "cwd": f"/work/{name}", "kind": "interactive",
               "name": name, "status": status, "statusUpdatedAt": updated}
        if waiting_for:
            row["waitingFor"] = waiting_for
        (d / f"{100 + i}.json").write_text(json.dumps(row), "utf-8")
    return d


def transcript(tmp_path, name, *texts):
    """One finished assistant turn per text, in the shape of a real transcript."""
    d = tmp_path / "projects" / f"-work-{name}"
    d.mkdir(parents=True, exist_ok=True)
    rows = []
    for text in texts:
        rows += [
            {"type": "user", "message": {"role": "user", "content": "сделай"}},
            {"type": "assistant", "message": {"stop_reason": "tool_use", "content": [{"type": "tool_use", "name": "Bash"}]}},
            {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": "x"}]}},
            {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}},
            {"type": "system", "subtype": "turn_duration"},
        ]
    (d / f"id-{name}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "utf-8")
    return tmp_path / "projects"


def test_statuses_are_read_from_the_registry(tmp_path):
    d = registry(tmp_path, crm=("busy", None, 1), lab=("idle", None, 2), cat=("waiting", "permission prompt", 3),
                 mail=("waiting", "user input", 4), odd=("something-new", None, 5))
    got = {name: s.status for name, s in read_sessions(d).items()}
    assert got == {"crm": SessionStatus.WORKING, "lab": SessionStatus.DONE, "cat": SessionStatus.WAITING_PERMISSION,
                   "mail": SessionStatus.WAITING_ANSWER, "odd": SessionStatus.WORKING}


def test_broken_registry_files_are_skipped_and_keys_are_never_opened(tmp_path):
    d = registry(tmp_path, crm=("idle", None, 1))
    (d / "1.json").write_text("{not json", "utf-8")
    (d / "2.json").write_text("[]", "utf-8")
    (d / "3.json").write_text('{"pid": 3}', "utf-8")  # no name, no status
    (d / "4.key").mkdir()  # reading it would raise
    assert list(read_sessions(d)) == ["crm"]
    assert read_sessions(tmp_path / "missing") == {}


def test_last_reply_is_the_text_of_the_last_finished_turn(tmp_path):
    d = registry(tmp_path, crm=("idle", None, 1))
    projects = transcript(tmp_path, "crm", "Первый ответ.", "Тесты прошли, 42 из 42.")
    assert last_reply(projects, read_sessions(d)["crm"]) == "Тесты прошли, 42 из 42."


def test_last_reply_survives_missing_empty_and_broken_transcripts(tmp_path):
    d = registry(tmp_path, crm=("idle", None, 1))
    session = read_sessions(d)["crm"]
    assert last_reply(tmp_path / "projects", session) == ""
    projects = transcript(tmp_path, "crm")
    assert last_reply(projects, session) == ""
    (projects / "-work-crm" / "id-crm.jsonl").write_text('{"type": "assistant", "message": 5}\n{broken\n\n', "utf-8")
    assert last_reply(projects, session) == ""


def put(tmp_path, pid, name, status, updated, waiting_for=None):
    """One registry file, by pid: the way to rename a session or change its status in place."""
    d = tmp_path / "sessions"
    d.mkdir(exist_ok=True)
    row = {"pid": pid, "sessionId": f"id-{pid}", "cwd": f"/work/{pid}", "kind": "interactive", "name": name,
           "status": status, "statusUpdatedAt": updated}
    if waiting_for:
        row["waitingFor"] = waiting_for
    (d / f"{pid}.json").write_text(json.dumps(row), "utf-8")


def reply(tmp_path, pid, *texts):
    d = tmp_path / "projects" / f"-work-{pid}"
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": t}]}}
            for t in texts]
    (d / f"id-{pid}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "utf-8")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def watcher(tmp_path, socket="watson-none"):
    said, shorts, clock = [], [], Clock()
    w = SessionWatcher(lambda text, short: (said.append(text), shorts.append(short)), sessions_dir=tmp_path / "sessions",
                       projects_dir=tmp_path / "projects", socket=socket, clock=clock)
    w.shorts, w.clock = shorts, clock
    return w, said


@pytest.fixture
def tmux():
    """A real tmux server of our own with one terminal t1, the way the assistant's terminals live in `-L watson`."""
    socket = f"watson-watch-test-{os.getpid()}"
    subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", "new-session", "-d", "-s", "t1", "sleep 600"], check=True)
    pid = int(subprocess.run(["tmux", "-L", socket, "list-panes", "-t", "t1", "-F", "#{pane_pid}"],
                             capture_output=True, text=True).stdout)
    yield socket, pid
    subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True)


def test_every_session_in_our_tmux_is_followed_without_being_asked(tmp_path, tmux):
    socket, pid = tmux
    put(tmp_path, pid, "Взломанное реле", "busy", 1)
    put(tmp_path, 777, "чужая", "busy", 1)  # not in our tmux, nobody wrote to it
    reply(tmp_path, pid, "Готово. Когда делать /revoke в BotFather: сейчас. Новые токены вставь в чат.")
    w, said = watcher(tmp_path, socket)
    w.poll()
    put(tmp_path, pid, "Взломанное реле", "idle", 2)
    put(tmp_path, 777, "чужая", "idle", 2)
    w.poll()
    w.poll()
    assert len(said) == 1 and said[0].startswith("[событие] Сессия Взломанное реле закончила работу.")
    assert "revoke" in said[0] and w.shorts == ["Сессия «Взломанное реле» закончила."]
    assert [r["name"] for r in w.pending()] == ["Взломанное реле"]  # its answer asks the user to act


def test_typing_into_a_terminal_follows_its_session_again_after_it_was_unwatched(tmp_path, tmux):
    socket, pid = tmux
    put(tmp_path, pid, "relay", "idle", 1)
    w, said = watcher(tmp_path, socket)
    w.poll()
    w.unwatch("relay")
    put(tmp_path, pid, "relay", "idle", 2)
    w.poll()
    assert said == []
    w.on_tool("Bash", {"command": 'tmux -L watson send-keys -t t1 "продолжай" Enter; sleep 3; tmux -L watson capture-pane -p -t t1'})
    put(tmp_path, pid, "relay", "busy", 3)
    w.poll()
    put(tmp_path, pid, "relay", "idle", 4)
    w.poll()
    assert len(said) == 1 and "relay закончила" in said[0]


def test_a_session_written_to_is_followed_until_told_otherwise_not_only_once(tmp_path):
    put(tmp_path, 101, "crm", "idle", 1)
    reply(tmp_path, 101, "Готово, тесты прошли.")
    w, said = watcher(tmp_path)
    w.on_tool("SendMessage", {"to": "crm", "message": "прогони тесты"})
    w.poll()
    assert said == []  # nothing has happened since the command was sent
    for at in (2, 4, 6):
        put(tmp_path, 101, "crm", "busy", at)
        w.poll()
        put(tmp_path, 101, "crm", "idle", at + 1)
        w.poll()
    assert len(said) == 3  # every turn is reported, not just the first one
    assert w.pending() == []  # a plain report asks nothing of the user


def test_a_renamed_session_is_the_same_session(tmp_path):
    put(tmp_path, 101, "new-session", "busy", 1)
    w, said = watcher(tmp_path)
    w.on_tool("Bash", {"command": 'echo watson-watch "new-session"'})
    put(tmp_path, 101, "Взломанное реле Hetzner 203.0.113.10", "busy", 1)  # Claude named it by its task
    w.poll()
    put(tmp_path, 101, "Взломанное реле Hetzner 203.0.113.10", "waiting", 2, "user input")
    w.poll()
    assert len(said) == 1 and "Hetzner 203.0.113.10 ждёт ответа" in said[0]
    assert w.current(said[0])  # still true by its pid, though the name it was followed by is gone


def test_a_name_with_spaces_from_the_marker_is_followed(tmp_path):
    put(tmp_path, 101, "Взломанное реле Hetzner 203.0.113.10", "busy", 1)
    w, said = watcher(tmp_path)
    w.on_tool("Bash", {"command": 'echo watson-watch "Взломанное реле Hetzner 203.0.113.10"'})
    put(tmp_path, 101, "Взломанное реле Hetzner 203.0.113.10", "idle", 2)
    w.poll()
    assert len(said) == 1


def test_a_session_asked_for_before_it_is_in_the_registry_is_followed_when_it_appears(tmp_path):
    w, said = watcher(tmp_path)
    w.poll()
    w.watch("lab")
    put(tmp_path, 101, "lab", "busy", 1)
    w.poll()
    put(tmp_path, 101, "lab", "idle", 2)
    w.poll()
    assert len(said) == 1


def test_waiting_sessions_are_reminded_after_ten_minutes_then_every_hour_until_answered(tmp_path):
    put(tmp_path, 101, "crm", "busy", 1)
    w, said = watcher(tmp_path)
    w.watch("crm")
    put(tmp_path, 101, "crm", "waiting", 2, "permission prompt")
    w.poll()
    assert len(said) == 1 and "ждёт разрешения" in said[0]
    w.clock.now += 9 * 60
    w.poll()
    assert len(said) == 1
    w.clock.now += 61
    w.poll()
    assert len(said) == 2 and said[1].startswith("[событие] Напоминание: сессия crm всё ещё ждёт разрешения, уже 10 мин")
    w.clock.now += 30 * 60
    w.poll()
    assert len(said) == 2  # the next one is an hour later, not ten minutes
    w.clock.now += 31 * 60
    w.poll()
    assert len(said) == 3 and "уже 71 мин" in said[2]
    put(tmp_path, 101, "crm", "busy", 3)  # somebody answered it
    w.poll()
    assert w.pending() == []
    w.clock.now += 5 * 3600
    w.poll()
    assert len(said) == 3


def test_a_finished_session_whose_answer_asks_the_user_is_reminded_too(tmp_path):
    put(tmp_path, 101, "relay", "busy", 1)
    reply(tmp_path, 101, "Когда делать /revoke в BotFather: сейчас. Новые токены вставь в чат.")
    w, said = watcher(tmp_path)
    w.watch("relay")
    put(tmp_path, 101, "relay", "idle", 2)
    w.poll()
    w.clock.now += 601
    w.poll()
    assert len(said) == 2 and "ждёт тебя после своего ответа" in said[1] and "revoke" in said[1]


def test_pending_changes_are_handed_to_the_screen(tmp_path):
    put(tmp_path, 101, "crm", "busy", 1)
    w, said = watcher(tmp_path)
    seen = []
    w.on_pending = seen.append
    w.watch("crm")
    put(tmp_path, 101, "crm", "waiting", 2, "user input")
    w.poll()
    assert [[r["id"] for r in rows] for rows in seen] == [["id-101"]]
    put(tmp_path, 101, "crm", "busy", 3)
    w.poll()
    assert seen[-1] == []


def test_at_the_first_look_only_what_waits_now_is_told(tmp_path, tmux):
    socket, pid = tmux
    put(tmp_path, pid, "asks", "waiting", 1, "user input")
    w, said = watcher(tmp_path, socket)
    w.poll()
    assert len(said) == 1 and "asks ждёт ответа" in said[0]
    w2, said2 = watcher(tmp_path, socket)
    put(tmp_path, pid, "asks", "idle", 1)  # finished before we came: old news
    w2.poll()
    assert said2 == []


def test_at_the_first_look_a_lately_finished_session_that_asks_the_user_is_reminded(tmp_path, tmux):
    socket, pid = tmux
    w, said = watcher(tmp_path, socket)
    put(tmp_path, pid, "relay", "idle", int((w.clock.now - 25 * 60) * 1000))  # stopped while the assistant was down
    reply(tmp_path, pid, "Когда делать /revoke: сейчас. Вставь новые токены.")
    put(tmp_path, 9999999, "old", "idle", int((w.clock.now - 2 * 86400) * 1000))
    w.poll()
    assert len(said) == 1 and said[0].startswith("[событие] Напоминание: сессия relay всё ещё ждёт тебя после своего ответа, уже 25 мин")
    assert [r["name"] for r in w.pending()] == ["relay"]
    w.poll()
    assert len(said) == 1


def test_a_new_idle_session_is_not_news_until_it_works(tmp_path, tmux):
    socket, pid = tmux
    w, said = watcher(tmp_path, socket)
    w.poll()
    put(tmp_path, pid, "fresh", "idle", 1)  # just started in our tmux, waits for its first command
    w.poll()
    assert said == []
    put(tmp_path, pid, "fresh", "idle", 2)  # got a command and finished between two looks
    w.poll()
    assert len(said) == 1


def test_news_is_stale_only_once_the_session_moved_on(tmp_path):
    put(tmp_path, 101, "crm", "busy", 1)
    w, said = watcher(tmp_path)
    w.watch("crm")
    put(tmp_path, 101, "crm", "idle", 2)
    w.poll()
    put(tmp_path, 101, "crm", "idle", 3)  # finished again before the first news was said: the same words twice
    w.poll()
    assert said[0] == said[1]
    assert [w.current(said[0]), w.current(said[1])] == [False, True]  # said once, not twice


def test_unwatch_stops_following_even_in_our_tmux(tmp_path, tmux):
    socket, pid = tmux
    put(tmp_path, pid, "lab", "busy", 1)
    w, said = watcher(tmp_path, socket)
    w.poll()
    w.on_tool("Bash", {"command": "echo watson-unwatch lab"})
    put(tmp_path, pid, "lab", "idle", 2)
    w.poll()
    assert said == []


def test_what_is_followed_is_handed_over_to_the_next_run(tmp_path):
    put(tmp_path, 101, "crm", "busy", 1)
    w, said = watcher(tmp_path)
    w.watch("crm")
    put(tmp_path, 101, "crm", "waiting", 2, "user input")
    w.poll()
    handed = json.loads(json.dumps(w.watched()))
    b, said_b = watcher(tmp_path)
    b.restore(handed)
    b.clock.now = w.clock.now
    b.poll()
    assert said_b == []  # already told
    b.clock.now += 601
    b.poll()
    assert len(said_b) == 1 and "Напоминание" in said_b[0]
    c, _ = watcher(tmp_path)
    c.restore({"crm": 5})  # what an older version left
    c.restore({"known": {"101": ["done", 2]}, "followed": ["101"]})  # and the one before the first look
    assert c.watched()["followed"] == [] and c.watched()["known"] == {}


def test_session_that_disappeared_does_not_break_the_watcher(tmp_path):
    put(tmp_path, 101, "crm", "waiting", 1, "user input")
    w, said = watcher(tmp_path)
    w.watch("crm")
    w.watch("ghost")
    w.poll()
    for f in (tmp_path / "sessions").iterdir():
        f.unlink()
    w.poll()
    assert w.pending() == []


def test_watch_markers():
    assert watch_marker("SendMessage", {"to": "crm", "message": "прогони тесты"}) == ("watch", "crm")
    assert watch_marker("Bash", {"command": "echo watson-watch acme-projects-99"}) == ("watch", "acme-projects-99")
    assert watch_marker("Bash", {"command": 'echo watson-watch "Взломанное реле Hetzner 203.0.113.10"'}) == \
        ("watch", "Взломанное реле Hetzner 203.0.113.10")
    assert watch_marker("Bash", {"command": "echo watson-unwatch 'crm x'"}) == ("unwatch", "crm x")
    assert watch_marker("Bash", {"command": 'n=$(ls); echo watson-watch "$n"'}) is None  # nothing to resolve
    assert watch_marker("Bash", {"command": "echo hello"}) is None
    assert watch_marker("Read", {"file_path": "watson-watch crm"}) is None


def test_terminals_typed_into():
    cmd = 'tmux -L watson send-keys -t t34 "Решение 1" Enter; sleep 3; tmux -L watson capture-pane -p -t t34'
    assert typed_into("Bash", {"command": cmd}) == ["t34"]
    assert typed_into("Bash", {"command": "tmux -L watson send-keys -t t30:@29.%29 1 Enter; tmux -L other send-keys -t t9 x"}) == ["t30"]
    assert typed_into("Bash", {"command": "tmux -L watson capture-pane -p -t t1"}) == []
    assert typed_into("Read", {"file_path": "tmux -L watson send-keys -t t1"}) == []


def test_asks_user():
    assert asks_user("Когда делать /revoke в BotFather: сейчас. Новые токены вставь в чат.")
    assert asks_user("Мержить?")
    assert not asks_user("Готово, 42 теста прошли, коммит abc123.")


def test_the_feed_is_the_conversation_without_the_machinery(tmp_path):
    from watson.sessions import feed

    registry(tmp_path, crm=("idle", None, 1))
    d = tmp_path / "projects" / "-work-crm"
    d.mkdir(parents=True)
    rows = [
        {"type": "user", "timestamp": "2026-12-09T10:00:00.000Z", "message": {"role": "user", "content": "прогони тесты"}},
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "служебное"}},
        {"type": "user", "message": {"role": "user", "content": "<system-reminder>не для глаз</system-reminder>"}},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "думаю"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q", "description": "Запускаю тесты"}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "помощник"}]}},
        {"type": "assistant", "message": {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Все **зелёные**."}]}},
        {"type": "ai-title", "aiTitle": "Тесты CRM"},
        "мусор",
    ]
    (d / "id-crm.jsonl").write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows), "utf-8")
    got = feed(tmp_path / "projects", read_sessions(tmp_path / "sessions")["crm"])
    assert got["title"] == "Тесты CRM"
    assert [(i["role"], i["text"]) for i in got["items"]] == [
        ("user", "прогони тесты"), ("tool", "Bash: Запускаю тесты"), ("assistant", "Все **зелёные**.")]
    assert got["items"][0]["at"] and feed(tmp_path / "projects", read_sessions(tmp_path / "sessions")["crm"], limit=1)["items"][0]["role"] == "assistant"


def test_the_feed_of_a_session_without_a_transcript_is_empty(tmp_path):
    from watson.sessions import feed

    registry(tmp_path, crm=("idle", None, 1))
    assert feed(tmp_path / "projects", read_sessions(tmp_path / "sessions")["crm"]) == {"title": "", "items": []}


def test_event_goes_stale_when_the_session_moved_on_before_it_was_told(tmp_path):
    registry(tmp_path, crm=("idle", None, 1))
    w, said = watcher(tmp_path)
    w.watch("crm")
    w.poll()
    registry(tmp_path, crm=("waiting", None, 2))
    w.poll()
    assert len(said) == 1 and w.current(said[0])  # nothing changed since: still news
    w.watch("crm")
    registry(tmp_path, crm=("busy", None, 3))
    w.poll()
    registry(tmp_path, crm=("waiting", None, 4))
    w.poll()
    registry(tmp_path, crm=("busy", None, 5))  # the user answered it before the event's turn came
    assert not w.current(said[1])
    assert w.current("[событие] не от наблюдателя")
