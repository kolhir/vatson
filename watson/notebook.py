"""The user's notes: the «Заметки» panel of the screen, and what the assistant reads and writes there on request.

A note is a rich text document as the editor keeps it (ProseMirror JSON), one file per note in ui/notebook/, with
its pictures beside it. Every save names the revision it was made on: a save made on an older one is refused with
the note as it is now, and the page merges the two instead of one window writing over the other.

The assistant works with plain text: the note read back as lines («# », «- », «[ ] »…) and lines written into it
the same way (doc_text and text_blocks)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

MAX_DOC = 4 * 1024 * 1024  # of a note's JSON: a book's worth of text, pictures are files of their own
MAX_IMAGE = 15 * 1024 * 1024
MAX_TITLE = 200
IMAGE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
_MAGIC = ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF8", "gif"))
_ID = re.compile(r"^[a-z0-9]{6,32}$")
_IMAGE_NAME = re.compile(r"^[0-9a-f]{20}\.(png|jpg|gif|webp)$")
_SNIPPET = 140
_MARKS = re.compile(r"^\s*(#{1,6} |[-*] |\[[ x]\] ?|\d+\. |> |\| )")  # how a line is marked, not what it says
EMPTY_DOC = {"type": "doc", "content": [{"type": "paragraph"}]}


class NotebookError(Exception):
    pass


class Conflict(Exception):
    def __init__(self, note: dict) -> None:
        super().__init__("conflict")
        self.note = note


def _now() -> int:
    return int(time.time() * 1000)


# ---- text <-> document ----------------------------------------------------------------------------------------------

def _inline(node: dict) -> str:
    kind = node.get("type")
    if kind == "text":
        return str(node.get("text", ""))
    if kind == "hardBreak":
        return "\n"
    if kind == "image":
        return "[картинка]"
    return "".join(_inline(c) for c in node.get("content") or [] if isinstance(c, dict))


def _lines(node: dict, indent: str = "") -> list[str]:
    kind = node.get("type")
    kids = [c for c in node.get("content") or [] if isinstance(c, dict)]
    if kind == "heading":
        level = node.get("attrs", {}).get("level", 1)
        return [indent + "#" * (level if isinstance(level, int) and 1 <= level <= 6 else 1) + " " + _inline(node)]
    if kind in ("paragraph", None):
        return [indent + _inline(node)]
    if kind == "image":
        return [indent + "[картинка]"]
    if kind == "horizontalRule":
        return [indent + "---"]
    if kind == "codeBlock":
        return [indent + "```", *[indent + line for line in _inline(node).split("\n")], indent + "```"]
    if kind == "blockquote":
        return ["> " + line for c in kids for line in _lines(c, indent)]
    if kind in ("bulletList", "orderedList", "taskList"):
        out: list[str] = []
        start = node.get("attrs", {}).get("start", 1)
        number = start if isinstance(start, int) else 1
        for item in kids:
            if kind == "bulletList":
                mark = "- "
            elif kind == "orderedList":
                mark, number = f"{number}. ", number + 1
            else:
                mark = "[x] " if item.get("attrs", {}).get("checked") else "[ ] "
            inner = [line for c in item.get("content") or [] if isinstance(c, dict) for line in _lines(c, indent + "  ")]
            if inner:
                out.append(indent + mark + inner[0][len(indent) + 2:])
                out += inner[1:]
            else:
                out.append(indent + mark.rstrip())
        return out
    if kind == "table":
        rows = []
        for row in kids:
            cells = [_inline(cell).replace("\n", " ") for cell in row.get("content") or [] if isinstance(cell, dict)]
            rows.append(indent + "| " + " | ".join(cells) + " |")
        return rows
    return [line for c in kids for line in _lines(c, indent)]


def doc_text(doc: object) -> str:
    """The note as plain lines: what search looks through and what the assistant reads."""
    if not isinstance(doc, dict):
        return ""
    lines = [line for c in doc.get("content") or [] if isinstance(c, dict) for line in _lines(c)]
    return "\n".join(lines).strip("\n")


def _para(text: str) -> dict:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]} if text else {"type": "paragraph"}


_BULLET = re.compile(r"^\s*[-*•]\s+(.*)$")
_TASK = re.compile(r"^\s*(?:[-*]\s+)?\[( |x|X)?\]\s*(.*)$")
_ORDERED = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")


def text_blocks(text: str) -> list[dict]:
    """Lines as the assistant writes them, made into blocks of a note: «# » a heading, «- » a list, «[ ] » a task,
    «1. » a numbered list, «> » a quote; anything else a paragraph of its own."""
    blocks: list[dict] = []
    for raw in str(text).replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            continue
        task, bullet, ordered, heading = _TASK.match(line), _BULLET.match(line), _ORDERED.match(line), _HEADING.match(line)
        if task:
            kind, item = "taskList", {"type": "taskItem", "attrs": {"checked": (task.group(1) or "").lower() == "x"},
                                      "content": [_para(task.group(2).strip())]}
        elif bullet:
            kind, item = "bulletList", {"type": "listItem", "content": [_para(bullet.group(1).strip())]}
        elif ordered:
            kind, item = "orderedList", {"type": "listItem", "content": [_para(ordered.group(2).strip())]}
        else:
            kind, item = None, None
        if kind:
            last = blocks[-1] if blocks else None
            if last and last["type"] == kind:
                last["content"].append(item)
            else:
                block = {"type": kind, "content": [item]}
                if kind == "orderedList":
                    block["attrs"] = {"start": int(ordered.group(1))}
                blocks.append(block)
        elif heading:
            blocks.append({"type": "heading", "attrs": {"level": len(heading.group(1))},
                           "content": [{"type": "text", "text": heading.group(2).strip()}]})
        elif line.lstrip().startswith(">"):
            quote = _para(line.lstrip()[1:].strip())
            last = blocks[-1] if blocks else None
            if last and last["type"] == "blockquote":
                last["content"].append(quote)
            else:
                blocks.append({"type": "blockquote", "content": [quote]})
        else:
            blocks.append(_para(line.strip()))
    return blocks


def _empty_block(node: dict) -> bool:
    return node.get("type") == "paragraph" and not node.get("content")


# ---- the notebook ---------------------------------------------------------------------------------------------------

class Notebook:
    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._notes: dict[str, dict] = {}
        self.on_change: Callable[[], None] | None = None
        self.version = 0  # changes with every change of any note: the screens then ask for what they show again
        self.focus: dict | None = None  # {"id", "at"}: the note the assistant asked to bring up on the screen
        self._trashed: dict[str, dict] = {}  # deleted while the assistant runs: restore() takes them from here first
        if root is not None:
            for file in sorted(root.glob("*.json")):
                try:
                    note = json.loads(file.read_text("utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(note, dict) and note.get("id") == file.stem and isinstance(note.get("doc"), dict):
                    note.setdefault("text", doc_text(note["doc"]))
                    self._notes[note["id"]] = note
        self.version = max((n.get("updated", 0) for n in self._notes.values()), default=0)

    # ---- reading ----

    def get(self, id: str) -> dict | None:
        note = self._notes.get(id)
        return dict(note) if note else None

    @staticmethod
    def title_of(note: dict) -> str:
        if note.get("title"):
            return note["title"]
        first = next((line.lstrip("#-[]x0123456789.> ").strip() for line in note.get("text", "").split("\n") if line.strip()), "")
        return first[:80] or "Без названия"

    def _row(self, note: dict, words: list[str]) -> dict:
        text = "\n".join(_MARKS.sub("", line) for line in note.get("text", "").split("\n") if line.strip() not in ("```", "---"))
        snippet = ""
        low = text.lower()
        at = min((low.find(w) for w in words if low.find(w) >= 0), default=-1)
        if at > 40:
            snippet = "…" + text[at - 30:]
        else:
            body = text.split("\n", 1)[1] if not note.get("title") and "\n" in text else text if note.get("title") else ""
            snippet = body
        return {"id": note["id"], "title": self.title_of(note), "named": bool(note.get("title")), "pinned": bool(note.get("pinned")),
                "updated": note.get("updated", 0), "rev": note.get("rev", 0),
                "snippet": " ".join(snippet.split())[:_SNIPPET]}

    def search(self, query: str = "", offset: int = 0, limit: int = 50) -> dict:
        """Pinned first, then the freshest; a query keeps the notes that have every one of its words."""
        words = [w for w in query.lower().split() if w][:8]
        found = [n for n in self._notes.values()
                 if all(w in (n.get("title", "") + "\n" + n.get("text", "")).lower() for w in words)]
        found.sort(key=lambda n: (not n.get("pinned"), -n.get("updated", 0)))
        offset, limit = max(0, offset), max(1, min(200, limit))
        return {"items": [self._row(n, words) for n in found[offset:offset + limit]], "total": len(found),
                "version": self.version}

    def find(self, said: str) -> tuple[dict | None, list[dict]]:
        """A note from how the assistant named it: its id, its title (whole or a part), or words in its text.
        -> (the note, []) when it is one; (None, the candidates) when there are several or none."""
        said = " ".join(str(said or "").split())
        if said in self._notes:
            return self.get(said), []
        low = said.lower().strip("«»\"'")
        if not low:
            return None, []
        titled = [n for n in self._notes.values() if self.title_of(n).lower() == low]
        if len(titled) != 1:
            titled = [n for n in self._notes.values() if low in self.title_of(n).lower()]
        if len(titled) == 1:
            return self.get(titled[0]["id"]), []
        if titled:
            return None, [self._row(n, []) for n in sorted(titled, key=lambda n: -n.get("updated", 0))[:8]]
        rows = self.search(low, limit=8)["items"]
        if len(rows) == 1:
            return self.get(rows[0]["id"]), []
        return None, rows

    # ---- writing ----

    def _save(self, note: dict) -> None:
        note["text"] = doc_text(note["doc"])
        self._notes[note["id"]] = note
        if self._root is not None:
            self._root.mkdir(parents=True, exist_ok=True)
            tmp = self._root / f".{note['id']}.tmp"
            tmp.write_text(json.dumps(note, ensure_ascii=False), "utf-8")
            os.replace(tmp, self._root / f"{note['id']}.json")
        self._changed()

    def _changed(self) -> None:
        self.version = max(self.version + 1, _now())
        if self.on_change:
            self.on_change()

    @staticmethod
    def _check_doc(doc: object) -> dict:
        if not isinstance(doc, dict) or doc.get("type") != "doc" or not isinstance(doc.get("content", []), list):
            raise NotebookError("Это не документ заметки.")
        if len(json.dumps(doc, ensure_ascii=False)) > MAX_DOC:
            raise NotebookError("Заметка слишком большая: раздели её на несколько.")
        return doc

    def create(self, title: str = "", doc: object = None, text: str = "") -> dict:
        if doc is None:
            blocks = text_blocks(text)
            doc = {"type": "doc", "content": blocks or [{"type": "paragraph"}]}
        at = _now()
        note = {"id": secrets.token_hex(6), "title": " ".join(str(title).split())[:MAX_TITLE], "doc": self._check_doc(doc),
                "pinned": False, "created": at, "updated": at, "rev": 1}
        self._save(note)
        return self.get(note["id"])

    def save(self, id: str, base: int, doc: object, title: str | None = None) -> dict:
        """Raises Conflict (with the note as it is) when the note has moved on since revision `base`."""
        note = self._notes.get(id)
        if note is None:
            raise NotebookError("Такой заметки нет: её удалили.")
        doc = self._check_doc(doc)
        if base != note["rev"]:
            raise Conflict(self.get(id))
        changed = dict(note, doc=doc, rev=note["rev"] + 1, updated=_now())
        if title is not None:
            changed["title"] = " ".join(str(title).split())[:MAX_TITLE]
        self._save(changed)
        return self.get(id)

    def rename(self, id: str, title: str) -> dict:
        note = self._notes.get(id)
        if note is None:
            raise NotebookError("Такой заметки нет.")
        self._save(dict(note, title=" ".join(str(title).split())[:MAX_TITLE], rev=note["rev"] + 1, updated=_now()))
        return self.get(id)

    def pin(self, id: str, pinned: bool) -> dict:
        note = self._notes.get(id)
        if note is None:
            raise NotebookError("Такой заметки нет.")
        self._save(dict(note, pinned=bool(pinned), rev=note["rev"] + 1))  # pinning is not an edit: the date stays
        return self.get(id)

    def append(self, id: str, text: str) -> dict:
        note = self._notes.get(id)
        if note is None:
            raise NotebookError("Такой заметки нет.")
        blocks = text_blocks(text)
        if not blocks:
            raise NotebookError("Дописывать нечего: текст пустой.")
        content = list(note["doc"].get("content") or [])
        while content and _empty_block(content[-1]):
            content.pop()
        doc = dict(note["doc"], content=content + blocks)
        self._save(dict(note, doc=self._check_doc(doc), rev=note["rev"] + 1, updated=_now()))
        return self.get(id)

    def delete(self, id: str) -> bool:
        """Into the trash beside the notes: restore() brings it back."""
        note = self._notes.pop(id, None)
        if note is None:
            return False
        if self._root is not None:
            trash = self._root / "trash"
            trash.mkdir(parents=True, exist_ok=True)
            file = self._root / f"{id}.json"
            if file.exists():
                os.replace(file, trash / f"{id}.json")
        self._trashed[id] = note
        self._changed()
        return True

    def restore(self, id: str) -> dict | None:
        note = self._trashed.pop(id, None)
        if note is None and self._root is not None and _ID.match(id or ""):
            try:
                note = json.loads((self._root / "trash" / f"{id}.json").read_text("utf-8"))
            except (OSError, ValueError):
                note = None
        if not isinstance(note, dict) or id in self._notes:
            return None
        self._save(dict(note, rev=note.get("rev", 0) + 1))
        if self._root is not None:
            (self._root / "trash" / f"{id}.json").unlink(missing_ok=True)
        return self.get(id)

    def bring_up(self, id: str) -> None:
        self.focus = {"id": id, "at": _now()}
        self._changed()

    # ---- pictures ----

    def save_image(self, data: bytes) -> str:
        """-> the picture's file name. Only pictures a browser shows as such: nothing that could run a script."""
        if not data:
            raise NotebookError("Пустой файл.")
        if len(data) > MAX_IMAGE:
            raise NotebookError(f"Картинка больше {MAX_IMAGE // (1024 * 1024)} МБ.")
        ext = next((e for magic, e in _MAGIC if data.startswith(magic)), None)
        if ext is None and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            ext = "webp"
        if ext is None:
            raise NotebookError("Это не картинка (подходят PNG, JPEG, GIF, WebP).")
        name = f"{hashlib.sha256(data).hexdigest()[:20]}.{ext}"
        if self._root is not None:
            folder = self._root / "images"
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / name).exists():
                (folder / name).write_bytes(data)
        return name

    def image(self, name: str) -> Path | None:
        if self._root is None or not _IMAGE_NAME.match(name or ""):
            return None
        file = self._root / "images" / name
        return file if file.is_file() else None
