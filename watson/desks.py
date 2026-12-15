"""Desks: how the workspace is arranged. A desk is a tree of the stage: a split (row or column, with sizes in
percent) of further nodes, or a group of tabs holding panel ids. Panels are things that exist elsewhere — the
overview, the conversation, the log, a session, something the assistant has shown, a terminal — and a desk only
says where they sit. The tree is written for both the page (which turns it into windows and hands back what the
user dragged) and the assistant (which asks to open, move and close panels by name)."""
from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path

SIDES = {"right": ("row", 1), "left": ("row", 0), "below": ("col", 1), "above": ("col", 0)}
_START = {"split": "row", "sizes": [64, 36], "children": [
    {"tabs": ["home"], "active": "home"},
    {"split": "col", "sizes": [58, 42], "children": [{"tabs": ["talk"], "active": "talk"}, {"tabs": ["log"], "active": "log"}]}]}
_EMPTY = {"tabs": ["home"], "active": "home"}


def normalize(node: object, exists: Callable[[str], bool], _seen: set | None = None) -> dict | None:
    """The same tree made valid: unknown and repeated panels dropped, empty groups and one-child splits removed,
    nested splits of one direction merged, sizes summing to 100. None when nothing is left."""
    seen = set() if _seen is None else _seen
    if not isinstance(node, dict):
        return None
    if isinstance(node.get("tabs"), list):
        ids = []
        for panel in node["tabs"]:
            if isinstance(panel, str) and panel not in seen and exists(panel):
                seen.add(panel)
                ids.append(panel)
        if not ids:
            return None
        return {"tabs": ids, "active": node.get("active") if node.get("active") in ids else ids[0]}
    if node.get("split") not in ("row", "col") or not isinstance(node.get("children"), list):
        return None
    given = node.get("sizes") if isinstance(node.get("sizes"), list) else []
    children, sizes = [], []
    for i, raw in enumerate(node["children"]):
        child = normalize(raw, exists, seen)
        if child is None:
            continue
        size = given[i] if i < len(given) and isinstance(given[i], (int, float)) and not isinstance(given[i], bool) \
            and given[i] > 0 else None
        if child.get("split") == node["split"]:  # a row in a row is one row
            share = size if size is not None else 100 / max(1, len(node["children"]))
            children += child["children"]
            sizes += [share * s / 100 for s in child["sizes"]]
        else:
            children.append(child)
            sizes.append(size)
    if not children:
        return None
    if len(children) == 1:
        return children[0]
    if any(s is None for s in sizes):
        sizes = [1.0] * len(children)
    total = sum(sizes)
    return {"split": node["split"], "sizes": [round(100 * s / total, 2) for s in sizes], "children": children}


def panels(node: dict | None) -> list[str]:
    if not node:
        return []
    if "tabs" in node:
        return list(node["tabs"])
    return [panel for child in node["children"] for panel in panels(child)]


def _groups(node: dict | None) -> list[dict]:
    if not node:
        return []
    return [node] if "tabs" in node else [g for child in node["children"] for g in _groups(child)]


def _home_group(root: dict, panel: str) -> dict:
    """Where a panel goes when nobody said where: beside its own kind, else where the overview is, else first."""
    groups = _groups(root)
    kind = panel.split(":", 1)[0]
    for group in groups:
        if ":" in panel and any(p.split(":", 1)[0] == kind for p in group["tabs"]):
            return group
    return next((g for g in groups if "home" in g["tabs"]), groups[0])


def close_panel(root: dict | None, panel: str) -> dict | None:
    return normalize(root, lambda p: p != panel)


def open_panel(root: dict | None, panel: str, near: str | None = None, side: str = "tab") -> dict:
    """Open a panel, or bring it forward, or (with `near`) move it: into the tabs of `near` or to a side of it."""
    root = normalize(copy.deepcopy(root), lambda p: True)
    target = near if near and near != panel and near in panels(root) else None
    if panel in panels(root):
        if target is None:
            group = next(g for g in _groups(root) if panel in g["tabs"])
            group["active"] = panel
            return root
        root = close_panel(root, panel)
    if root is None:
        return {"tabs": [panel], "active": panel}
    group = next(g for g in _groups(root) if target in g["tabs"]) if target else _home_group(root, panel)
    if target is None or side not in SIDES:
        group["tabs"].append(panel)
        group["active"] = panel
        return root
    direction, after = SIDES[side]
    old = dict(group)
    fresh = {"tabs": [panel], "active": panel}
    group.clear()
    group.update({"split": direction, "sizes": [50, 50], "children": [old, fresh] if after else [fresh, old]})
    return normalize(root, lambda p: True)


class Desks:
    def __init__(self, path: Path | None = None, exists: Callable[[str], bool] | None = None) -> None:
        self._path = path
        self.exists: Callable[[str], bool] = exists or (lambda panel: True)
        self.on_change: Callable[[], None] | None = None
        # Where a panel belongs when nobody put it beside another: a desk's name, or None for the desk in front.
        self.route: Callable[[str], str | None] = lambda panel: None
        self._active = "main"
        self._desks: dict[str, dict] = {"main": {"title": "Главный", "stage": copy.deepcopy(_START)}}
        if path is not None:
            try:
                data = json.loads(path.read_text("utf-8"))
                desks = {str(name): {"title": str(d.get("title") or name), "stage": d.get("stage"),
                                     **({"project": str(d["project"])} if d.get("project") else {})}
                         for name, d in data["desks"].items() if isinstance(d, dict)}
                if desks:
                    self._desks = desks
                    self._active = data.get("active") if data.get("active") in desks else next(iter(desks))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        for desk in self._desks.values():  # whatever was in the file, start from something valid
            desk["stage"] = normalize(desk["stage"], lambda p: isinstance(p, str)) or copy.deepcopy(_EMPTY)

    # ---- read ---------------------------------------------------------------------------------------

    def snapshot(self) -> dict:
        return {"active": self._active,
                "list": [{"name": n, "title": d["title"], **({"project": d["project"]} if d.get("project") else {})}
                         for n, d in self._desks.items()],
                "stage": self._desks[self._active]["stage"]}

    def where(self, panel: str) -> list[str]:
        """The desks this panel is open on."""
        return [name for name, d in self._desks.items() if panel in panels(d["stage"])]

    def project_desk(self, project: str, titles: tuple[str, ...] = ()) -> str:
        """The desk of a project, made (not switched to) when there is none. A desk the user made by hand under the
        project's name (or one of `titles`) becomes that project's desk."""
        known = next((n for n, d in self._desks.items() if d.get("project") == project), None)
        if known:
            return known
        names = {t.lower() for t in (project, *titles)}
        same = next((n for n, d in self._desks.items() if d["title"].lower() in names and not d.get("project")), None)
        if same:
            self._desks[same]["project"] = project
            self._announce(True)
            return same
        return self.create(project, activate=False, project=project)

    def find(self, title: str) -> str | None:
        """A desk by its name or by its title as a person would say it."""
        wanted = " ".join(title.lower().split())
        if not wanted:
            return None
        for name, desk in self._desks.items():
            if wanted in (name.lower(), desk["title"].lower()):
                return name
        return next((n for n, d in self._desks.items() if wanted in d["title"].lower()), None)

    def is_open(self, panel: str) -> bool:
        return panel in panels(self._desks[self._active]["stage"])

    # ---- change -------------------------------------------------------------------------------------

    def open(self, panel: str, near: str | None = None, side: str = "tab", follow: bool = True) -> bool:
        """Open on the desk in front, beside `near` when it is there. Otherwise the panel goes to the desk it belongs
        to (route), and with `follow` that desk comes to the front."""
        if not self.exists(panel):
            return False
        here = near is not None and self.is_open(near)
        desk = self._active if here else self.route(panel) or self._active
        if desk not in self._desks:
            desk = self._active
        changed = self._set(desk, open_panel(self._desks[desk]["stage"], panel, near if here else None, side), announce=False)
        if follow and desk != self._active:
            self._active, changed = desk, True
        return self._announce(changed)

    def move(self, panel: str, desk: str) -> bool:
        """Take a panel off every other desk and keep it on this one (opened there if it was on another)."""
        if desk not in self._desks:
            return False
        elsewhere = [n for n in self.where(panel) if n != desk]
        if not elsewhere:
            return False
        for name in elsewhere:
            self._set(name, close_panel(self._desks[name]["stage"], panel), announce=False)
        if panel not in panels(self._desks[desk]["stage"]):
            stage = open_panel(self._desks[desk]["stage"], panel)
            group = next(g for g in _groups(stage) if panel in g["tabs"])
            if len(group["tabs"]) > 1:  # moved in the background: what was in front there stays in front
                group["active"] = group["tabs"][-2]
            self._set(desk, stage, announce=False)
        return self._announce(True)

    def close_on(self, name: str, panel: str) -> bool:
        return name in self._desks and self._set(name, close_panel(self._desks[name]["stage"], panel))

    def active_tab(self, name: str | None = None) -> set[str]:
        """What is in front in every window group of a desk (the desk in front by default)."""
        desk = self._desks.get(name or self._active)
        return {g["active"] for g in _groups(desk["stage"])} if desk else set()

    def close(self, panel: str, everywhere: bool = False) -> bool:
        changed = False
        for name in (list(self._desks) if everywhere else [self._active]):
            changed |= self._set(name, close_panel(self._desks[name]["stage"], panel), announce=False)
        return self._announce(changed)

    def set_stage(self, stage: object) -> bool:
        """What the page hands back after the user dragged things around."""
        clean = normalize(copy.deepcopy(stage), self.exists)
        return clean is not None and (self._set(self._active, clean) or True)

    def prune(self) -> bool:
        """Drop panels that no longer exist (a session ended, a tile was hidden) from every desk."""
        changed = False
        for name, desk in self._desks.items():
            changed |= self._set(name, normalize(desk["stage"], self.exists), announce=False)
        return self._announce(changed)

    def switch(self, name: str) -> bool:
        if name not in self._desks:
            return False
        if name != self._active:
            self._active = name
            self._announce(True)
        return True

    def create(self, title: str, activate: bool = True, project: str = "") -> str:
        n = len(self._desks) + 1
        while f"desk-{n}" in self._desks:
            n += 1
        name = f"desk-{n}"
        self._desks[name] = {"title": " ".join(title.split())[:40] or f"Стол {n}", "stage": copy.deepcopy(_START)}
        if project:
            self._desks[name]["project"] = project
        if activate:
            self._active = name
        self._announce(True)
        return name

    def rename(self, name: str, title: str) -> bool:
        title = " ".join(title.split())[:40]
        if name not in self._desks or not title:
            return False
        if self._desks[name]["title"] != title:
            self._desks[name]["title"] = title
            self._announce(True)
        return True

    def remove(self, name: str) -> bool:
        if name not in self._desks or len(self._desks) == 1:
            return False
        del self._desks[name]
        if self._active == name:
            self._active = next(iter(self._desks))
        return self._announce(True)

    def _set(self, name: str, stage: dict | None, announce: bool = True) -> bool:
        stage = stage or copy.deepcopy(_EMPTY)
        if stage == self._desks[name]["stage"]:
            return False
        self._desks[name]["stage"] = stage
        return self._announce(True) if announce else True

    def _announce(self, changed: bool) -> bool:
        if not changed:
            return False
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(json.dumps({"active": self._active, "desks": self._desks}, ensure_ascii=False, indent=1), "utf-8")
            except OSError:
                pass
        if self.on_change is not None:
            self.on_change()
        return True
