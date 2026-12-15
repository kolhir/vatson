import json

from watson.ui import UiHub
from tests.test_sessions import registry, transcript


def hub(tmp_path, **kw):
    return UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects",
                 alive=lambda pid: True, **kw)


def test_the_log_becomes_state_and_a_conversation(tmp_path):
    h = hub(tmp_path)
    for kind, text in [("state", "RECORDING"), ("level", "-12 дБ"), ("heard", "что с сессиями"), ("state", "SPEAKING"),
                       ("said", "Всё тихо."), ("tool", "Bash ls"), ("timing", "1.2 с")]:
        h.log(kind, text)
    snap = h.snapshot()
    assert snap["state"] == "SPEAKING"
    assert [(e["kind"], e["text"]) for e in snap["entries"]] == [
        ("heard", "что с сессиями"), ("said", "Всё тихо."), ("tool", "Bash ls")]


def test_only_the_recent_conversation_is_kept(tmp_path):
    h = hub(tmp_path, history=3)
    for i in range(5):
        h.log("said", f"фраза {i}")
    assert [e["text"] for e in h.snapshot()["entries"]] == ["фраза 2", "фраза 3", "фраза 4"]


def test_the_line_of_questions_is_shown_until_it_is_answered(tmp_path):
    h = hub(tmp_path)
    now = {"id": 1, "text": "Отправка на сервер, git push.", "strict": True, "remote": False, "until": None}
    waiting = {"id": 2, "text": "Удалить build?", "strict": False, "remote": False, "until": None}
    h.questions(now, [waiting])
    snap = h.snapshot()
    assert snap["question"] == now and snap["queue"] == [waiting] and h.question == now
    h.questions(None, [], [{**now, "how": "yes"}])
    assert h.snapshot()["question"] is None and h.snapshot()["asked"] == [{**now, "how": "yes"}]


def test_sessions_that_wait_for_the_user_come_first_with_their_last_answer(tmp_path):
    registry(tmp_path, crm=("busy", None, 1), lab=("idle", None, 2), cat=("waiting", "user input", 3))
    transcript(tmp_path, "lab", "Отчёт готов.")
    h = hub(tmp_path)
    h.refresh_sessions()
    got = h.snapshot()["sessions"]
    assert [(s["name"], s["status"]) for s in got] == [("cat", "waiting_answer"), ("crm", "working"), ("lab", "done")]
    assert got[2]["reply"] == "Отчёт готов." and got[2]["cwd"] == "/work/lab"


def test_sessions_of_dead_processes_are_not_shown(tmp_path):
    registry(tmp_path, crm=("busy", None, 1), lab=("idle", None, 2))
    h = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects",
              alive=lambda pid: pid == 101)
    h.refresh_sessions()
    assert [s["name"] for s in h.snapshot()["sessions"]] == ["lab"]


def test_subscribers_get_a_fresh_snapshot_on_every_change_and_only_on_change(tmp_path):
    registry(tmp_path, crm=("busy", None, 1))
    h = hub(tmp_path)
    q = h.subscribe()
    h.log("said", "Привет.")
    assert q.get_nowait()["entries"][-1]["text"] == "Привет."
    h.refresh_sessions()
    assert q.get_nowait()["sessions"][0]["name"] == "crm"
    h.refresh_sessions()  # nothing changed
    assert q.empty()
    h.unsubscribe(q)
    h.log("said", "Пока.")
    assert q.empty()


def test_the_assistants_own_session_is_not_listed_and_titles_are(tmp_path):
    registry(tmp_path, crm=("idle", None, 1), brain=("busy", None, 2))
    transcript(tmp_path, "crm", "Готово.")
    with (tmp_path / "projects" / "-work-crm" / "id-crm.jsonl").open("a") as f:
        f.write("\n" + json.dumps({"type": "ai-title", "aiTitle": "Выгрузка"}))
    h = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True,
              mine=lambda pid: pid == 101)
    h.refresh_sessions()
    rows = h.snapshot()["sessions"]
    assert [(r["name"], r["title"], r["reply"]) for r in rows] == [("crm", "Выгрузка", "Готово.")]
    assert h.feed("crm")["items"][-1]["text"] == "Готово." and h.feed("нет такой") is None


def test_what_the_assistant_shows_opens_on_the_active_desk_and_closes_with_the_tile(tmp_path):
    from watson.desks import panels

    h = hub(tmp_path)
    h.board.show("plan", "План", "text", "x")
    assert "shown:plan" in panels(h.snapshot()["desk"]["stage"])
    h.board.hide("plan")
    assert "shown:plan" not in panels(h.snapshot()["desk"]["stage"])


def test_a_session_window_lives_while_the_session_does(tmp_path):
    from watson.desks import panels

    registry(tmp_path, crm=("busy", None, 1))
    h = hub(tmp_path)
    assert h.desks.open("session:crm") is True  # sessions are not read yet: do not lose what the file remembers
    h.refresh_sessions()
    assert "session:crm" in panels(h.snapshot()["desk"]["stage"]) and h.desks.open("session:нет") is False
    (tmp_path / "sessions" / "100.json").unlink()
    h.refresh_sessions()
    assert "session:crm" not in panels(h.snapshot()["desk"]["stage"])


def test_a_session_row_says_what_is_happening_right_now(tmp_path):
    registry(tmp_path, crm=("busy", None, 1), lab=("waiting", "user input", 2))
    transcript(tmp_path, "lab", "Какую ветку брать?")
    d = tmp_path / "projects" / "-work-crm"
    d.mkdir(parents=True)
    (d / "id-crm.jsonl").write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "pytest", "description": "Запускаю тесты"}}]}}))
    h = hub(tmp_path)
    h.refresh_sessions()
    rows = {r["name"]: r for r in h.snapshot()["sessions"]}
    assert rows["crm"]["now"] == "Bash: Запускаю тесты" and rows["lab"]["now"] == "Какую ветку брать?"


def test_the_now_line_carries_no_markdown_marks(tmp_path):
    registry(tmp_path, lab=("idle", None, 2))
    transcript(tmp_path, "lab", "## Итог\n\n**Готово:** коммит `1788cba5` в ветке `feat/x_y`, см. [отчёт](http://x/y). 2 * 3 = 6")
    h = hub(tmp_path)
    h.refresh_sessions()
    assert h.snapshot()["sessions"][0]["now"] == "Итог Готово: коммит 1788cba5 в ветке feat/x_y, см. отчёт. 2 * 3 = 6"


# ---- the dossier of a session -------------------------------------------------------------------------------
import asyncio as _asyncio

from watson.dossier import Notes, Summaries

_LOCAL = {"ports": [{"port": 8000, "proc": "uvicorn", "open": False}], "containers": [], "lan": "192.168.1.5", "tailscale": "", "git": None}


def _dossier_hub(tmp_path, asked):
    async def ask(prompt):
        asked.append(prompt)
        return "- починили экспорт"

    return hub(tmp_path, notes=Notes(tmp_path / "notes.json"), summaries=Summaries(tmp_path / "d", ask), local=lambda cwd: dict(_LOCAL))


async def _settled(h):
    while h._tasks:
        await _asyncio.sleep(0.01)


def test_a_dossier_gathers_what_the_session_waits_for_does_and_runs(tmp_path):
    registry(tmp_path, crm=("waiting", "permission prompt", 5))
    d = tmp_path / "projects" / "-work-crm"
    d.mkdir(parents=True)
    rows = [{"type": "user", "message": {"content": "накати миграцию"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "/work/crm/alembic.ini"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "a", "content": "ok"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "alembic upgrade head"}}]}}]
    (d / "id-crm.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), "utf-8")
    asked = []
    h = _dossier_hub(tmp_path, asked)
    h.refresh_sessions()
    assert h.note("crm", "Сначала бэкап.") and not h.note("нет такой", "x")

    async def scenario():
        first = await h.dossier("crm")
        await _settled(h)
        return first, await h.dossier("crm"), await h.dossier("нет такой")

    first, got, missing = _asyncio.run(scenario())
    assert missing is None
    assert got["waiting"] == "Bash: alembic upgrade head" and got["task"] == "накати миграцию"
    assert [s["text"] for s in got["steps"]] == ["Read: /work/crm/alembic.ini", "Bash: alembic upgrade head"]
    assert got["running"]["ports"] == _LOCAL["ports"] and got["running"]["lan"] == "192.168.1.5"
    assert [(n["text"], n["same"]) for n in got["notes"]] == [("Сначала бэкап.", True)]
    assert first["summary"]["state"] == "making" and got["summary"] == {"state": "ready", "text": "- починили экспорт", "at": got["summary"]["at"], "error": ""}
    assert len(asked) == 1 and "накати миграцию" in asked[0]


def test_a_working_session_is_not_summarised_and_a_change_of_notes_reaches_the_page(tmp_path):
    registry(tmp_path, crm=("busy", None, 5))
    transcript(tmp_path, "crm", "Готово.")
    asked = []
    h = _dossier_hub(tmp_path, asked)
    h.refresh_sessions()

    async def scenario():
        got = await h.dossier("crm")
        await _settled(h)
        return got

    assert _asyncio.run(scenario())["summary"]["state"] == "none" and asked == []
    before = h.snapshot()["rev"]
    h.note("crm", "заметка", by="assistant")
    note = h.notes.of("/work/crm", "id-crm")[0]
    assert note["by"] == "assistant" and h.snapshot()["rev"] > before
    assert h.drop_note(note["id"]) and h.notes.of("/work/crm", "id-crm") == []


def test_a_session_running_in_the_users_tmux_gets_that_terminal_and_only_terminal_sessions_can_be_moved(tmp_path):
    d = registry(tmp_path, crm=("idle", None, 1), meet=("idle", None, 2), brain=("idle", None, 3))
    for pid, id, extra in ((100, "aaaaaaaa-0001", {}), (101, "bbbbbbbb-0002", {"tmux": "meet:@0.%0"}), (102, "cccccccc-0003", {})):
        row = json.loads((d / f"{pid}.json").read_text())
        (d / f"{pid}.json").write_text(json.dumps({**row, "sessionId": id, "entrypoint": "sdk-py", **extra}))
    terms = type("T", (), {"owner": lambda self, pid: None, "listing": lambda self: [], "refresh": lambda self: None,
                           "foreign": lambda self, where: "u.meet" if where.startswith("meet:") else None})()
    h = hub(tmp_path, mine=lambda pid: False, terminals=terms, on_tty=lambda pid: pid != 102)  # 102 is fed by a program
    h.refresh_sessions()
    got = {s["name"]: (s["term"], s["movable"]) for s in h.snapshot()["sessions"]}
    assert got == {"crm": ("", True), "meet": ("u.meet", False), "brain": ("", False)}


def test_a_new_build_of_the_page_reaches_it_once_and_the_talk_survives_a_restart(tmp_path):
    h = hub(tmp_path)
    q = h.subscribe()
    h.set_build("abc")
    h.set_build("abc")
    assert q.qsize() == 1 and q.get_nowait()["build"] == "abc"
    h.log("heard", "привет")
    h.log("said", "На связи.")
    again = hub(tmp_path)
    again.restore_entries(h.entries() + [{"kind": "нечто", "text": "x"}, "мусор"])
    again.restore_entries(None)
    again.log("said", "Обновился.")
    got = again.snapshot()["entries"]
    assert [(e["kind"], e["text"]) for e in got] == [("heard", "привет"), ("said", "На связи."), ("said", "Обновился.")]
    assert len({e["id"] for e in got}) == 3


def test_whoever_listens_hears_the_list_of_sessions_each_time_it_changes(tmp_path):
    registry(tmp_path, crm=("busy", None, 1))
    heard = []
    h = hub(tmp_path)
    h.on_sessions = heard.append
    h.refresh_sessions()
    h.refresh_sessions()  # nothing changed
    registry(tmp_path, crm=("idle", None, 2))
    h.refresh_sessions()
    assert [[s["status"] for s in rows] for rows in heard] == [["working"], ["done"]]
