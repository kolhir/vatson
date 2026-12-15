"""The board: what the assistant itself has put on the screen. Text, code, a table, a chart, a picture or a
free-form HTML page, each a tile with an id. The newest comes first; the board is kept in a file and survives
a restart. watson/screen.py gives the brain the tools to fill it."""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from watson.projects import project_named

KINDS = ("text", "code", "table", "chart", "image", "html", "file")
_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
_MAX_CHARS = 400_000
_MAX_IMAGE_BYTES = 30_000_000
_MAX_FILE_BYTES = 500_000_000
_META = ("id", "title", "kind", "span", "height", "version", "pinned")
_OPTIONAL = ("project", "at")  # the project's desk it was shown on, when it was shown (ms)
_MAX_SPEECH = 2000  # what is read aloud: a retelling of a few sentences, not the tile itself


class BoardError(ValueError):
    """The tile cannot be shown; the message tells the assistant why."""


def _table(content: str) -> dict:
    try:
        data = json.loads(content)
        columns, rows = data["columns"], data["rows"]
    except (ValueError, TypeError, KeyError):
        raise BoardError('таблица — это JSON вида {"columns": ["имя", …], "rows": [["a", 1], …]}') from None
    if not isinstance(columns, list) or not isinstance(rows, list) or not all(isinstance(r, list) for r in rows):
        raise BoardError("в таблице columns — список названий, rows — список строк, каждая строка — список")
    return {"columns": [str(c) for c in columns], "rows": rows}


def _chart(content: str) -> dict:
    hint = 'график — это JSON вида {"type": "line" или "bar", "labels": […], "series": [{"name": "…", "values": […]}]}'
    try:
        data = json.loads(content)
        labels, series = data["labels"], data["series"]
        clean = [{"name": str(s.get("name", "")), "values": s["values"]} for s in series]
    except (ValueError, TypeError, KeyError, AttributeError):
        raise BoardError(hint) from None
    if not isinstance(labels, list) or not labels or not clean:
        raise BoardError(hint)
    for s in clean:
        if not isinstance(s["values"], list) or len(s["values"]) != len(labels) or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in s["values"]):
            raise BoardError("в каждой серии values — числа, столько же, сколько labels")
    return {"type": "bar" if data.get("type") == "bar" else "line", "labels": [str(x) for x in labels],
            "series": clean, "unit": str(data.get("unit", ""))}


class Board:
    def __init__(self, path: Path | None = None, limit: int = 12) -> None:
        self._path, self._limit = path, limit
        self._tiles: list[dict] = []
        self._version = 0
        self.on_change: Callable[[], None] | None = None
        self.on_shown: Callable[[str], None] | None = None  # a tile was put up or replaced
        if path is not None:
            try:
                data = json.loads(path.read_text("utf-8"))
                tiles = [{"pinned": False, **t} for t in data["tiles"] if isinstance(t, dict)]
                self._tiles = [t for t in tiles if all(k in t for k in _META)]
                self._version = int(data["version"])
                undated = [t for t in self._tiles if "at" not in t]
                for t in undated:  # shown before tiles kept a time: they count from now, once
                    t["at"] = int(time.time() * 1000)
                if undated:
                    self._changed()
            except (OSError, ValueError, TypeError, KeyError):
                pass

    def show(self, id: str, title: str, kind: str, content: str = "", path: str = "", span: int = 6,
             height: int = 0, lang: str = "", pin: bool = False, speech: str = "", project: str = "") -> dict:
        """pin: a tile that stays until it is closed; the rest are pushed out by newer ones past the limit.
        speech: what the button on the tile reads aloud, written by the assistant to be heard; without it the tile has
        no such button (markdown, tables and charts are not read out as they are). project: the desk of which project
        the tile goes on (its title or folder); without it, the desk in front."""
        if not isinstance(id, str) or not _ID.fullmatch(id):
            raise BoardError("id — короткое имя латиницей: строчные буквы, цифры, дефис")
        if kind not in KINDS:
            raise BoardError(f"kind — одно из: {', '.join(KINDS)}")
        tile: dict[str, Any] = {"id": id, "title": str(title)[:120], "kind": kind,
                                "span": min(12, max(3, int(span or 6))),
                                "height": min(1200, max(160, int(height))) if height else 0, "pinned": bool(pin)}
        speech = " ".join(str(speech or "").split())
        if len(speech) > _MAX_SPEECH:
            raise BoardError(f"speech — пересказ в несколько предложений, не длиннее {_MAX_SPEECH} знаков")
        if speech:
            tile["speech"] = speech
        project = project_named(project)[:60]
        if project:
            tile["project"] = project
        tile["at"] = int(time.time() * 1000)
        if kind == "image":
            file = Path(path).expanduser()
            if file.suffix.lower() not in _IMAGES:
                raise BoardError("картинка задаётся полем path: файл png, jpg, gif, webp или svg")
            if not file.is_file() or file.stat().st_size > _MAX_IMAGE_BYTES:
                raise BoardError(f"не вижу файла картинки или он слишком большой: {file}")
            tile["path"] = str(file.resolve())
        elif kind == "file":  # any file, to open or save on the device that looks at the board (a phone above all)
            file = Path(path).expanduser()
            if not path or not file.is_file():
                raise BoardError(f"файл задаётся полем path, и он должен быть на диске: {path or 'path пустой'}")
            if file.stat().st_size > _MAX_FILE_BYTES:
                raise BoardError("файл больше 500 МБ: так не отправить")
            tile.update(path=str(file.resolve()), name=file.name, size=file.stat().st_size, image=file.suffix.lower() in _IMAGES)
        else:
            if path and not content:
                try:
                    content = Path(path).expanduser().read_text("utf-8")
                except (OSError, UnicodeDecodeError) as e:
                    raise BoardError(f"не смог прочитать файл {path}: {e}") from None
            if not content.strip():
                raise BoardError("нечего показывать: нужен content или path")
            if len(content) > _MAX_CHARS:
                raise BoardError("слишком много для одной плитки, покажи самое важное")
            if kind == "table":
                tile["data"] = _table(content)
            elif kind == "chart":
                tile["data"] = _chart(content)
            else:
                tile["content"] = content
                if kind == "code":
                    tile["lang"] = str(lang)[:20]
        self._version += 1
        tile["version"] = self._version
        tiles, loose = [], 0
        for t in [tile] + [t for t in self._tiles if t["id"] != id]:
            loose += not t["pinned"]
            if t["pinned"] or loose <= self._limit:
                tiles.append(t)
        self._tiles = tiles
        self._changed()
        if self.on_shown is not None:
            self.on_shown(id)
        return tile

    def hide(self, id: str) -> bool:
        kept = [t for t in self._tiles if t["id"] != id]
        if len(kept) == len(self._tiles):
            return False
        self._tiles = kept
        self._changed()
        return True

    def clear(self) -> None:
        if self._tiles:
            self._tiles = []
            self._changed()

    def listing(self) -> list[dict]:
        return [{**{k: t[k] for k in _META}, **{k: t[k] for k in _OPTIONAL if k in t}} for t in self._tiles]

    def get(self, id: str) -> dict | None:
        for t in self._tiles:
            if t["id"] == id:
                return {k: v for k, v in t.items() if k != "path"}
        return None

    def speech(self, id: str) -> str:
        """What the tile's button reads aloud; "" when there is no such tile or it has nothing to be read."""
        for t in self._tiles:
            if t["id"] == id:
                return str(t.get("speech") or "")
        return ""

    def file(self, id: str) -> Path | None:
        for t in self._tiles:
            if t["id"] == id and "path" in t:
                return Path(t["path"])
        return None

    def _changed(self) -> None:
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"version": self._version, "tiles": self._tiles}, ensure_ascii=False), "utf-8")
            except OSError:
                pass
        if self.on_change is not None:
            self.on_change()


def adopt_notes(layout_path: Path, board: Board) -> int:
    """Once: the notes of the old tile layout (ui/layout.json) become pinned tiles of the board."""
    marker = layout_path.with_name(".layout-adopted")
    if marker.exists():
        return 0
    count = 0
    try:
        tiles = json.loads(layout_path.read_text("utf-8")).get("tiles", [])
        for i, tile in enumerate(t for t in tiles if isinstance(t, dict) and t.get("type") == "note" and t.get("text")):
            board.show(f"note-{i + 1}", str(tile.get("title") or "Заметка"), "text", str(tile["text"]), pin=True)
            count += 1
    except (OSError, ValueError, AttributeError, BoardError):
        pass
    try:
        marker.write_text("notes moved to the board\n", "utf-8")
    except OSError:
        pass
    return count


SHOW_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "Короткое имя плитки латиницей (plan, crm-errors). Тот же id заменяет плитку."},
        "title": {"type": "string", "description": "Заголовок по-русски, пара слов."},
        "kind": {"type": "string", "enum": list(KINDS)},
        "content": {"type": "string", "description": "text: markdown. code: текст кода или diff. table и chart: JSON. html: страница целиком."},
        "path": {"type": "string", "description": "Вместо content: файл на диске. Для image и file обязателен."},
        "lang": {"type": "string", "description": "Для code: язык или diff."},
        "span": {"type": "integer", "description": "Ширина в колонках из 12, от 3 до 12. Обычно 6."},
        "height": {"type": "integer", "description": "Высота в пикселях для html, если 420 не подходит."},
        "pin": {"type": "boolean", "description": "true — постоянная плитка (заметка, памятка): не вытесняется новыми."},
        "speech": {"type": "string", "description": "Что прочитать вслух кнопкой «Озвучить» на плитке: пересказ главного "
                   "разговорным языком, 3–6 предложений, цифры словами, без markdown. Без него кнопки нет."},
        "project": {"type": "string", "description": "На стол какого проекта: название стола или "
                    "имя папки проекта. Стол создастся сам. Без поля — на текущий стол."},
    },
    "required": ["id", "title", "kind"],
}
