"""Watch other Claude Code sessions and tell the voice loop when one of them finishes or gets stuck.

Status comes from the session registry (~/.claude/sessions/<pid>.json), the last answer from the session's
transcript. Both formats are internal and undocumented, so every read tolerates missing files and fields.
Announced: every session in a terminal of `tmux -L watson`, and every one the assistant wrote to.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

SESSIONS_DIR = Path.home() / ".claude" / "sessions"
PROJECTS_DIR = Path.home() / ".claude" / "projects"
_TAIL_BYTES = 400_000  # transcripts grow to many megabytes; the last answer is near the end
_REPLY_CHARS = 300


class SessionStatus(Enum):
    WORKING = "working"
    DONE = "done"
    WAITING_ANSWER = "waiting_answer"
    WAITING_PERMISSION = "waiting_permission"


@dataclass(frozen=True)
class Session:
    name: str
    session_id: str
    cwd: str
    status: SessionStatus
    updated_at: int  # changes every time the status does
    pid: int = 0
    entrypoint: str = ""
    tmux: str = ""  # where it runs if it was started inside tmux: session:@window.%pane
    started_at: int = 0  # when its process started, ms


def _status(raw: object, waiting_for: object) -> SessionStatus:
    if raw == "idle":
        return SessionStatus.DONE
    if raw == "waiting":
        return SessionStatus.WAITING_PERMISSION if "permission" in str(waiting_for or "") else SessionStatus.WAITING_ANSWER
    return SessionStatus.WORKING  # "busy" and anything this code does not know yet


def read_sessions(sessions_dir: Path = SESSIONS_DIR) -> dict[str, Session]:
    """Running sessions by lower-cased name."""
    found: dict[str, Session] = {}
    try:
        files = sorted(sessions_dir.glob("*.json"))  # never the *.key files next to them
    except OSError:
        return found
    for path in files:
        try:
            row = json.loads(path.read_text("utf-8"))
            name = row["name"]
            session = Session(str(name), str(row.get("sessionId", "")), str(row.get("cwd", "")),
                              _status(row.get("status"), row.get("waitingFor")), int(row.get("statusUpdatedAt") or 0),
                              int(row.get("pid") or 0), str(row.get("entrypoint") or ""), str(row.get("tmux") or ""),
                              int(row.get("startedAt") or 0))
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if name:
            found[session.name.lower()] = session
    return found


def _transcript(projects_dir: Path, session: Session) -> Path | None:
    direct = projects_dir / re.sub(r"[^A-Za-z0-9]", "-", session.cwd) / f"{session.session_id}.jsonl"
    if direct.is_file():
        return direct
    try:
        return next(iter(projects_dir.glob(f"*/{session.session_id}.jsonl")), None)
    except OSError:
        return None


def _tail(projects_dir: Path, session: Session) -> list[dict]:
    """The last rows of the session's transcript, oldest first."""
    path = _transcript(projects_dir, session) if session.session_id else None
    if path is None:
        return []
    try:
        with path.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - _TAIL_BYTES))
            lines = f.read().decode("utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


tail = _tail


def transcript_stamp(projects_dir: Path, session: Session) -> tuple | None:
    """Changes whenever the transcript does: lets a caller skip re-reading it."""
    path = _transcript(projects_dir, session) if session.session_id else None
    try:
        stat = path.stat() if path else None
    except OSError:
        return None
    return (str(path), stat.st_size, stat.st_mtime_ns) if stat else None


_NOT_FOR_EYES = ("<system-reminder", "<local-command", "<command-", "<task-notification")
_FEED_CHARS = 8000


def _clock(stamp: object) -> str:
    try:
        return f"{dt.datetime.fromisoformat(str(stamp).replace('Z', '+00:00')).astimezone():%H:%M}"
    except ValueError:
        return ""


def feed(projects_dir: Path, session: Session, limit: int = 80, rows: list[dict] | None = None) -> dict:
    """The session's recent conversation: what was asked, what it did (one line per tool), what it answered.
    rows: its transcript's tail when the caller has read it already."""
    title, items = "", []
    for row in _tail(projects_dir, session) if rows is None else rows:
        kind = row.get("type")
        if kind == "ai-title":
            title = str(row.get("aiTitle") or title)
            continue
        if kind not in ("user", "assistant") or row.get("isSidechain") or row.get("isMeta"):
            continue
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if not isinstance(blocks, list):
            continue
        at = _clock(row.get("timestamp"))
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = str(block.get("text") or "").strip()
                if text and not (kind == "user" and text.startswith(_NOT_FOR_EYES)):
                    items.append({"role": kind, "text": text[:_FEED_CHARS], "at": at})
            elif block.get("type") == "tool_use" and kind == "assistant":
                given = block.get("input") if isinstance(block.get("input"), dict) else {}
                detail = next((str(given[k]) for k in ("description", "command", "file_path", "pattern", "query", "prompt")
                               if given.get(k)), "")
                if block.get("name") == "AskUserQuestion":  # what it asks reads better than the tool's name
                    asked = given.get("questions")
                    first = asked[0] if isinstance(asked, list) and asked and isinstance(asked[0], dict) else {}
                    detail = str(first.get("question") or "")
                    items.append({"role": "tool", "text": f"Спрашивает: {detail}"[:200] if detail else "Задаёт вопрос", "at": at})
                    continue
                items.append({"role": "tool", "text": f"{block.get('name', '')}: {detail}".strip(": ")[:200], "at": at})
    return {"title": title, "items": items[-limit:]}


def last_reply(projects_dir: Path, session: Session, rows: list[dict] | None = None) -> str:
    """Text of the session's last finished answer; empty when it cannot be found."""
    for row in reversed(_tail(projects_dir, session) if rows is None else rows):
        try:
            if row.get("type") != "assistant" or row.get("isSidechain"):
                continue
            message = row["message"]
            if message.get("stop_reason") != "end_turn":
                continue
            text = " ".join(b["text"] for b in message["content"] if b.get("type") == "text").strip()
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if text:
            return text
    return ""


_HEAD_BYTES = 400_000


def first_request(projects_dir: Path, session: Session) -> str | None:
    """What the user first asked the session: the goal it was started for. None while there is nothing yet (the
    transcript is not there or holds no request), '' when the start of it is too long to look through."""
    path = _transcript(projects_dir, session) if session.session_id else None
    if path is None:
        return None
    try:
        with path.open("rb") as f:
            head = f.read(_HEAD_BYTES)
    except OSError:
        return None
    lines = head.decode("utf-8", errors="ignore").splitlines()
    if len(head) == _HEAD_BYTES:
        lines = lines[:-1]  # cut in the middle
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "user" or row.get("isSidechain") or row.get("isMeta"):
            continue
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks if isinstance(blocks, list) else []:
            if isinstance(block, dict) and block.get("type") == "text":
                text = str(block.get("text") or "").strip()
                if text and not text.startswith(_NOT_FOR_EYES):
                    return text[:_FEED_CHARS]
    return "" if len(head) == _HEAD_BYTES else None


_MARKER = re.compile(r"""echo\s+watson-(watch|unwatch)\s+(?:"([^"$`]+)"|'([^']+)'|([^\s;&|"'$`]+))""")
_SEND_KEYS = re.compile(r"""tmux\s+(?:-\S+\s+)*?-L\s*['"]?watson['"]?\s+(?:\S+\s+)*?send-keys\s+(?:-\S+\s+)*?-t\s*['"]?([\w.:@%-]+)""")
# A stopped session whose last answer asks something of the user: a question, a request, an instruction for him.
_ASKS = re.compile(r"\?|(?<!\w)(ты|тебе|тебя|твой|твоё|твоем|твоём|твои|твою|жду|сделай|вставь|отзови|подтверди|реши|"
                   r"выбери|скажи|ответь|нажми|зайди|запусти|напиши|пришли|разреши|создай|перевыпусти|"
                   r"нужн\w* (?:от )?тебя|сделать тебе)(?!\w)", re.IGNORECASE)
_REMIND_S = (600.0, 3600.0)  # the first reminder after ten minutes, then every hour
_LEFT_S = 12 * 3600  # at start, a finished session that asks the user something is still waiting if it is this fresh


def asks_user(reply: str) -> bool:
    """Does this last answer of a finished session wait for the user (a question, a request to him)?"""
    return bool(_ASKS.search(reply[-1500:]))


def watch_marker(tool_name: str, tool_input: dict) -> tuple[str, str] | None:
    """What a tool call of the brain means for watching: ("watch" | "unwatch", session name), or None.

    A command sent to a session starts watching it. "Следи за X" / "не следи за X" reach us as a marker
    command the brain runs: `echo watson-watch X` / `echo watson-unwatch "X with spaces"`.
    """
    if tool_name == "SendMessage":
        to = str(tool_input.get("to") or tool_input.get("recipient") or "").strip()
        return ("watch", to) if to else None
    if tool_name == "Bash":
        match = _MARKER.search(str(tool_input.get("command", "")))
        if match:
            return match.group(1), (match.group(2) or match.group(3) or match.group(4)).strip()
    return None


def typed_into(tool_name: str, tool_input: dict) -> list[str]:
    """The terminals of `tmux -L watson` the brain typed into with this tool call (send-keys -t tN)."""
    if tool_name != "Bash":
        return []
    return [t.split(":")[0].split(".")[0] for t in _SEND_KEYS.findall(str(tool_input.get("command", "")))]


def tmux_panes(socket: str = "watson") -> dict[int, str]:
    """pid of what each pane of that tmux server runs -> its tmux session (tN). Empty when the server is not there."""
    try:
        got = subprocess.run(["tmux", "-L", socket, "list-panes", "-a", "-F", "#{pane_pid} #{session_name}"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    panes: dict[int, str] = {}
    for line in got.stdout.splitlines() if got.returncode == 0 else []:
        pid, _, name = line.partition(" ")
        if pid.isdigit():
            panes[int(pid)] = name
    return panes


def _parent(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def _pane_of(pid: int, panes: dict[int, str]) -> str | None:
    """The tmux session whose pane runs this process (it or one of its parents)."""
    for _ in range(12 if panes else 0):
        if pid <= 1:
            return None
        if pid in panes:
            return panes[pid]
        pid = _parent(pid)
    return None


_STOPPED = {SessionStatus.DONE: "закончила работу", SessionStatus.WAITING_ANSWER: "ждёт ответа пользователя",
            SessionStatus.WAITING_PERMISSION: "ждёт разрешения на действие"}
_SHORT = {SessionStatus.DONE: "закончила", SessionStatus.WAITING_ANSWER: "ждёт твоего ответа",
          SessionStatus.WAITING_PERMISSION: "ждёт разрешения"}


class SessionWatcher:
    """Follows sessions by their process (pid), never by name: Claude renames them as it goes.

    Followed by themselves: every session running in a terminal of `tmux -L watson`, and every session the
    assistant sent a message to or typed into. Each time a followed session stops (finished, waits for an answer,
    waits for a permission) it is an event. One that waits for the user (a question, a permission, a finished
    answer that asks something of him) stays pending: reminded after ten minutes, then every hour, until somebody
    writes to it (it works again) or the user says not to follow it.

    announce(text, short): text is the full news for the assistant to retell, short is what can be said in one
    breath in the middle of a conversation.
    """

    def __init__(self, announce: Callable[[str, str], None], poll_s: float = 3.0,
                 sessions_dir: Path = SESSIONS_DIR, projects_dir: Path = PROJECTS_DIR, socket: str = "watson",
                 remind_s: tuple[float, ...] = _REMIND_S, clock: Callable[[], float] = time.time) -> None:
        self._announce = announce
        self._poll_s = poll_s
        self._sessions_dir, self._projects_dir = sessions_dir, projects_dir
        self._socket = socket
        self._remind_s, self._clock = remind_s, clock
        self._known: dict[str, list] = {}  # pid -> [status value, updated_at] as last seen, every session
        self._followed: set[str] = set()  # pids followed because the assistant wrote to them
        self._muted: set[str] = set()  # pids the user asked not to follow (even in our tmux)
        self._wanted: dict[str, float] = {}  # names asked for that are not in the registry yet -> since when
        self._pending: dict[str, dict] = {}  # pid -> {"name", "id", "status", "at", "since", "next", "count"}
        self._told: dict[str, list] = {}  # event text -> [pid, updated_at it describes, copies of it waiting]
        self._started = False  # a first look was taken: from then on what there is was already known
        self.on_pending: Callable[[list[dict]], None] | None = None  # the sessions waiting for the user, on each change

    # ---- what the assistant does

    def _by_name(self, name: str) -> Session | None:
        key = name.lower().strip().lstrip("@").strip("\"'")
        sessions = read_sessions(self._sessions_dir)
        return sessions.get(key) or next((s for s in sessions.values() if s.session_id == key), None)

    def watch(self, session_name: str) -> None:
        session = self._by_name(session_name)
        if session is None:
            self._wanted[session_name.lower().strip().lstrip("@")] = self._clock()
            return
        self._follow(str(session.pid), session)

    def _follow(self, pid: str, session: Session | None = None) -> None:
        self._followed.add(pid)
        self._muted.discard(pid)
        if session is not None and pid not in self._known:
            self._known[pid] = [session.status.value, session.updated_at]

    def unwatch(self, session_name: str) -> None:
        session = self._by_name(session_name)
        self._wanted.pop(session_name.lower().strip().lstrip("@"), None)
        if session is not None:
            pid = str(session.pid)
            self._followed.discard(pid)
            self._muted.add(pid)
            if self._pending.pop(pid, None) is not None:
                self._pending_changed()

    def typed(self, terminal: str) -> None:
        """The assistant typed into this terminal of our tmux: whatever session runs there is followed again."""
        panes = tmux_panes(self._socket)
        for session in read_sessions(self._sessions_dir).values():
            if _pane_of(session.pid, panes) == terminal:
                self._follow(str(session.pid), session)

    def on_tool(self, tool_name: str, tool_input: dict) -> None:
        marker = watch_marker(tool_name, tool_input)
        if marker:
            (self.watch if marker[0] == "watch" else self.unwatch)(marker[1])
        for terminal in typed_into(tool_name, tool_input):
            self.typed(terminal)

    # ---- handing over to the next run

    def watched(self) -> dict:
        return {"v": 2, "known": dict(self._known), "followed": sorted(self._followed), "muted": sorted(self._muted),
                "pending": dict(self._pending), "wanted": dict(self._wanted)}

    def restore(self, watched: object) -> None:
        if not isinstance(watched, dict) or watched.get("v") != 2:
            return  # nothing, or what an older version left: a first look of our own is surer
        try:
            self._known.update({str(k): [str(v[0]), int(v[1])] for k, v in dict(watched["known"]).items()})
            self._followed.update(str(p) for p in watched.get("followed") or [])
            self._muted.update(str(p) for p in watched.get("muted") or [])
            self._pending.update({str(k): dict(v) for k, v in dict(watched.get("pending") or {}).items()})
            self._wanted.update({str(k): float(v) for k, v in dict(watched.get("wanted") or {}).items()})
        except (TypeError, ValueError, IndexError):
            return
        self._started = True

    # ---- looking

    def pending(self) -> list[dict]:
        """The sessions that wait for the user, the longest waiting first."""
        return sorted(({"pid": pid, **row} for pid, row in self._pending.items()), key=lambda r: r["since"])

    def _pending_changed(self) -> None:
        if self.on_pending is not None:
            self.on_pending(self.pending())

    def poll(self) -> None:
        now = self._clock()
        sessions = {str(s.pid): s for s in read_sessions(self._sessions_dir).values() if s.pid}
        for name, since in list(self._wanted.items()):
            found = next((s for s in sessions.values() if s.name.lower() == name or s.session_id == name), None)
            if found is not None:
                del self._wanted[name]
                self._follow(str(found.pid), found)
            elif now - since > 600:
                del self._wanted[name]
        panes = tmux_panes(self._socket)
        first, self._started = not self._started, True
        changed = False
        for pid in [p for p in self._pending if p not in sessions]:  # the session is gone: nobody to answer
            del self._pending[pid]
            changed = True
        for pid in [p for p in self._known if p not in sessions]:
            del self._known[pid]
        for pid, session in sessions.items():
            before = self._known.get(pid)
            self._known[pid] = [session.status.value, session.updated_at]
            if pid in self._muted or not (pid in self._followed or _pane_of(session.pid, panes) is not None):
                continue
            if session.status is SessionStatus.WORKING:
                if self._pending.pop(pid, None) is not None:
                    changed = True  # somebody answered it
                continue
            if before == [session.status.value, session.updated_at]:
                changed |= self._remind(pid, session, now)
                continue
            if before is None and first and session.status is SessionStatus.DONE:
                changed |= self._left_waiting(pid, session, now)
                continue
            if before is None and not first:
                # A session seen for the first time already stopped: a new one that waits for its first command
                # (idle), or, at the first look, one that finished before we came. Only what waits for the user
                # right now is told at the first look.
                continue
            if (before is not None and before[0] == session.status.value
                    and session.status is SessionStatus.WAITING_PERMISSION):
                continue  # the same request for a permission, only touched again
            changed |= self._stopped(pid, session, now)
        if changed:
            self._pending_changed()

    def _stopped(self, pid: str, session: Session, now: float) -> bool:
        reply = "" if session.status is SessionStatus.WAITING_PERMISSION else last_reply(self._projects_dir, session)
        text = self._event(session, reply)
        self._tell(text, pid, session.updated_at)
        self._announce(text, f"Сессия «{session.name}» {_SHORT[session.status]}.")
        waits = session.status is not SessionStatus.DONE or asks_user(reply)
        if waits:
            self._pending[pid] = {"name": session.name, "id": session.session_id, "status": session.status.value,
                                  "at": session.updated_at, "since": now, "next": now + self._remind_s[0], "count": 0}
            return True
        return self._pending.pop(pid, None) is not None

    def _left_waiting(self, pid: str, session: Session, now: float) -> bool:
        """At the first look: a session that finished lately (before we came, or while we were down) with an answer
        that asks something of the user still waits for him. Not news any more, but due for a reminder at once."""
        stopped = session.updated_at / 1000
        if not 0 <= now - stopped < _LEFT_S or not asks_user(last_reply(self._projects_dir, session)):
            return False
        self._pending[pid] = {"name": session.name, "id": session.session_id, "status": session.status.value,
                              "at": session.updated_at, "since": stopped, "next": now, "count": 0}
        self._remind(pid, session, now)
        return True

    def _remind(self, pid: str, session: Session, now: float) -> bool:
        row = self._pending.get(pid)
        if row is None or now < row["next"]:
            return False
        row["count"] += 1
        row["next"] = now + self._remind_s[min(row["count"], len(self._remind_s) - 1)]
        row["name"] = session.name
        minutes = max(1, round((now - row["since"]) / 60))
        waited = f"{minutes} мин" if minutes < 90 else f"{round(minutes / 60)} ч"
        what = {"done": "ждёт тебя после своего ответа", "waiting_answer": "ждёт твоего ответа",
                "waiting_permission": "ждёт разрешения"}.get(row["status"], "ждёт тебя")
        text = f"[событие] Напоминание: сессия {session.name} всё ещё {what}, уже {waited}. Никто ей пока не ответил."
        if row["status"] != "waiting_permission":
            reply = last_reply(self._projects_dir, session)
            if reply:
                text += " Её последний ответ: " + _cut(reply)
        self._tell(text, pid, session.updated_at)
        self._announce(text, f"Напоминаю: сессия «{session.name}» {what}, уже {waited}.")
        return True

    def _tell(self, text: str, pid: str, at: int) -> None:
        copies = self._told[text][2] if text in self._told else 0
        self._told[text] = [pid, at, copies + 1]

    def current(self, text: str) -> bool:
        """Is an event still true when its turn to be said comes? Events wait while the assistant talks; if the
        session has been answered since (it works again), or stopped anew (that is an event of its own), the old
        news is noise. A session that only got renamed is the same session: it is followed by its pid."""
        told = self._told.get(text)
        if told is None:
            return True
        told[2] -= 1
        if told[2] > 0:
            return False  # the same words wait once more, newer: only that one is said
        del self._told[text]
        pid, at = told[0], told[1]
        if pid in self._muted:
            return False
        session = next((s for s in read_sessions(self._sessions_dir).values() if str(s.pid) == pid), None)
        return session is None or session.updated_at == at

    def _event(self, session: Session, reply: str) -> str:
        if session.status is SessionStatus.WAITING_PERMISSION:
            return (f"[событие] Сессия {session.name} ждёт разрешения на действие и стоит. "
                    "Ответить за пользователя нельзя, ему нужно подойти к ней самому.")
        return f"[событие] Сессия {session.name} {_STOPPED[session.status]}." + (
            f" Её последний ответ: {_cut(reply)}" if reply else "")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self._poll_s)
            try:
                self.poll()
            except Exception:  # a watcher that dies silently is worse than one skipped poll
                continue


def _cut(reply: str) -> str:
    return reply if len(reply) <= _REPLY_CHARS else reply[:_REPLY_CHARS].rsplit(" ", 1)[0] + "…"
