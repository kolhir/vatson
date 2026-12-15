"""Desks by project: sessions, their terminals and tiles of a project live on its desk, made by itself when needed; a
tile closed on one desk stays on the others; worked-out windows leave the tabs by themselves."""
import json
from pathlib import Path

import pytest

from watson import projects

from watson.board import Board
from watson.desks import Desks, panels
from watson.projects import project_named, project_of
from watson.screen import Screen
from watson.ui import UiHub
from tests.test_sessions import registry

ROOT = Path("/home/u/developing")


@pytest.fixture(autouse=True)
def known_projects(monkeypatch):
    """Desk titles as config.toml `projects` would give them."""
    monkeypatch.setattr(projects, "KNOWN", [("acme_repos", "Acme"), ("lab_app*", "Лаборатория"), ("site", "Сайт"),
                                            ("watson", "Ассистент")])


def test_folders_are_named_as_their_desks():
    assert project_of("/home/u/developing/acme_repos/acme-crm", ROOT) == "Acme"
    assert project_of("/home/u/developing/lab_app_v2/backend", ROOT) == "Лаборатория"
    assert project_of("/home/u/developing/site", ROOT) == "Сайт"
    assert project_of("/home/u/developing/watson/ui", ROOT) == "Ассистент"
    assert project_of("/home/u/developing/planner/web", ROOT) == "planner"
    assert project_of("/home/u", ROOT) == "" and project_of("/tmp/x", ROOT) == "" and project_of(str(ROOT), ROOT) == ""
    assert project_named("lab_app") == "Лаборатория" and project_named(" Acme ") == "Acme"


def sessions(tmp_path, **rows):
    """rows: name -> (status, cwd, updated)."""
    d = tmp_path / "sessions"
    d.mkdir(exist_ok=True)
    for i, (name, (status, cwd, updated)) in enumerate(rows.items()):
        (d / f"{100 + i}.json").write_text(json.dumps({"pid": 100 + i, "sessionId": f"id-{name}", "cwd": cwd, "name": name,
                                                        "status": status, "statusUpdatedAt": updated}))


def hub(tmp_path, desks=None):
    h = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True,
              desks=desks or Desks(tmp_path / "desks.json"), board=Board(tmp_path / "board.json"))
    h.projects_root = ROOT
    return h


def titles(h):
    return {d["title"]: d["name"] for d in h.desks.snapshot()["list"]}


def test_a_session_opened_goes_to_its_projects_desk_which_is_made_and_brought_forward(tmp_path):
    sessions(tmp_path, crm=("busy", "/home/u/developing/acme_repos/acme-crm", 1), odd=("idle", "/home/u/developing/planner", 2))
    h = hub(tmp_path)
    h.refresh_sessions()
    assert [r["project"] for r in h.snapshot()["sessions"]] == ["Acme", "planner"]
    h.desks.open("session:crm")
    desk = h.desks.snapshot()
    acme = titles(h)["Acme"]
    assert desk["active"] == acme and "session:crm" in panels(desk["stage"])
    assert h.desks.where("session:crm") == [acme]
    assert {"name": acme, "title": "Acme", "project": "Acme"} in desk["list"]
    h.desks.open("session:odd")
    assert h.desks.snapshot()["active"] == titles(h)["planner"]


def test_a_desk_made_by_hand_under_the_projects_name_is_its_desk(tmp_path):
    desks = Desks(tmp_path / "desks.json")
    hand = desks.create("Лаборатория")
    desks.switch("main")
    sessions(tmp_path, lab=("busy", "/home/u/developing/lab_app", 1))
    h = hub(tmp_path, desks)
    h.refresh_sessions()
    h.desks.open("session:lab")
    assert h.desks.snapshot()["active"] == hand and len(h.desks.snapshot()["list"]) == 2
    again = Desks(tmp_path / "desks.json")  # it stays the project's desk after a restart
    assert next(d for d in again.snapshot()["list"] if d["name"] == hand)["project"] == "Лаборатория"


def test_beside_a_window_on_the_desk_in_front_a_panel_stays_there(tmp_path):
    sessions(tmp_path, crm=("busy", "/home/u/developing/acme_repos/crm", 1))
    h = hub(tmp_path)
    h.refresh_sessions()
    h.desks.open("session:crm", near="home", side="right")
    assert h.desks.snapshot()["active"] == "main" and h.desks.where("session:crm") == ["main"]


def test_windows_left_on_another_desk_go_over_to_their_projects(tmp_path):
    sessions(tmp_path, crm=("busy", "/home/u/developing/acme_repos/crm", 1), home=("busy", "/home/u", 2))
    desks = Desks(tmp_path / "desks.json")
    desks.set_stage({"tabs": ["home", "session:crm", "session:home"], "active": "session:home"})
    h = hub(tmp_path, desks)
    h.refresh_sessions()
    assert h.sort_desks() is True
    acme = titles(h)["Acme"]
    assert h.desks.where("session:crm") == [acme] and h.desks.where("session:home") == ["main"]
    assert h.desks.snapshot()["active"] == "main"  # moved in the background
    assert h.sort_desks() is False


def test_a_tile_goes_on_the_desk_of_the_project_named_without_bringing_it_forward(tmp_path):
    h = hub(tmp_path)
    h.board.show("costs", "Расходы", "text", "x", project="lab_app")
    lab = titles(h)["Лаборатория"]
    assert h.desks.snapshot()["active"] == "main" and h.desks.where("shown:costs") == [lab]
    h.board.show("plan", "План", "text", "y")
    assert h.desks.where("shown:plan") == ["main"]
    assert h.board.listing()[1]["project"] == "Лаборатория"


def test_a_tile_closed_on_one_desk_stays_on_the_others_and_leaves_the_board_from_the_last(tmp_path):
    h = hub(tmp_path)
    h.board.show("bugs", "Баги", "text", "x")
    other = h.desks.create("Acme")
    h.desks.open("shown:bugs")
    assert sorted(h.desks.where("shown:bugs")) == sorted(["main", other])
    assert h.close_panel("shown:bugs") is True
    assert h.desks.where("shown:bugs") == ["main"] and h.board.get("bugs") is not None
    h.desks.switch("main")
    h.close_panel("shown:bugs")
    assert h.board.get("bugs") is None


def test_the_assistant_closing_a_tile_closes_it_on_this_desk_only(tmp_path):
    h = hub(tmp_path)
    h.board.show("bugs", "Баги", "text", "x")
    other = h.desks.create("Acme")
    h.desks.open("shown:bugs")
    said, ok = Screen(h).close("bugs")
    assert ok and h.desks.where("shown:bugs") == ["main"] and h.board.get("bugs") is not None and other


def test_the_assistant_hears_where_a_tile_went(tmp_path):
    h = hub(tmp_path)
    said, ok = Screen(h).show(id="costs", title="Расходы", kind="text", content="x", project="Лаборатория")
    assert ok and "«Лаборатория»" in said and "«Главный»" in said
    said, ok = Screen(h).show(id="home-tasks", title="Задачи", kind="text", content="- a")
    assert ok and "главной" in said


def test_worked_out_windows_leave_the_tabs_but_not_the_one_in_front_and_not_twice(tmp_path):
    hour = 3600 * 1000
    sessions(tmp_path, old=("idle", "/home/u", 1 * hour), fresh=("idle", "/home/u", 9 * hour), busy=("busy", "/home/u", 0))
    h = hub(tmp_path)
    h.refresh_sessions()
    for name in ("old", "fresh", "busy"):
        h.desks.open(f"session:{name}")
    h.desks.open("home")  # in front
    h.board.show("pinned", "Памятка", "text", "x", pin=True)
    h.board.show("stale", "Старое", "text", "x")
    h.desks.open("home")
    now = h.board.listing()[0]["at"] + 13 * hour
    assert h.tidy(now=10 * hour) is True
    left = panels(h.desks.snapshot()["stage"])
    assert "session:old" not in left and "session:fresh" in left and "session:busy" in left
    h.tidy(now=now)
    left = panels(h.desks.snapshot()["stage"])
    assert "shown:stale" not in left and "shown:pinned" in left and h.board.get("stale") is not None  # off the desk, still on the board
    h.desks.open("session:old")  # the user opened it again: it stays
    assert h.tidy(now=now) is False and "session:old" in panels(h.desks.snapshot()["stage"])
    h.desks.open("shown:pinned")
    h.desks.open("session:fresh")
    assert h.tidy(now=20 * hour) is False  # in front: stays


def test_the_desk_list_says_which_project_a_desk_is_for(tmp_path):
    h = hub(tmp_path)
    assert h.desks.snapshot()["list"] == [{"name": "main", "title": "Главный"}]
    name = h.desks.project_desk("planner")
    assert h.desks.snapshot()["list"][1] == {"name": name, "title": "planner", "project": "planner"}
    assert h.desks.snapshot()["active"] == "main"
