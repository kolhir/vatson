import struct

import pytest
from starlette.testclient import TestClient

from watson.config import Config
from watson.loop import State, VoiceLoop
from watson.notebook import Conflict, Notebook, NotebookError, doc_text, text_blocks
from watson.screen import Screen
from watson.ui import UiHub
from watson.web import build_app
from tests.fakes import FakeBrain, FakeMic, FakePlayer, FakeSpeaker, FakeTranscriber, FakeVad, FakeWake
from tests.test_web import FakeLoop

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def para(text):
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def doc(*blocks):
    return {"type": "doc", "content": list(blocks)}


# ---- text <-> document ----

def test_lines_the_assistant_writes_become_blocks_and_read_back_the_same():
    text = "# Покупки\n- молоко\n- хлеб\n[] позвонить маме\n[x] оплатить свет\n1. раз\n2. два\n> цитата\nпросто абзац"
    blocks = text_blocks(text)
    assert [b["type"] for b in blocks] == ["heading", "bulletList", "taskList", "orderedList", "blockquote", "paragraph"]
    assert len(blocks[1]["content"]) == 2 and blocks[2]["content"][1]["attrs"]["checked"] is True
    assert doc_text(doc(*blocks)) == ("# Покупки\n- молоко\n- хлеб\n[ ] позвонить маме\n[x] оплатить свет\n1. раз\n2. два\n"
                                      "> цитата\nпросто абзац")


def test_a_table_code_and_a_picture_are_read_as_text():
    table = {"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableHeader", "content": [para("Кто")]}, {"type": "tableCell", "content": [para("Что")]}]}]}
    code = {"type": "codeBlock", "content": [{"type": "text", "text": "x = 1"}]}
    assert doc_text(doc(table, code, {"type": "image", "attrs": {"src": "/a.png"}})) == "| Кто | Что |\n```\nx = 1\n```\n[картинка]"


# ---- the notebook ----

def test_notes_are_kept_on_disk_found_and_pinned_first(tmp_path):
    book = Notebook(tmp_path)
    a = book.create("Покупки", text="- молоко")
    b = book.create("", text="Идея для статьи про Дзен")
    book.pin(a["id"], True)
    again = Notebook(tmp_path)
    rows = again.search()["items"]
    assert [r["id"] for r in rows] == [a["id"], b["id"]] and rows[0]["pinned"]
    assert rows[1]["title"] == "Идея для статьи про Дзен"  # no title: the first line stands for it
    assert [r["id"] for r in again.search("дзен статьи")["items"]] == [b["id"]]
    assert again.search("нет такого")["total"] == 0


def test_a_save_on_an_old_revision_is_refused_with_the_note_as_it_is(tmp_path):
    book = Notebook(tmp_path)
    note = book.create("План")
    saved = book.save(note["id"], note["rev"], doc(para("первое")))
    with pytest.raises(Conflict) as stale:
        book.save(note["id"], note["rev"], doc(para("второе")))
    assert stale.value.note["rev"] == saved["rev"] and stale.value.note["text"] == "первое"
    with pytest.raises(NotebookError):
        book.save(note["id"], saved["rev"], {"type": "nonsense"})


def test_append_adds_to_the_end_and_moves_the_revision(tmp_path):
    book = Notebook(tmp_path)
    note = book.create("Дела", text="[ ] первое")
    after = book.append(note["id"], "[ ] второе")
    assert after["rev"] == note["rev"] + 1
    assert after["text"] == "[ ] первое\n[ ] второе"
    with pytest.raises(NotebookError):
        book.append(note["id"], "   ")


def test_a_deleted_note_comes_back(tmp_path):
    book = Notebook(tmp_path)
    note = book.create("Временная", text="текст")
    assert book.delete(note["id"]) and book.get(note["id"]) is None
    assert not (tmp_path / f"{note['id']}.json").exists()
    assert Notebook(tmp_path).restore(note["id"])["text"] == "текст"  # from the trash on disk, after a restart too


def test_only_pictures_are_taken(tmp_path):
    book = Notebook(tmp_path)
    name = book.save_image(PNG)
    assert name.endswith(".png") and book.image(name).read_bytes() == PNG
    for bad in (b"<svg onload=alert(1)>", b"#!/bin/sh"):
        with pytest.raises(NotebookError):
            book.save_image(bad)
    assert book.image("../../etc/passwd") is None


# ---- the assistant's tools ----

def test_the_assistant_writes_reads_and_appends_by_name(tmp_path):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p", notebook=Notebook(tmp_path / "nb"))
    screen = Screen(hub)
    said, ok = screen.notes_create("Список покупок", "- молоко")
    assert ok and "Список покупок" in said
    assert not screen.notes_create("список покупок")[1]  # the same name twice: told to append instead
    assert screen.notes_append("покупок", "- хлеб")[1]
    said, ok = screen.notes_read("Список покупок")
    assert ok and "- молоко\n- хлеб" in said
    said, ok = screen.notes_append("нет такой", "x")
    assert not ok and "нет" in said
    screen.notes_create("Список дел")
    said, ok = screen.notes_read("список")
    assert not ok and "несколько" in said
    said, ok = screen.notes_open("Список дел")
    assert ok and hub.snapshot()["notebook"]["focus"]["id"] and "notes" in str(hub.snapshot()["desk"]["stage"])


# ---- the page's side ----

def client(tmp_path, hear=None):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p", notebook=Notebook(tmp_path / "nb"))
    loop = FakeLoop()
    loop.deaf_for = []
    loop.deafen = loop.deaf_for.append
    return TestClient(build_app(hub, loop, dictate=hear)), hub, loop


def test_the_page_creates_saves_and_lists_notes(tmp_path):
    c, hub, _ = client(tmp_path)
    v = hub.snapshot()["notebook"]["v"]
    note = c.post("/api/notes/new", json={"title": "Черновик"}).json()["note"]
    got = c.post("/api/notes/save", json={"id": note["id"], "base": note["rev"], "doc": doc(para("привет"))}).json()
    assert got["ok"] and got["note"]["rev"] == note["rev"] + 1
    stale = c.post("/api/notes/save", json={"id": note["id"], "base": note["rev"], "doc": doc(para("моё"))})
    assert stale.status_code == 409 and stale.json()["note"]["text"] == "привет"
    assert hub.snapshot()["notebook"]["v"] != v  # the screens learn that something changed
    assert c.get("/api/notes?q=привет").json()["items"][0]["id"] == note["id"]
    assert c.get(f"/api/notes/{note['id']}").json()["title"] == "Черновик"
    assert c.post("/api/notes/save", data="{}", headers={"content-type": "text/plain"}).status_code == 400


def test_pictures_come_only_from_the_page_itself(tmp_path):
    c, _, _ = client(tmp_path)
    assert c.post("/api/notes/image", content=PNG).status_code == 400  # no header a plain form could not set
    got = c.post("/api/notes/image", content=PNG, headers={"x-watson-upload": "1"}).json()
    image = c.get(got["url"])
    assert image.status_code == 200 and image.headers["content-type"] == "image/png" and image.content == PNG
    assert c.post("/api/notes/image", content=b"<html>", headers={"x-watson-upload": "1"}).status_code == 400


def test_dictation_is_heard_but_not_said_to_the_assistant(tmp_path):
    heard = []
    c, _, loop = client(tmp_path, hear=lambda sound: heard.append(len(sound)) or "Купить молоко, хлеб.")
    sound = struct.pack("<16000h", *([1000] * 16000))
    got = c.post("/api/notes/dictate", content=sound, headers={"x-watson-upload": "1"}).json()
    assert got == {"ok": True, "text": "Купить молоко, хлеб."} and heard == [16000]
    assert loop.said == []
    assert c.post("/api/notes/dictating", json={"on": True}).json()["ok"] and loop.deaf_for[-1] > 0
    c.post("/api/notes/dictating", json={"on": False})
    assert loop.deaf_for[-1] == 0


# ---- the house does not listen while a note is dictated ----

async def test_while_dictating_the_name_is_not_answered_and_follow_up_ends():
    parts = dict(mic=None, wake=FakeWake(), vad=FakeVad(), stt=FakeTranscriber(["привет"]), speaker=FakeSpeaker(),
                 player=FakePlayer(), brain=FakeBrain([["Как дела?"]]))
    loop = VoiceLoop(Config(), log=lambda kind, text: None, **{**parts, "mic": None})
    loop._mic = FakeMic([("do", lambda: loop.deafen(60)), ("wake",), ("speech", 5), ("silence", 20)])
    await loop.run()
    assert loop.state is State.IDLE and parts["brain"].asked == []
    loop.deafen(0)
    loop._mic = FakeMic([("wake",), ("speech", 5), ("silence", 13), ("wait", lambda: loop.state is State.FOLLOW_UP),
                         ("do", lambda: loop.deafen(60)), ("silence", 2)])
    await loop.run()
    assert parts["brain"].asked == ["привет"] and loop.state is State.IDLE
