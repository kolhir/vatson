import json

import pytest

from watson.board import Board, BoardError


def board(tmp_path, **kw):
    return Board(tmp_path / "board.json", **kw)


def test_a_shown_tile_is_listed_and_can_be_read(tmp_path):
    b = board(tmp_path)
    b.show("plan", "План на день", "text", "# Утро\n- кофе")
    listed = b.listing()
    assert listed[0].pop("at") > 0  # when it was shown: tidying takes old tiles off the desks
    assert listed == [{"id": "plan", "title": "План на день", "kind": "text", "span": 6, "height": 0, "version": 1, "pinned": False}]
    assert b.get("plan")["content"] == "# Утро\n- кофе"


def test_showing_the_same_id_again_replaces_it_and_moves_it_first(tmp_path):
    b = board(tmp_path)
    b.show("a", "А", "text", "раз")
    b.show("b", "Б", "text", "два")
    b.show("a", "А", "text", "три", span=12)
    assert [(t["id"], t["version"], t["span"]) for t in b.listing()] == [("a", 3, 12), ("b", 2, 6)]
    assert b.get("a")["content"] == "три"


def test_hiding_one_or_all(tmp_path):
    b = board(tmp_path)
    for i in "abc":
        b.show(i, i, "text", i)
    assert b.hide("b") is True and b.hide("b") is False
    assert [t["id"] for t in b.listing()] == ["c", "a"]
    b.clear()
    assert b.listing() == []


def test_only_the_newest_tiles_are_kept(tmp_path):
    b = board(tmp_path, limit=2)
    for i in "abc":
        b.show(i, i, "text", i)
    assert [t["id"] for t in b.listing()] == ["c", "b"]


def test_the_board_survives_a_restart(tmp_path):
    board(tmp_path).show("a", "А", "code", "x = 1", lang="python")
    again = board(tmp_path)
    assert again.get("a")["content"] == "x = 1" and again.get("a")["lang"] == "python"
    again.show("b", "Б", "text", "y")
    assert again.get("b")["version"] > again.get("a")["version"]


def test_a_broken_file_is_an_empty_board(tmp_path):
    (tmp_path / "board.json").write_text("{не json")
    assert board(tmp_path).listing() == []


def test_changes_are_announced(tmp_path):
    calls = []
    b = board(tmp_path)
    b.on_change = lambda: calls.append(1)
    b.show("a", "А", "text", "x")
    b.hide("a")
    b.hide("a")
    assert len(calls) == 2


@pytest.mark.parametrize("kw", [
    dict(id="Плохой id", title="t", kind="text", content="x"),
    dict(id="a", title="t", kind="video", content="x"),
    dict(id="a", title="t", kind="text", content=""),
    dict(id="a", title="t", kind="table", content="не json"),
    dict(id="a", title="t", kind="table", content=json.dumps({"columns": ["a"], "rows": [1]})),
    dict(id="a", title="t", kind="chart", content=json.dumps({"labels": ["a"], "series": [{"name": "s", "values": ["x"]}]})),
    dict(id="a", title="t", kind="chart", content=json.dumps({"labels": ["a", "b"], "series": [{"name": "s", "values": [1]}]})),
    dict(id="a", title="t", kind="text", content="x" * 400_001),
])
def test_what_cannot_be_shown_is_refused_with_a_reason(tmp_path, kw):
    b = board(tmp_path)
    with pytest.raises(BoardError):
        b.show(**kw)
    assert b.listing() == []


def test_a_table_and_a_chart_are_kept_as_data(tmp_path):
    b = board(tmp_path)
    b.show("t", "Т", "table", json.dumps({"columns": ["имя", "шт"], "rows": [["a", 1], ["b", 2]]}))
    b.show("c", "Г", "chart", json.dumps({"type": "bar", "labels": ["пн", "вт"], "series": [{"name": "заявки", "values": [3, 5.5]}]}))
    assert b.get("t")["data"]["rows"] == [["a", 1], ["b", 2]]
    assert b.get("c")["data"]["type"] == "bar"


def test_text_can_come_from_a_file(tmp_path):
    (tmp_path / "page.html").write_text("<b>привет</b>")
    b = board(tmp_path)
    b.show("p", "Страница", "html", path=str(tmp_path / "page.html"), height=500)
    assert b.get("p")["content"] == "<b>привет</b>" and b.listing()[0]["height"] == 500


def test_an_image_is_a_file_that_must_be_a_picture(tmp_path):
    (tmp_path / "shot.png").write_bytes(b"\x89PNG")
    (tmp_path / "secret.txt").write_text("x")
    b = board(tmp_path)
    b.show("i", "Снимок", "image", path=str(tmp_path / "shot.png"))
    assert b.file("i") == tmp_path / "shot.png" and "content" not in b.get("i")
    with pytest.raises(BoardError):
        b.show("j", "Нет", "image", path=str(tmp_path / "secret.txt"))
    with pytest.raises(BoardError):
        b.show("k", "Нет", "image", path=str(tmp_path / "missing.png"))
    assert b.file("nope") is None


def test_pinned_tiles_are_not_pushed_out_by_newer_ones(tmp_path):
    b = board(tmp_path, limit=2)
    b.show("memo", "Памятка", "text", "важное", pin=True)
    for i in "abc":
        b.show(i, i, "text", i)
    assert [t["id"] for t in b.listing()] == ["c", "b", "memo"] and b.listing()[-1]["pinned"] is True


def test_every_show_is_announced_by_id(tmp_path):
    shown = []
    b = board(tmp_path)
    b.on_shown = shown.append
    b.show("a", "А", "text", "x")
    b.show("a", "А", "text", "y")
    assert shown == ["a", "a"]


def test_notes_of_the_old_layout_become_pinned_tiles_once(tmp_path):
    from watson.board import adopt_notes

    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps({"tiles": [{"type": "sessions", "span": 5}, {"type": "note", "title": "Календарь", "text": "сделать"}]}))
    b = board(tmp_path)
    assert adopt_notes(layout, b) == 1 and adopt_notes(layout, b) == 0
    assert b.get("note-1")["content"] == "сделать" and b.listing()[0]["pinned"] is True and b.listing()[0]["title"] == "Календарь"
    assert adopt_notes(tmp_path / "missing.json", board(tmp_path / "other")) == 0


def test_a_file_tile_names_a_file_on_disk(tmp_path):
    from watson.board import Board, BoardError
    board = Board()
    with pytest.raises(BoardError):
        board.show("f", "Файл", "file")
    with pytest.raises(BoardError):
        board.show("f", "Файл", "file", path=str(tmp_path / "missing.zip"))
    (tmp_path / "a.zip").write_bytes(b"PK")
    tile = board.show("f", "Архив", "file", path=str(tmp_path / "a.zip"))
    assert tile["name"] == "a.zip" and tile["size"] == 2 and tile["image"] is False
    assert board.file("f") == (tmp_path / "a.zip").resolve() and "path" not in board.get("f")


def test_a_tile_keeps_the_speech_written_for_it_in_one_line_and_says_when_it_has_none(tmp_path):
    b = board(tmp_path)
    b.show("sales", "Продажи", "chart", '{"labels": ["май"], "series": [{"name": "шт", "values": [340]}]}',
           speech="  В мае  триста сорок.\n\nРост   на десять процентов. ")
    b.show("plan", "План", "text", "# Утро")
    assert b.get("sales")["speech"] == "В мае триста сорок. Рост на десять процентов."
    assert b.speech("sales") == "В мае триста сорок. Рост на десять процентов."
    assert "speech" not in b.get("plan") and b.speech("plan") == "" and b.speech("nope") == ""
    assert "speech" not in b.listing()[0]  # the listing stays short: what the button reads is fetched with the tile
    assert Board(tmp_path / "board.json").speech("sales") == "В мае триста сорок. Рост на десять процентов."


def test_speech_that_is_a_whole_article_is_refused(tmp_path):
    with pytest.raises(BoardError, match="speech"):
        board(tmp_path).show("x", "X", "text", "x", speech="слово " * 500)
