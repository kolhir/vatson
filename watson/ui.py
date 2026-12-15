"""What the screen shows: the assistant's state, the conversation, a pending question, the Claude sessions, what
the assistant has put up (the board) and how it is all arranged (the desks).

UiHub only gathers and hands out snapshots; watson/web serves them.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import re
import signal
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from watson.board import Board
from watson.desks import Desks
from watson.notebook import Notebook
import numpy as np

from watson.dossier import Notes, Summaries, digest, local, progress, task_and_steps, waiting_for
from watson.sessions import (PROJECTS_DIR, SESSIONS_DIR, Session, SessionStatus, feed, first_request, last_reply,
                             read_sessions, tail, transcript_stamp)
from watson.projects import project_named, project_of
from watson.terminals import TerminalError, Terminals

FIXED_PANELS = ("home", "talk", "log", "notes")
_SHOWN = ("heard", "said", "tool", "event", "error", "ask", "shown", "notice")  # shown: a tile put up, {"tile": id}
_ORDER = {SessionStatus.WAITING_ANSWER: 0, SessionStatus.WAITING_PERMISSION: 0, SessionStatus.WORKING: 1,
          SessionStatus.DONE: 2}
_REPLY_CHARS = 4000
_GOAL_CHARS = 400
HOME_TILES = ("home-metrics", "home-tasks")  # tiles (and home-tasks-*) that live in blocks of the home panel, not in windows
_TIDY_SESSION_MS = 2 * 3600 * 1000  # the window of a session finished this long ago leaves the tabs by itself
_TIDY_TILE_MS = 12 * 3600 * 1000  # and a tile shown this long ago (unless pinned)
_ENDED_KEPT, _ENDED_S = 16, 24 * 3600  # sessions closed lately, shown in the archive of the home panel
_VOICE_STEP_S = 0.05  # the loudness of what is said, sent to the screens as one value per this many seconds


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


def _mine(pid: int, depth: int = 4) -> bool:
    """Is this process one of ours (the brain runs as a child of the assistant)?"""
    me = os.getpid()
    for _ in range(depth):
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            pid = int(fields[1])
        except (OSError, ValueError, IndexError):
            return False
        if pid == me:
            return True
        if pid <= 1:
            return False
    return False


def _on_tty(pid: int) -> bool:
    """Does a person type into this process? A session fed by a program has a pipe there instead."""
    try:
        return os.readlink(f"/proc/{pid}/fd/0").startswith(("/dev/pts/", "/dev/tty"))
    except OSError:
        return False


_SESSION_ID = re.compile(r"[0-9a-fA-F][0-9a-fA-F-]{7,63}")


def _zombie(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return True


_MARKS = [(re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"), (re.compile(r"(\*\*|__|`)"), ""),
          (re.compile(r"(?m)^\s{0,3}(#{1,6}|>|[-*+])\s+"), "")]


def _plain(text: str) -> str:
    """One line for a session row: markdown marks removed, whitespace folded."""
    for mark, to in _MARKS:
        text = mark.sub(to, text)
    return " ".join(text.split())


class UiHub:
    def __init__(self, sessions_dir: Path = SESSIONS_DIR, projects_dir: Path = PROJECTS_DIR,
                 history: int = 120, desks: Desks | None = None,
                 alive: Callable[[int], bool] = _alive, board: Board | None = None,
                 mine: Callable[[int], bool] = _mine, terminals: Terminals | None = None,
                 notes: Notes | None = None, summaries: Summaries | None = None,
                 local: Callable[[str], dict] = local, on_tty: Callable[[int], bool] = _on_tty,
                 ended_path: Path | None = None, notebook: Notebook | None = None) -> None:
        self._sessions_dir, self._projects_dir = sessions_dir, projects_dir
        self._alive, self._mine, self._on_tty = alive, mine, on_tty
        self._read: dict[str, tuple] = {}  # session id -> (transcript stamp, title, reply)
        self.board = board or Board()
        self.desks = desks or Desks()
        self.terminals = terminals
        self.claude = "claude"
        self.notes = notes or Notes()
        self.summaries = summaries or Summaries()
        self.notebook = notebook or Notebook()
        self.notebook.on_change = self._publish
        self._local = local
        self._local_read: dict[str, tuple[float, dict]] = {}  # cwd -> (when, what runs there)
        self._tasks: set[asyncio.Task] = set()
        self.remote = ""  # the address the workstation has outside this machine, when it has one
        self.build = ""  # which version of the page's files is on disk: a page loaded from another one reloads itself
        self._rev = 0  # grows when a dossier changes without its session changing: a note, a finished summary
        self._sessions_read = False
        self._reading: dict | None = None  # the tile read aloud at home, or waiting to be: {"id", "now"}
        self.desks.exists = self._panel_exists
        self.desks.route = self._route  # sessions, their terminals and tiles of a project go on its desk
        self.projects_root = Path.home() / "developing"  # a folder right under it is a project of its own
        self._tidied: set[tuple[str, int]] = set()  # windows closed by tidying, with the state they were closed in
        self.desks.on_change = self._publish
        self.board.on_change = self._board_changed
        self.board.on_shown = self._tile_shown
        if terminals:
            terminals.on_change = self._board_changed
        self._state = "IDLE"
        self._entries: deque[dict] = deque(maxlen=history)
        self._question: dict | None = None  # the question asked now: {"id", "text", "strict", "remote", "until"}
        self._queue: list[dict] = []  # the questions waiting behind it
        self._asked: list[dict] = []  # the last ones ended, with "how": a phone may open one from an old notification
        self._news: list[dict] = []  # what the user missed while away (push.Notifier.news)
        self._memory: dict = {"tokens": None, "compacting": False}  # the assistant's own conversation
        self._sessions: list[dict] = []
        self._goals: dict[str, str] = {}  # session id -> what it was first asked
        self._ended_path = ended_path
        self._ended: list[dict] = self._load_ended()  # sessions closed lately, newest first
        self._pulses: set[asyncio.Queue] = set()  # screens that draw the voice: loudness, many times a second
        self.on_sessions: Callable[[list[dict]], None] | None = None  # the list of sessions, each time it changes
        self._pending: set[str] = set()  # ids of the sessions that wait for the user (watson.sessions.SessionWatcher)
        self._subscribers: set[asyncio.Queue] = set()
        self._seq = 0

    def _panel_exists(self, panel: str) -> bool:
        kind, _, name = panel.partition(":")
        if kind == "session":  # until the sessions are read once, trust what the desk remembers
            return not self._sessions_read or any(s["name"] == name for s in self._sessions)
        if kind == "shown":
            return any(t["id"] == name for t in self.board.listing())
        if kind == "term":
            return bool(self.terminals) and self.terminals.exists(name)
        return panel in FIXED_PANELS

    def _tile_shown(self, id: str) -> None:
        """A tile put up or replaced: it opens on the desk, and the conversation gets a line pointing at it, where a
        phone shows the tile itself."""
        if not id.startswith(HOME_TILES):  # those are shown in their block of the home panel
            self.desks.open(f"shown:{id}", follow=False)  # on its project's desk, or the one in front
        tile = self.board.get(id)
        if tile is not None:
            self._seq += 1
            self._entries.append({"id": self._seq, "at": f"{dt.datetime.now():%H:%M}", "kind": "shown",
                                  "text": f"Показал: {tile['title']}", "tile": id})
            self._publish()

    def _board_changed(self) -> None:
        self.desks.prune()
        self._publish()

    # ---- fed by the voice loop ------------------------------------------------------------------

    def log(self, kind: str, text: str) -> None:
        if kind == "state":
            self._state = text
        elif kind in _SHOWN:
            self._seq += 1
            self._entries.append({"id": self._seq, "at": f"{dt.datetime.now():%H:%M}", "kind": kind, "text": text})
        else:
            return
        self._publish()

    def memory(self, tokens: int | None, compacting: bool) -> None:
        """How big the assistant's conversation is, and whether it is being compacted right now."""
        memory = {"tokens": tokens, "compacting": compacting}
        if memory != self._memory:
            self._memory = memory
            self._publish()

    def questions(self, now: dict | None, waiting: list[dict], ended: list[dict] | None = None) -> None:
        """The line of questions (watson.asks): the one asked now, those waiting, and the last ones ended."""
        self._question, self._queue, self._asked = now, list(waiting), list(ended or [])
        self._publish()

    @property
    def question(self) -> dict | None:
        return self._question

    def news(self, items: list[dict]) -> None:
        self._news = list(items)
        self._publish()

    def last_entry(self) -> int | None:
        """The id of the conversation's newest entry."""
        return self._entries[-1]["id"] if self._entries else None

    def reading(self, now: dict | None) -> None:
        """Which tile is read aloud at home (VoiceLoop.on_reading): the button on it shows it and stops it."""
        if now != self._reading:
            self._reading = now
            self._publish()

    # ---- polled -------------------------------------------------------------------------------

    def refresh_sessions(self) -> None:
        rows = []
        for session in read_sessions(self._sessions_dir).values():
            if session.pid and (not self._alive(session.pid) or self._mine(session.pid)):
                continue
            stamp = (transcript_stamp(self._projects_dir, session), session.status)
            known = self._read.get(session.session_id)
            if known is None or known[0] != stamp:
                lines = tail(self._projects_dir, session)
                recent = feed(self._projects_dir, session, limit=200, rows=lines)
                working = session.status is SessionStatus.WORKING
                known = (stamp, recent["title"], last_reply(self._projects_dir, session, rows=lines)[:_REPLY_CHARS],
                         _plain(recent["items"][-1]["text"])[:200] if recent["items"] else "",
                         progress(lines, recent["items"], working))
                self._read[session.session_id] = known
            rows.append((_ORDER[session.status], session.name.lower(), {
                "name": session.name, "id": session.session_id, "status": session.status.value, "cwd": session.cwd,
                "movable": self._movable(session),
                "updated_at": session.updated_at, "started_at": session.started_at, "title": known[1], "now": known[3],
                "term": self._term(session), "goal": self._goal(session), **known[4],
                "project": project_of(session.cwd, self.projects_root),
                "reply": "" if session.status is SessionStatus.WORKING else known[2],
                "pending": session.session_id in self._pending}))
        sessions = [row for _, _, row in sorted(rows, key=lambda r: r[:2])]
        first, self._sessions_read = not self._sessions_read, True
        if sessions != self._sessions or first:
            self._note_ended(sessions)
            self._sessions = sessions
            if self.on_sessions is not None:
                self.on_sessions(sessions)
            if not self.desks.prune():
                self._publish()

    def _goal(self, session: Session) -> str:
        """What the session was started for: its first request, read once."""
        known = self._goals.get(session.session_id)
        if known is None:
            got = first_request(self._projects_dir, session)
            if got is None:  # nothing asked yet: look again next time
                return ""
            known = self._goals[session.session_id] = _plain(got)[:_GOAL_CHARS]
        return known

    # ---- sessions closed lately: the archive of the home panel -----------------------------------------

    def _note_ended(self, now: list[dict]) -> None:
        """Sessions that were listed and are gone (their process ended) are kept a day, for the archive."""
        if not self._sessions_read:
            return
        live = {row["id"] for row in now}
        at = int(time.time() * 1000)
        gone = [{**row, "status": "closed", "ended_at": at, "term": "", "movable": False, "agents": 0}
                for row in self._sessions if row["id"] not in live and row["id"]]
        kept = [row for row in self._ended if row["id"] not in live and row["id"] not in {g["id"] for g in gone}
                and at - row.get("ended_at", 0) < _ENDED_S * 1000]
        ended = (gone + kept)[:_ENDED_KEPT]
        if ended != self._ended:
            self._ended = ended
            self._save_ended()

    def _load_ended(self) -> list[dict]:
        try:
            saved = json.loads(self._ended_path.read_text("utf-8")) if self._ended_path else []
        except (OSError, ValueError):
            return []
        at = time.time() * 1000
        return [r for r in saved if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("name"), str)
                and at - (r.get("ended_at") or 0) < _ENDED_S * 1000][:_ENDED_KEPT] if isinstance(saved, list) else []

    def _save_ended(self) -> None:
        if self._ended_path is None:
            return
        try:
            self._ended_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._ended_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._ended, ensure_ascii=False), "utf-8")
            tmp.replace(self._ended_path)
        except OSError:
            pass

    def ended_session(self, id: str) -> dict | None:
        return next((row for row in self._ended if row["id"] == id), None)

    # ---- the voice, drawn on the screens ------------------------------------------------------------

    def pulse_subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=30)
        self._pulses.add(queue)
        return queue

    def pulse_unsubscribe(self, queue: asyncio.Queue) -> None:
        self._pulses.discard(queue)

    def _pulse(self, data: dict) -> None:
        for queue in self._pulses:
            if queue.full():  # a stalled tab: only the newest loudness matters
                queue.get_nowait()
            queue.put_nowait(data)

    def mic(self, frame: np.ndarray) -> None:
        """A frame of the microphone while the assistant listens: its loudness, 0..1 (-60 dB .. -12 dB)."""
        if not self._pulses or not len(frame):
            return
        rms = float(np.sqrt(np.mean(np.square(frame, dtype=np.float64))))
        db = 20 * math.log10(max(rms, 1e-6))
        self._pulse({"mic": round(min(1.0, max(0.0, (db + 60) / 48)), 3)})

    def voice(self, pcm: np.ndarray, sample_rate: int) -> None:
        """A sentence about to be said aloud: its loudness over time, so a screen moves with the voice."""
        if not self._pulses or not len(pcm) or sample_rate <= 0:
            return
        step = max(1, int(sample_rate * _VOICE_STEP_S))
        cut = np.asarray(pcm[: len(pcm) // step * step], dtype=np.float32)
        if not len(cut):
            return
        rms = np.sqrt(np.mean(np.square(cut.reshape(-1, step), dtype=np.float64), axis=1))
        peak = float(rms.max()) or 1.0
        self._pulse({"voice": [round(float(v), 2) for v in np.sqrt(rms / peak)], "step": _VOICE_STEP_S})

    def _term(self, session: Session) -> str:
        """The terminal of the desk that shows this session: one of ours it runs in, or its pane in the user's tmux."""
        if not self.terminals or not session.pid:
            return ""
        return self.terminals.owner(session.pid) or (self.terminals.foreign(session.tmux) if session.tmux else None) or ""

    def _movable(self, session: Session) -> bool:
        """Can it be continued in a terminal of the desk: a session a person types into, in a window that cannot
        be shown here as it is."""
        return bool(self.terminals and session.pid and _SESSION_ID.fullmatch(session.session_id)
                    and not self._term(session) and self._on_tty(session.pid))

    async def run(self, poll_s: float = 2.0) -> None:
        while True:
            self.refresh_sessions()
            if self.terminals:
                self.terminals.refresh()
            self.sort_desks()
            self.tidy()
            await asyncio.sleep(poll_s)

    # ---- desks by project ------------------------------------------------------------------------------------

    def _project_of_panel(self, panel: str) -> str:
        kind, _, name = panel.partition(":")
        if kind == "shown":
            tile = self.board.get(name)
            return project_named(tile.get("project", "")) if tile else ""
        if kind == "session":
            row = next((s for s in self._sessions if s["name"] == name), None)
            return project_of(row["cwd"], self.projects_root) if row else ""
        if kind == "term":
            row = next((s for s in self._sessions if s.get("term") == name), None)
            if row:
                return project_of(row["cwd"], self.projects_root)
            term = next((t for t in self.terminals.listing() if t["id"] == name), None) if self.terminals else None
            return project_of(term.get("cwd", ""), self.projects_root) if term and not term.get("host") else ""
        return ""

    def _route(self, panel: str) -> str | None:
        """The desk a panel goes on: its project's (made when there is none), or None for the desk in front."""
        project = self._project_of_panel(panel)
        return self.desks.project_desk(project) if project else None

    def sort_desks(self) -> bool:
        """Windows of sessions and terminals open on another desk than their project's go over to it."""
        moved = False
        for panel in sorted(self._all_panels()):
            if self.desks.where(panel):  # a desk is made only for what is open
                project = self._project_of_panel(panel)
                if project:
                    moved |= self.desks.move(panel, self.desks.project_desk(project))
        return moved

    def _all_panels(self) -> set[str]:
        found: set[str] = set()
        for row in self._sessions:
            found.add(f"session:{row['name']}")
            if row.get("term"):
                found.add(f"term:{row['term']}")
        for term in self.terminals.listing() if self.terminals else []:
            found.add(f"term:{term['id']}")
        return found

    def tidy(self, now: float | None = None) -> bool:
        """Worked-out windows leave the tabs by themselves: a session finished long ago (its window and terminal),
        a tile shown long ago. The tab in front on the desk in front stays; a window closed once and opened again by
        the user stays until it changes."""
        now = time.time() * 1000 if now is None else now
        front, closed = self.desks.active_tab(), False

        def drop(panel: str, mark: int) -> None:
            nonlocal closed
            if (panel, mark) in self._tidied or panel in front or not self.desks.where(panel):
                return
            self._tidied.add((panel, mark))
            closed |= self.desks.close(panel, everywhere=True)

        for row in self._sessions:
            if row["status"] == "done" and now - row["updated_at"] >= _TIDY_SESSION_MS:
                drop(f"session:{row['name']}", row["updated_at"])
                if row.get("term"):
                    drop(f"term:{row['term']}", row["updated_at"])
        for tile in self.board.listing():
            if not tile["pinned"] and tile.get("at") and now - tile["at"] >= _TIDY_TILE_MS:
                drop(f"shown:{tile['id']}", tile["version"])
        return closed

    def close_panel(self, panel: str) -> bool:
        """Closed on the desk in front only. A tile closed on the last desk it was on is taken off the board."""
        changed = self.desks.close(panel)
        if panel.startswith("shown:") and not self.desks.where(panel):
            changed = self.board.hide(panel.split(":", 1)[1]) or changed
        return changed

    # ---- sessions in the workstation's own terminals --------------------------------------------

    def open_session(self, cwd: str, text: str = "", resume: str = "", near: str | None = None) -> str:
        """Start Claude Code in a terminal on the desk (or continue a session there); the terminal's id."""
        if self.terminals is None:
            raise TerminalError("Терминалов на этом экране нет: не установлен tmux.")
        args = ["--resume", resume] if resume else [text.strip()] if text.strip() else []
        # an interactive shell, so the session gets the same environment (proxy, PATH) as one started by hand
        id = self.terminals.create(cwd, command=["bash", "-ic", 'exec "$0" "$@"', self.claude, *args], runs="claude")
        self.desks.open(f"term:{id}", near if near and self.desks.is_open(near) else None)
        return id

    async def adopt(self, name: str, wait_s: float = 5.0, force: bool = False) -> str:
        """Move a session from the window it was started in into a terminal on the desk: its process is asked to
        quit, then the same session is continued here, in place of its window on the desk. A session that is
        working or waiting is moved only when the user insists (force): that cuts its current step short."""
        session = read_sessions(self._sessions_dir).get(name.lower())
        if session is None or not session.pid or not self._alive(session.pid):
            raise TerminalError("Такой сессии сейчас нет.")
        if self.terminals is None:
            raise TerminalError("Терминалов на этом экране нет: не установлен tmux.")
        if self._term(session):
            raise TerminalError("Она уже здесь, в терминале пульта.")
        if not self._on_tty(session.pid):
            raise TerminalError("Эту сессию ведёт программа, а не терминал: перенести её нельзя.")
        if not _SESSION_ID.fullmatch(session.session_id) or self._mine(session.pid):
            raise TerminalError("Эту сессию перенести нельзя.")
        if session.status is not SessionStatus.DONE and not force:
            raise TerminalError("Она ещё не остановилась: перенос оборвёт её текущий шаг.")
        try:
            os.kill(session.pid, signal.SIGTERM)
        except OSError as e:
            raise TerminalError(f"Не получилось закрыть её окно: {e}") from e
        for _ in range(int(wait_s / 0.1)):
            if not self._alive(session.pid) or _zombie(session.pid):
                break
            await asyncio.sleep(0.1)
        else:
            raise TerminalError("Сессия не закрылась в своём окне. Закрой её там сам и попробуй ещё раз.")
        window = f"session:{session.name}"
        id = self.open_session(session.cwd, resume=session.session_id, near=window)
        self.desks.close(window)
        return id

    def pending_sessions(self, rows: list[dict]) -> None:
        """The sessions that wait for the user, even finished ones whose answer asks something of him: they go
        to «Ждут тебя» until somebody writes to them. Shown with the next look at the sessions."""
        self._pending = {str(r.get("id") or "") for r in rows} - {""}

    # ---- read by the web server -----------------------------------------------------------------

    # ---- the dossier of a session -----------------------------------------------------------------

    def entries(self) -> list[dict]:
        """The conversation and the journal as shown, to hand over to the assistant's next run."""
        return list(self._entries)

    def restore_entries(self, entries: object) -> None:
        for e in entries if isinstance(entries, list) else []:
            if isinstance(e, dict) and e.get("kind") in _SHOWN and isinstance(e.get("text"), str):
                self._seq += 1
                entry = {"id": self._seq, "at": str(e.get("at") or ""), "kind": e["kind"], "text": e["text"]}
                if isinstance(e.get("tile"), str):
                    entry["tile"] = e["tile"]
                self._entries.append(entry)

    def set_build(self, build: str) -> None:
        if build != self.build:
            self.build = build
            self._publish()

    def _changed(self) -> None:
        self._rev += 1
        self._publish()

    def _gather(self, session: Session) -> dict:
        recent = feed(self._projects_dir, session, limit=200)
        task, steps = task_and_steps(recent["items"])
        known = self._local_read.get(session.cwd)
        if known is None or time.monotonic() - known[0] > 4:
            known = (time.monotonic(), self._local(session.cwd))
            self._local_read[session.cwd] = known
        running = dict(known[1])
        return {"name": session.name, "id": session.session_id, "status": session.status.value, "cwd": session.cwd,
                "title": recent["title"], "task": _plain(task), "steps": steps, "git": running.pop("git", None),
                "waiting": waiting_for(tail(self._projects_dir, session), session.status), "running": running,
                "items": recent["items"]}

    async def dossier(self, name: str) -> dict | None:
        """Everything shown beside the session's terminal. A stopped session whose conversation has moved on
        since its summary gets a new one made in the background; the page is told when it is ready."""
        session = read_sessions(self._sessions_dir).get(name.lower())
        if session is None:
            return None
        got = await asyncio.to_thread(self._gather, session)
        items = got.pop("items")
        stamp = transcript_stamp(self._projects_dir, session)
        if (session.status is not SessionStatus.WORKING and items
                and self.summaries.state(session.session_id, stamp) in ("none", "stale")):
            self._summarise(session.session_id, stamp, items)
        known = self.summaries.get(session.session_id) or {}
        got["summary"] = {"state": self.summaries.state(session.session_id, stamp), "text": known.get("text", ""),
                          "at": known.get("at", 0), "error": self.summaries.error(session.session_id)}
        got["notes"] = self.notes.of(session.cwd, session.session_id)
        return got

    def _summarise(self, session_id: str, stamp: tuple | None, items: list[dict]) -> None:
        task = asyncio.get_running_loop().create_task(self.summaries.make(session_id, stamp, digest(items)))
        self._tasks.add(task)
        task.add_done_callback(lambda t: (self._tasks.discard(t), self._changed()))

    def resummarise(self, name: str) -> bool:
        """The user asked for a fresh summary now (also after a failed one)."""
        session = read_sessions(self._sessions_dir).get(name.lower())
        if session is None:
            return False
        items = feed(self._projects_dir, session, limit=200)["items"]
        self.summaries.forget_error(session.session_id)
        if items:
            self._summarise(session.session_id, transcript_stamp(self._projects_dir, session), items)
            self._changed()
        return bool(items)

    def note(self, name: str, text: str, by: str = "user") -> bool:
        session = read_sessions(self._sessions_dir).get(name.lower())
        if session is None or self.notes.add(session.cwd, session.session_id, text, by) is None:
            return False
        self._changed()
        return True

    def drop_note(self, id: str) -> bool:
        if not self.notes.remove(id):
            return False
        self._changed()
        return True

    def feed(self, name: str) -> dict | None:
        session = read_sessions(self._sessions_dir).get(name.lower())
        return feed(self._projects_dir, session) if session else None

    def snapshot(self) -> dict:
        return {"state": self._state, "entries": list(self._entries), "question": self._question, "queue": self._queue,
                "asked": self._asked, "news": self._news,
                "sessions": self._sessions, "ended": self._ended, "board": self.board.listing(), "desk": self.desks.snapshot(),
                "terminals": self.terminals.listing() if self.terminals else None,  # None: no tmux here
                "rev": self._rev, "build": self.build, "remote": self.remote,
                "memory": self._memory, "reading": self._reading,
                "notebook": {"v": self.notebook.version, "focus": self.notebook.focus}}

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def _publish(self) -> None:
        snap = self.snapshot()
        for queue in self._subscribers:
            if queue.full():  # a stalled browser tab: it only needs the latest picture
                queue.get_nowait()
            queue.put_nowait(snap)
