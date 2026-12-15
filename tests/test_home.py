"""The home panel's data: what each session was started for, its steps, the sessions closed lately, and the voice
drawn on the screen."""
import asyncio
import json

import numpy as np
from starlette.testclient import TestClient

from watson.dossier import plan_of, progress, running_agents
from watson.sessions import first_request, read_sessions
from watson.ui import UiHub
from watson.web import build_app
from tests.test_loop import SAY, build, idle
from tests.test_sessions import registry, transcript


def use(id, name, **given):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": id, "name": name, "input": given}]}}


def result(id, text=""):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": text}]}}


def asked(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def write(tmp_path, name, rows):
    d = tmp_path / "projects" / f"-work-{name}"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"id-{name}.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", "utf-8")


def hub(tmp_path, **kw):
    return UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True, **kw)


# ---- the steps -----------------------------------------------------------------------------------------------

def test_the_latest_todo_list_is_the_plan_and_the_step_under_way_says_what_it_does():
    rows = [use("a", "TodoWrite", todos=[{"content": "Старое", "status": "pending"}]),
            use("b", "TodoWrite", todos=[{"content": "Прочитать код", "status": "completed", "activeForm": "Читаю код"},
                                         {"content": "Написать тест", "status": "in_progress", "activeForm": "Пишу тест"},
                                         {"content": "Закоммитить", "status": "pending"}])]
    assert plan_of(rows) == [{"text": "Прочитать код", "state": "done"}, {"text": "Пишу тест", "state": "now"},
                             {"text": "Закоммитить", "state": "todo"}]


def test_tasks_are_numbered_by_their_results_and_updated_by_number():
    rows = [use("c1", "TaskCreate", subject="Схема", activeForm="Рисую схему"), result("c1", "Task #1 created successfully: Схема"),
            use("c2", "TaskCreate", subject="Миграция"), result("c2", "Task #2 created successfully: Миграция"),
            use("c3", "TaskCreate", subject="Лишнее"), result("c3", "Task #3 created successfully"),
            use("u1", "TaskUpdate", taskId="1", status="completed"), use("u2", "TaskUpdate", taskId="2", status="in_progress"),
            use("u3", "TaskUpdate", taskId="3", status="deleted")]
    assert plan_of(rows) == [{"text": "Схема", "state": "done"}, {"text": "Миграция", "state": "now"}]


def test_without_a_plan_the_last_actions_are_the_steps_and_the_newest_is_under_way_while_it_works():
    items = [{"role": "user", "text": "сделай", "at": ""}, {"role": "tool", "text": "Read: a.py", "at": ""},
             {"role": "tool", "text": "Bash: Запускаю тесты", "at": ""}]
    got = progress([], items, working=True)
    assert got == {"steps": [{"text": "Read: a.py", "state": "done"}, {"text": "Bash: Запускаю тесты", "state": "now"}],
                   "plan": False, "agents": 0, "fresh": False}
    assert progress([], items + [{"role": "user", "text": "ещё", "at": ""}], working=True)["fresh"] is True
    assert progress([], items, working=False)["steps"][-1]["state"] == "done"


def test_helpers_count_while_they_have_not_answered():
    rows = [use("a", "Agent", prompt="x"), use("b", "Agent", prompt="y"), use("c", "Bash", command="ls"), result("a")]
    assert running_agents(rows) == 1
    assert progress(rows, [], working=False)["agents"] == 0


def test_a_long_plan_is_shown_around_the_step_under_way():
    rows = [use("a", "TodoWrite", todos=[{"content": f"шаг {i}", "status": "completed" if i < 9 else "pending"} for i in range(12)])]
    steps = progress(rows, [], working=True)["steps"]
    assert len(steps) == 8 and steps[0]["text"] == "шаг 4" and steps[2]["text"] == "шаг 6"


# ---- the goal --------------------------------------------------------------------------------------------------

def test_the_goal_is_the_first_request_not_a_system_note(tmp_path):
    registry(tmp_path, crm=("busy", None, 1))
    write(tmp_path, "crm", [asked("<system-reminder>не то</system-reminder>"), {"type": "user", "isMeta": True, "message": {"content": "мета"}},
                            asked("Перевести ватсап на свой мост"), asked("а ещё вот это")])
    session = read_sessions(tmp_path / "sessions")["crm"]
    assert first_request(tmp_path / "projects", session) == "Перевести ватсап на свой мост"


def test_a_session_without_a_request_yet_has_no_goal_and_gets_one_later(tmp_path):
    registry(tmp_path, crm=("busy", None, 1))
    h = hub(tmp_path)
    h.refresh_sessions()
    assert h.snapshot()["sessions"][0]["goal"] == ""
    write(tmp_path, "crm", [asked("**Аудит** серверов")])
    h.refresh_sessions()
    row = h.snapshot()["sessions"][0]
    assert row["goal"] == "Аудит серверов" and row["steps"] == [] and row["plan"] is False


def test_a_card_carries_its_steps_and_when_its_process_started(tmp_path):
    d = registry(tmp_path, crm=("busy", None, 5))
    row = json.loads((d / "100.json").read_text())
    (d / "100.json").write_text(json.dumps({**row, "startedAt": 1234}))
    write(tmp_path, "crm", [asked("сделай"), use("a", "TodoWrite", todos=[{"content": "Тесты", "status": "in_progress"}])])
    h = hub(tmp_path)
    h.refresh_sessions()
    got = h.snapshot()["sessions"][0]
    assert got["started_at"] == 1234 and got["steps"] == [{"text": "Тесты", "state": "now"}] and got["plan"] is True


# ---- the archive ------------------------------------------------------------------------------------------------

def test_a_session_whose_process_ended_goes_to_the_archive_and_survives_a_restart(tmp_path):
    registry(tmp_path, crm=("idle", None, 1), lab=("busy", None, 2))
    transcript(tmp_path, "crm", "Готово, всё работает.")
    h = hub(tmp_path, ended_path=tmp_path / "ended.json")
    h.refresh_sessions()
    assert h.snapshot()["ended"] == []
    (tmp_path / "sessions" / "100.json").unlink()
    h.refresh_sessions()
    ended = h.snapshot()["ended"]
    assert [(e["name"], e["status"], e["reply"]) for e in ended] == [("crm", "closed", "Готово, всё работает.")]
    assert ended[0]["ended_at"] > 0 and [s["name"] for s in h.snapshot()["sessions"]] == ["lab"]
    again = hub(tmp_path, ended_path=tmp_path / "ended.json")
    assert again.snapshot()["ended"] == ended
    assert again.ended_session("id-crm")["cwd"] == "/work/crm" and again.ended_session("id-lab") is None


def test_a_closed_session_continued_leaves_the_archive(tmp_path):
    registry(tmp_path, crm=("idle", None, 1))
    h = hub(tmp_path)
    h.refresh_sessions()
    (tmp_path / "sessions" / "100.json").unlink()
    h.refresh_sessions()
    assert len(h.snapshot()["ended"]) == 1
    registry(tmp_path, crm=("busy", None, 3))
    h.refresh_sessions()
    assert h.snapshot()["ended"] == []


def test_only_a_closed_session_is_continued_and_only_in_its_own_folder(tmp_path):
    class Terms:
        def __init__(self):
            self.made = []

        def create(self, cwd, command=None, runs=""):
            self.made.append((cwd, command))
            return "t1"

        def refresh(self):
            pass

        def listing(self):
            return []

        def exists(self, id):
            return id == "t1"

        def owner(self, pid):
            return None

        def foreign(self, tmux):
            return None

    class Loop:
        pass

    registry(tmp_path, crm=("idle", None, 1))
    terms = Terms()
    h = hub(tmp_path, terminals=terms)
    h.refresh_sessions()
    (tmp_path / "sessions" / "100.json").unlink()
    h.refresh_sessions()
    c = TestClient(build_app(h, Loop()))
    assert c.post("/api/session/new", json={"cwd": "/work/lab", "resume": "id-crm"}).status_code == 400
    assert c.post("/api/session/new", json={"cwd": "/work/crm", "resume": "id-other"}).status_code == 400
    assert c.post("/api/session/new", json={"cwd": "/work/crm", "resume": "id-crm"}).json() == {"ok": True}
    assert terms.made[-1][0] == "/work/crm" and terms.made[-1][1][-2:] == ["--resume", "id-crm"]


# ---- what the assistant shows on the home panel -------------------------------------------------------------------

def test_a_home_tile_stays_in_its_block_and_does_not_open_a_window(tmp_path):
    from watson.desks import panels

    h = hub(tmp_path)
    h.board.show("home-tasks", "Задачи", "text", "- ответить Ивану")
    h.board.show("plan", "План", "text", "1. шаг")
    opened = panels(h.snapshot()["desk"]["stage"])
    assert "shown:plan" in opened and "shown:home-tasks" not in opened


# ---- the voice ----------------------------------------------------------------------------------------------------

def test_the_microphone_and_the_voice_reach_only_screens_that_draw_them(tmp_path):
    h = hub(tmp_path)
    h.mic(np.full(1280, 0.1, dtype=np.float32))  # nobody listens: nothing is computed or kept
    q = h.pulse_subscribe()
    h.mic(np.zeros(1280, dtype=np.float32))
    h.mic(np.full(1280, 0.25, dtype=np.float32))
    assert q.get_nowait() == {"mic": 0.0} and 0.85 < q.get_nowait()["mic"] <= 1.0
    loud = np.concatenate([np.full(1200, 0.5), np.full(1200, 0.05)]).astype(np.float32)
    h.voice(loud, 24000)
    got = q.get_nowait()
    assert got["step"] == 0.05 and got["voice"][0] == 1.0 and got["voice"][1] < 0.5
    h.pulse_unsubscribe(q)
    h.mic(np.full(1280, 0.1, dtype=np.float32))
    assert q.empty()


async def test_the_loop_hands_over_what_it_hears_while_listening_and_what_it_says():
    loop, p, events = build(SAY + [("wait", lambda: "Готово." in p["speaker"].sentences), ("silence", 3)], ["сделай"], [["Готово."]])
    heard, said = [], []
    loop.on_mic = lambda frame: heard.append(float(frame[0]))
    loop.on_voice = lambda pcm, rate: said.append(rate)
    await loop.run()
    assert len(heard) >= 5 and said  # the phrase was heard frame by frame, and the answer said aloud was handed over
    assert idle(loop)()


async def test_a_broken_screen_never_costs_the_voice_a_sentence():
    loop, p, events = build(SAY + [("wait", lambda: "Готово." in p["speaker"].sentences), ("silence", 3)], ["сделай"], [["Готово."]])

    def broken(pcm, rate):
        raise RuntimeError("экран упал")

    loop.on_voice = broken
    await loop.run()
    assert p["player"].played


def test_the_pulse_stream_is_its_own_channel(tmp_path):
    h = hub(tmp_path)
    app = build_app(h, object())
    routes = [r.path for r in app._app.routes]
    assert "/api/pulse" in routes
    assert asyncio.iscoroutinefunction(next(r.endpoint for r in app._app.routes if r.path == "/api/pulse"))
