import json

from watson.desks import panels
from watson.screen import Screen
from watson.ui import UiHub
from tests.test_sessions import registry


def screen(tmp_path):
    registry(tmp_path, **{"acme-crm-12": ("idle", None, 1), "catalog-7": ("busy", None, 2)})
    hub = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", alive=lambda pid: True)
    hub.refresh_sessions()
    return Screen(hub), hub


def stage(hub):
    return hub.snapshot()["desk"]["stage"]


def test_panels_are_found_by_what_the_assistant_calls_them(tmp_path):
    s, hub = screen(tmp_path)
    s.show(id="plan", title="План", kind="text", content="x")
    assert [s.panel(x) for x in ("home", "Журнал", "plan", "shown:plan", "session:catalog-7", "CATALOG-7", "crm")] == \
        ["home", "log", "shown:plan", "shown:plan", "session:catalog-7", "session:catalog-7", "session:acme-crm-12"]
    assert s.panel("нет такой") is None and s.panel("session:нет") is None and s.panel("") is None


def test_showing_opens_a_tab_and_hiding_takes_it_away(tmp_path):
    s, hub = screen(tmp_path)
    text, ok = s.show(id="plan", title="План", kind="text", content="x")
    assert ok and "shown:plan" in panels(stage(hub))
    assert s.show(id="Плохой", title="t", kind="text", content="x")[1] is False
    assert s.hide("shown:plan")[1] is True and "shown:plan" not in panels(stage(hub))
    assert s.hide("plan")[1] is False


def test_opening_a_session_window_beside_another_panel(tmp_path):
    s, hub = screen(tmp_path)
    text, ok = s.open("crm", near="журнал", side="left")
    assert ok and "session:acme-crm-12" in text
    column = stage(hub)["children"][1]
    assert column["children"][1] == {"split": "row", "sizes": [50, 50], "children": [
        {"tabs": ["session:acme-crm-12"], "active": "session:acme-crm-12"}, {"tabs": ["log"], "active": "log"}]}
    for bad in (dict(panel="нет такой"), dict(panel="crm", near="нет такой"), dict(panel="crm", near="log", side="diagonal")):
        text, ok = s.open(**bad)
        assert ok is False and text


def test_a_panel_cannot_be_put_beside_one_that_is_not_on_the_desk(tmp_path):
    s, hub = screen(tmp_path)
    text, ok = s.open("home", near="catalog-7", side="right")
    assert ok is False and "не открыта" in text


def test_closing_a_window_keeps_the_session_and_closing_a_tile_removes_it(tmp_path):
    s, hub = screen(tmp_path)
    s.open("catalog-7")
    assert s.close("catalog-7")[1] is True and s.close("catalog-7")[1] is False
    assert s.panel("catalog-7") == "session:catalog-7"
    s.show(id="plan", title="План", kind="text", content="x")
    assert s.close("plan")[1] is True and hub.board.listing() == []


def test_desks_by_their_spoken_names(tmp_path):
    s, hub = screen(tmp_path)
    assert s.desk("new", "Акме")[1] is True and hub.snapshot()["desk"]["active"] == "desk-2"
    assert s.desk("new", "акме")[1] is False and s.desk("new", " ")[1] is False
    assert s.desk("switch", "главный")[1] is True and hub.snapshot()["desk"]["active"] == "main"
    assert s.desk("rename", "Акме", "CRM")[1] is True and s.desk("switch", "crm")[1] is True
    assert s.desk("remove", "CRM")[1] is True and s.desk("remove", "Главный")[1] is False
    assert s.desk("switch", "нет такого")[1] is False and s.desk("взорвать", "Главный")[1] is False


def test_the_description_names_everything_the_assistant_may_refer_to(tmp_path):
    s, hub = screen(tmp_path)
    s.show(id="plan", title="План", kind="text", content="x")
    text = s.now()
    for piece in ("«Главный» (сейчас)", "shown:plan («План»)", "session:catalog-7", "home", "в ряд(", "shown:plan*"):
        assert piece in text, piece
    assert json.dumps(text)  # plain text, nothing exotic


# ---- terminals -------------------------------------------------------------------------------------------

import os

import pytest

from watson.terminals import Terminals


@pytest.fixture
def with_terms(tmp_path):
    (tmp_path / "ssh").write_text("Host prod\n")
    terms = Terminals(tmp_path / "t.json", socket=f"watson-screen-{os.getpid()}", home=tmp_path, ssh_config=tmp_path / "ssh")
    terms.ssh = "true"
    hub = UiHub(sessions_dir=tmp_path / "sessions", projects_dir=tmp_path / "projects", terminals=terms)
    yield Screen(hub), hub, terms
    terms.shutdown()


def test_the_assistant_opens_a_terminal_and_its_window(with_terms, tmp_path):
    s, hub, terms = with_terms
    text, ok = s.terminal(cwd=str(tmp_path), near="log", side="below")
    id = terms.listing()[0]["id"]
    assert ok and f"term:{id}" in text and f"term:{id}" in panels(stage(hub))
    assert s.panel(f"term:{id}") == f"term:{id}" and s.panel("term:t99") is None
    assert f"term:{id}" in s.now() and "prod" in s.now()
    assert s.close(f"term:{id}")[1] is True and terms.exists(id)  # the window goes, the terminal keeps running


def test_the_assistant_connects_only_to_servers_the_user_already_knows(with_terms):
    s, hub, terms = with_terms
    assert s.terminal(host="prod")[1] is True
    text, ok = s.terminal(host="someone@new.example.com")
    assert ok is False and "prod" in text and len(terms.listing()) == 1
    assert s.terminal(cwd="/nonexistent")[1] is False


def test_without_terminals_the_tool_says_so(tmp_path):
    s, hub = screen(tmp_path)
    assert s.terminal()[1] is False


def test_the_assistant_starts_a_new_session_in_a_terminal_on_the_desk(with_terms, tmp_path):
    s, hub, terms = with_terms
    hub.claude = "true"
    text, ok = s.terminal(cwd=str(tmp_path), claude=True, text="привет")
    made = terms.listing()[0]
    assert ok and made["runs"] == "claude" and f"term:{made['id']}" in panels(stage(hub))
    assert s.terminal(host="prod", claude=True)[1] is False and len(terms.listing()) == 1


def test_the_assistant_writes_a_note_into_a_sessions_dossier_and_reads_the_dossier(tmp_path):
    import asyncio

    from tests.test_sessions import transcript

    s, hub = screen(tmp_path)
    transcript(tmp_path, "catalog-7", "Экспорт готов, осталась выгрузка.")
    hub._local = lambda cwd: {"ports": [{"port": 8000, "proc": "uvicorn", "open": False}], "containers": [], "lan": "", "tailscale": "", "git": {"branch": "main", "dirty": 2}}
    assert s.note("catalog", "Прод-база на db2.") == ("Записал в досье сессии catalog-7.", True)
    assert hub.notes.of("/work/catalog-7", "id-catalog-7")[0]["by"] == "assistant"
    assert s.note("нет такой", "x")[1] is False and s.note("catalog", "  ")[1] is False
    text, ok = asyncio.run(s.dossier("catalog-7"))
    assert ok and "Прод-база на db2." in text and "8000" in text and "main" in text
    assert asyncio.run(s.dossier("нет такой"))[1] is False


def test_the_assistant_sends_a_notification_and_hears_where_it_went(tmp_path):
    import asyncio

    from watson.push import Notifier, Push
    from tests.test_push import ENDPOINT, Phone, Service

    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p")
    assert asyncio.run(Screen(hub).notify("привет")) == ("Уведомлений нет: экран выключен в настройках (ui в config.toml).", False)
    service = Service()
    notifier = Notifier(Push(tmp_path / "push.json", post=service))
    s = Screen(hub, notifier=notifier)
    said, ok = asyncio.run(s.notify("Позвонить в банк."))
    assert not ok and "экран «Домой»" in said and service.posted == []  # nobody subscribed: it says how to fix it
    notifier.push.subscribe("phone", ENDPOINT, *Phone().keys())
    assert asyncio.run(s.notify("  Позвонить   в банк. ", "Напоминание")) == ("Отправил.", True)
    assert len(service.posted) == 1
    assert asyncio.run(s.notify("   ")) == ("Нужен текст уведомления.", False)
    service.status[ENDPOINT] = 500
    assert asyncio.run(s.notify("Ещё раз."))[1] is False


def test_the_show_tool_takes_speech_for_the_button_on_the_tile(tmp_path):
    from watson.board import SHOW_SCHEMA

    assert "speech" in SHOW_SCHEMA["properties"] and "speech" not in SHOW_SCHEMA["required"]
    s, hub = screen(tmp_path)
    assert s.show(id="sum", title="Сводка", kind="text", content="**итог**", speech="Итог хороший.")[1] is True
    assert hub.board.speech("sum") == "Итог хороший."
    assert s.show(id="sum", title="Сводка", kind="text", content="**итог**", speech="")[1] is True
    assert hub.board.speech("sum") == ""  # shown again without it: no button
