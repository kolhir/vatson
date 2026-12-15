import json

import pytest

from watson.desks import Desks, close_panel, normalize, open_panel, panels

ANY = lambda panel: True  # noqa: E731


def tabs(*ids, active=None):
    return {"tabs": list(ids), "active": active or ids[0]}


def test_normalize_drops_what_does_not_exist_and_collapses_what_is_left():
    tree = {"split": "row", "sizes": [50, 50], "children": [tabs("home", "ghost"), {"split": "col", "children": [tabs("ghost"), tabs("log")]}]}
    assert normalize(tree, lambda p: p != "ghost") == {"split": "row", "sizes": [50, 50], "children": [tabs("home"), tabs("log")]}
    assert normalize(tabs("ghost"), lambda p: p != "ghost") is None
    assert normalize({"split": "row", "children": [tabs("a")]}, ANY) == tabs("a")


def test_normalize_repairs_sizes_duplicates_the_active_tab_and_garbage():
    tree = {"split": "col", "sizes": [3, "x"], "children": [tabs("a", "a", "b", active="zzz"), tabs("a", "c"), "мусор", {"tabs": "нет"}]}
    assert normalize(tree, ANY) == {"split": "col", "sizes": [50, 50], "children": [tabs("a", "b"), tabs("c")]}
    assert normalize({"split": "row", "sizes": [1, 3], "children": [tabs("a"), tabs("b")]}, ANY)["sizes"] == [25, 75]
    assert normalize("мусор", ANY) is None and normalize({"split": "diagonal", "children": [tabs("a")]}, ANY) is None


def test_a_split_inside_a_split_of_the_same_direction_is_one_split():
    tree = {"split": "row", "sizes": [50, 50], "children": [tabs("a"), {"split": "row", "sizes": [50, 50], "children": [tabs("b"), tabs("c")]}]}
    assert normalize(tree, ANY) == {"split": "row", "sizes": [50, 25, 25], "children": [tabs("a"), tabs("b"), tabs("c")]}


def test_opening_puts_a_panel_next_to_its_own_kind_or_into_the_main_group():
    stage = {"split": "row", "sizes": [60, 40], "children": [tabs("home", "session:crm"), tabs("talk")]}
    got = open_panel(stage, "session:lab")
    assert got["children"][0] == tabs("home", "session:crm", "session:lab", active="session:lab")
    got = open_panel(stage, "shown:plan")
    assert got["children"][0]["tabs"][-1] == "shown:plan"  # no shown panels yet: where "home" is
    assert open_panel(None, "talk") == tabs("talk")


def test_opening_what_is_already_open_only_brings_it_forward():
    stage = tabs("home", "talk", "log", active="log")
    assert open_panel(stage, "talk") == tabs("home", "talk", "log", active="talk")


@pytest.mark.parametrize("side, direction, order", [
    ("right", "row", ["talk", "log"]), ("left", "row", ["log", "talk"]),
    ("below", "col", ["talk", "log"]), ("above", "col", ["log", "talk"])])
def test_opening_beside_a_panel_splits_its_group(side, direction, order):
    got = open_panel(tabs("home", "talk", active="talk"), "log", near="talk", side=side)
    assert got["split"] == direction and [c["tabs"][-1] for c in got["children"]] == order and got["sizes"] == [50, 50]


def test_moving_an_open_panel_takes_it_out_of_its_old_place():
    stage = {"split": "row", "sizes": [60, 40], "children": [tabs("home", "log"), tabs("talk")]}
    got = open_panel(stage, "log", near="talk", side="below")
    assert got == {"split": "row", "sizes": [60, 40], "children": [tabs("home"), {"split": "col", "sizes": [50, 50], "children": [tabs("talk"), tabs("log")]}]}
    assert open_panel(stage, "log", near="talk", side="tab")["children"][1] == tabs("talk", "log", active="log")
    assert open_panel(stage, "log", near="нет такой", side="right") == normalize(stage, ANY) | {"children": [tabs("home", "log", active="log"), tabs("talk")]}


def test_closing_removes_the_panel_and_the_emptied_group():
    stage = {"split": "row", "sizes": [60, 40], "children": [tabs("home", "log", active="log"), tabs("talk")]}
    assert close_panel(stage, "talk") == tabs("home", "log", active="log")
    assert close_panel(stage, "log")["children"][0] == tabs("home")
    assert close_panel(tabs("home"), "home") is None and panels(stage) == ["home", "log", "talk"]


def desks(tmp_path, exists=ANY):
    return Desks(tmp_path / "desks.json", exists)


def test_a_fresh_workspace_has_one_desk_with_the_overview_the_talk_and_the_log(tmp_path):
    d = desks(tmp_path)
    snap = d.snapshot()
    assert snap["active"] == "main" and snap["list"] == [{"name": "main", "title": "Главный"}]
    assert panels(snap["stage"]) == ["home", "talk", "log"]


def test_changes_are_saved_announced_and_survive_a_restart(tmp_path):
    calls = []
    d = desks(tmp_path)
    d.on_change = lambda: calls.append(1)
    d.open("session:crm")
    d.open("session:crm")  # already open and in front: nothing changes
    d.close("log")
    assert len(calls) == 2
    again = desks(tmp_path)
    assert panels(again.snapshot()["stage"]) == ["home", "session:crm", "talk"]


def test_desks_are_made_switched_renamed_and_removed(tmp_path):
    d = desks(tmp_path)
    name = d.create("Акме CRM")
    assert name == "desk-2" and d.snapshot()["active"] == name and panels(d.snapshot()["stage"]) == ["home", "talk", "log"]
    d.open("session:crm")
    assert d.switch("main") is True and "session:crm" not in panels(d.snapshot()["stage"])
    assert d.switch("нет такого") is False
    assert d.find("акме crm") == name and d.find("Главный") == "main" and d.find("  ") is None
    assert d.rename(name, "CRM") is True and d.snapshot()["list"][1] == {"name": name, "title": "CRM"}
    assert d.remove("main") is True and d.snapshot()["active"] == name
    assert d.remove(name) is False  # the last desk stays


def test_the_page_can_hand_back_the_arrangement_but_not_invent_panels(tmp_path):
    d = desks(tmp_path, exists=lambda p: p in ("home", "talk", "log"))
    assert d.set_stage({"split": "col", "sizes": [70, 30], "children": [tabs("home", "выдуманная"), tabs("log", "talk")]}) is True
    assert d.snapshot()["stage"] == {"split": "col", "sizes": [70, 30], "children": [tabs("home"), tabs("log", "talk")]}
    assert d.set_stage("мусор") is False and panels(d.snapshot()["stage"]) == ["home", "log", "talk"]


def test_panels_that_stopped_existing_are_pruned_everywhere(tmp_path):
    alive = {"home", "talk", "log", "session:crm"}
    d = desks(tmp_path, exists=lambda p: p in alive)
    d.open("session:crm")
    d.create("Второй")
    d.open("session:crm")
    alive.discard("session:crm")
    assert d.prune() is True and d.prune() is False
    d.switch("main")
    assert "session:crm" not in panels(d.snapshot()["stage"])


def test_a_broken_file_is_a_fresh_workspace_and_an_emptied_desk_gets_the_overview_back(tmp_path):
    (tmp_path / "desks.json").write_text("{не json")
    d = desks(tmp_path)
    for p in ("home", "talk", "log"):
        d.close(p)
    assert panels(d.snapshot()["stage"]) == ["home"]
    (tmp_path / "desks.json").write_text(json.dumps({"active": "x", "desks": {"a": {"title": 5, "stage": 7}}}))
    snap = desks(tmp_path).snapshot()
    assert snap["active"] == "a" and panels(snap["stage"]) == ["home"]
