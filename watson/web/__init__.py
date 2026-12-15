"""The screen: a small local web server over UiHub.

Who may talk to it: only a browser that addressed this very host by name (so another site cannot reach it through
DNS rebinding), and actions are accepted only as JSON from the page itself (so a foreign site open in the same
browser cannot command the assistant). That is enough while the server listens on this machine only; before it is
opened to the network it needs a login.

A terminal is given to the page over a WebSocket. Browsers do not apply the same-origin rule to WebSockets, so
there the Origin header is checked by hand and must be present: a shell must never open for a foreign page."""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import pty
import signal
import struct
import subprocess
import termios
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

import numpy as np

from watson.devices import CODE_S, Devices
from watson.notebook import IMAGE_TYPES, Conflict, NotebookError
from watson.push import HOME, Notifier
from watson.speakable import SentenceChunker
from watson.terminals import TerminalError, _clean_env
from watson.ui import UiHub
from watson.uploads import UploadError, Uploads, with_files
from watson.wake import after_wake_word

STATIC = Path(__file__).parent
_MAX_TEXT = 4000
_PHONE_PING_S = 10.0  # the phone takes 25 s of silence on its channel for a dead connection
_MAX_OVERHEARD_S = 15  # a phrase overheard hands-free: the phone cuts longer ones itself
_MAX_DICTATED_S = 40  # one piece of dictation: the page sends a piece at each pause, and at least this often
_DEAF_S = 8.0  # how long one word from a dictating page keeps the house from listening: it repeats it every few seconds
TERM_GONE = 4404  # close code: this terminal does not exist (any more), do not reconnect


def _resize(fd: int, proc: subprocess.Popen, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", max(2, min(rows, 500)), max(2, min(cols, 1000)), 0, 0))
    with contextlib.suppress(ProcessLookupError):
        proc.send_signal(signal.SIGWINCH)  # the pty is not its controlling terminal, so the kernel will not tell it


async def _attach(ws: WebSocket, argv: list[str]) -> bool:
    """Relay between the page and a process on a pty until either side ends; True if the process ended itself."""
    master, slave = pty.openpty()
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 32, 120, 0, 0))
    env = {**_clean_env(), "TERM": "xterm-256color", "COLORTERM": "truecolor"}
    try:
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True, close_fds=True)
    finally:
        os.close(slave)
    loop = asyncio.get_running_loop()
    out: asyncio.Queue[bytes | None] = asyncio.Queue()

    def readable() -> None:
        try:
            data = os.read(master, 65536)
        except OSError:  # EIO: the process closed its side
            data = b""
        if not data:
            loop.remove_reader(master)
        out.put_nowait(data or None)

    async def to_page() -> None:
        while (data := await out.get()) is not None:
            await ws.send_bytes(data)

    async def from_page() -> None:
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                await loop.run_in_executor(None, _write_all, master, message["bytes"])
            elif message.get("text"):  # text frames are control, never keystrokes
                try:
                    cols, rows = json.loads(message["text"])["resize"]
                    _resize(master, proc, int(cols), int(rows))
                except (ValueError, TypeError, KeyError, OSError):
                    pass

    loop.add_reader(master, readable)
    tasks = [asyncio.create_task(to_page()), asyncio.create_task(from_page())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return tasks[0] in done and tasks[0].exception() is None
    finally:  # nothing here waits: when the connection is torn down by cancelling us, a wait would be cut short
        for task in tasks:
            task.cancel()
        with contextlib.suppress(ValueError, OSError):
            loop.remove_reader(master)
        if proc.poll() is None:
            proc.terminate()  # only the attached view; the terminal itself stays in tmux
        os.close(master)
        loop.run_in_executor(None, _reap, proc)


def _write_all(fd: int, data: bytes) -> None:
    with contextlib.suppress(OSError):
        while data:
            data = data[os.write(fd, data):]


def _reap(proc: subprocess.Popen) -> None:
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _own_page(request: Request) -> bool:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        return False
    origin = request.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == request.headers.get("host")


class _OwnHost:
    """Refuse any request whose Host header is not one of ours."""

    def __init__(self, app: Any, hosts: set[str]) -> None:
        self._app, self._hosts = app, {h.lower() for h in hosts}

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").lower()
            if host not in self._hosts:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await Response("Этот экран открыт только по своему адресу.", status_code=403)(scope, receive, send)
                return
        await self._app(scope, receive, send)


_FORWARDED = (b"x-forwarded-for", b"x-forwarded-host", b"forwarded", b"tailscale-user-login")
_BEFORE_PAIRING = {"/login", "/api/pair", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/icon-180.png", "/icon-96.png"}
COOKIE = "watson"
PHONE_RATE = 24_000  # of the voice sent to a phone: half of what the model gives, plenty for speech


def _cookie(headers: dict[bytes, bytes], name: str) -> str:
    for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


class _Gate:
    """At home (this machine's own address, nothing in between) everything is open, as it always was. Whatever
    came through a tunnel or under another host name is from outside: there only the pairing page is given until
    the device shows the token it got when it was paired."""

    def __init__(self, app: Any, devices: Devices | None, local_hosts: set[str] | None) -> None:
        self._app, self._devices = app, devices
        self._local = None if local_hosts is None else {h.lower() for h in local_hosts}

    def _outside(self, headers: dict[bytes, bytes]) -> bool:
        if any(name in headers for name in _FORWARDED):
            return True
        return self._local is not None and headers.get(b"host", b"").decode("latin-1").lower() not in self._local

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self._app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        outside = self._outside(headers)
        scope["watson_outside"] = outside
        scope["watson_token"] = _cookie(headers, COOKIE) if outside else ""
        if outside and not (self._devices and self._devices.known(scope["watson_token"])):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 1008})
            if scope["path"] not in _BEFORE_PAIRING:
                if scope["method"] == "GET" and scope["path"] in ("/", "/m"):
                    return await Response(status_code=302, headers={"Location": "/login"})(scope, receive, send)
                return await JSONResponse({"ok": False, "error": "Устройство не привязано."}, status_code=401)(scope, receive, send)
        await self._app(scope, receive, send)


def _device_label(agent: str) -> str:
    device = next((name for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Macintosh", "Mac"),
                                           ("Windows", "Windows"), ("Linux", "Linux")) if mark in agent), "устройство")
    browser = next((name for mark, name in (("YaBrowser", "Яндекс Браузер"), ("Firefox", "Firefox"), ("Edg", "Edge"), ("CriOS", "Chrome"),
                                            ("Chrome", "Chrome"), ("Safari", "Safari")) if mark in agent), "")
    return f"{device}, {browser}" if browser else device


class _Away:
    """Where a turn asked from a phone is answered: its own connection."""

    def __init__(self, ws: WebSocket, voice: bool) -> None:
        self._ws, self.voice, self._loop = ws, voice, asyncio.get_running_loop()

    def play(self, pcm: np.ndarray, sample_rate: int) -> None:
        asyncio.run_coroutine_threadsafe(self.send(pcm, sample_rate), self._loop)  # one loop, first come first sent

    async def send(self, pcm: np.ndarray, sample_rate: int) -> None:
        """One sentence: {"audio": rate}, then its int16 sound."""
        step = max(1, round(sample_rate / PHONE_RATE))
        cut = pcm[: len(pcm) // step * step].reshape(-1, step).mean(axis=1) if step > 1 else pcm
        sound = (np.clip(cut, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        with contextlib.suppress(Exception):  # the phone went away: the answer stays in the conversation as text
            await self._ws.send_json({"audio": sample_rate // step})
            await self._ws.send_bytes(sound)


class _Silent:
    """Where a turn asked from outside without a channel of its own goes: into the conversation only. Never aloud
    at home, where nobody asked."""

    voice = False

    def play(self, pcm: np.ndarray, sample_rate: int) -> None:
        pass


_SILENT = _Silent()
_SPOKEN_THERE = "Снаружи ответы звучат на этом устройстве, а не дома."


def build_app(hub: UiHub, loop: Any, desk: Any = None, hosts: set[str] | None = None, local_hosts: set[str] | None = None,
              devices: Devices | None = None, hear: Any = None, notifier: Notifier | None = None, speak: Any = None,
              spoken_chars: int = _MAX_TEXT * 2, usage: Any = None, wake_word: str = "ватсон",
              uploads: Uploads | None = None, dictate: Any = None) -> Any:
    """loop: the VoiceLoop (submit / answer / stop / repeat); desk: workspace.Desk (find / open); hosts: the Host
    names this server answers to (None: any, for tests); local_hosts: those of them that mean this very machine
    (None: every one); devices: who may come in from outside; hear: sound (float32, 16 kHz) -> what was said;
    notifier: notifications for the devices (None: there are none); speak: text -> (sound float32, sample rate),
    for saying an answer again on a phone (None: it cannot be); spoken_chars: how much of a text said again is
    said. By default all of it: it was cut to length when it was first said; usage: the Claude limits
    (watson.usage.Usage; None: they are not shown); wake_word: the name a phone listening hands-free waits for;
    uploads: where files sent from a phone are kept (None: nothing can be attached); dictate: sound (float32, 16 kHz)
    -> text with punctuation, for dictating into a note (None: hear is used, else there is no dictation)."""

    async def index(request: Request) -> Response:
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    async def state(request: Request) -> Response:
        return JSONResponse(hub.snapshot())

    async def events(request: Request) -> Response:
        async def stream():
            queue = hub.subscribe()
            try:
                yield f"data: {json.dumps(hub.snapshot(), ensure_ascii=False)}\n\n"
                while True:
                    try:
                        snap = await asyncio.wait_for(queue.get(), timeout=20)
                        yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                hub.unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    async def pulse(request: Request) -> Response:
        """The voice as it sounds: {"mic": 0..1} many times a second while the assistant listens, {"voice": [..],
        "step": s} once per sentence as it starts being said. Kept apart from the snapshots: they are big."""
        async def stream():
            queue = hub.pulse_subscribe()
            try:
                yield ": open\n\n"
                while True:
                    try:
                        data = await asyncio.wait_for(queue.get(), timeout=20)
                        yield f"data: {json.dumps(data)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                hub.pulse_unsubscribe(queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    async def _body(request: Request) -> dict | None:
        if not _own_page(request):
            return None
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    async def say(request: Request) -> Response:
        data = await _body(request)
        text = str((data or {}).get("text", "")).strip()
        if data is None or not text or len(text) > _MAX_TEXT:
            return JSONResponse({"ok": False}, status_code=400)
        if _home(request):
            loop.submit(text)
        else:  # the full screen opened from outside: the answer is not said in an empty house
            if notifier is not None:
                notifier.phone_asked(text)
            loop.submit(text, _SILENT)
        return JSONResponse({"ok": True})

    async def speak_again(request: Request) -> Response:
        """Say an answer once more at home, aloud. Not a new turn: nothing is asked and nothing is written down."""
        data = await _body(request)
        text = str((data or {}).get("text", "")).strip()
        if data is None or not text or len(text) > _MAX_TEXT:
            return JSONResponse({"ok": False}, status_code=400)
        if not _home(request):
            return JSONResponse({"ok": False, "error": _SPOKEN_THERE}, status_code=403)
        loop.repeat(text)
        return JSONResponse({"ok": True})

    async def usage_now(request: Request) -> Response:
        """The Claude subscription limits; ?fresh=1 asks claude again instead of the answer kept for a while."""
        if usage is None:
            return JSONResponse({"ok": False, "at": None, "items": [], "error": "Лимиты здесь не смотрят."}, status_code=404)
        got = await usage.get(fresh=request.query_params.get("fresh") == "1")
        return JSONResponse(got, headers={"Cache-Control": "no-store"})

    async def answer(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("yes"), bool):
            return JSONResponse({"ok": False}, status_code=400)
        if "id" in data:  # the button of one question (a notification's): it never answers the one asked after it
            now = hub.question
            if now is None or now.get("id") != data["id"]:
                ended = next((q for q in hub.snapshot()["asked"] if q.get("id") == data["id"]), None)
                return JSONResponse({"ok": False, "gone": True, "how": ended["how"] if ended else None})
        return JSONResponse({"ok": loop.answer(data["yes"])})

    async def stop(request: Request) -> Response:
        if await _body(request) is None:
            return JSONResponse({"ok": False}, status_code=400)
        await loop.stop()
        return JSONResponse({"ok": True})

    async def board_tile(request: Request) -> Response:
        tile = hub.board.get(request.path_params["id"])
        return JSONResponse(tile, headers={"Cache-Control": "no-store"}) if tile else JSONResponse({"ok": False}, status_code=404)

    async def board_speak(request: Request) -> Response:
        """The button on a tile: read its speech aloud at home, after whatever is being said now; pressed again while
        it is read or waits, it is not. -> {ok, reading}."""
        if await _body(request) is None:
            return JSONResponse({"ok": False}, status_code=400)
        if not _home(request):
            return JSONResponse({"ok": False, "error": _SPOKEN_THERE}, status_code=403)
        id = request.path_params["id"]
        if loop.reads(id):
            await loop.quiet(id)
            return JSONResponse({"ok": True, "reading": False})
        text = hub.board.speech(id)
        if not text:
            return JSONResponse({"ok": False, "error": "Этой плитке нечего зачитывать."}, status_code=404)
        loop.read_aloud(id, text)
        return JSONResponse({"ok": True, "reading": True})

    async def board_file(request: Request) -> Response:
        file = hub.board.file(request.path_params["id"])
        if file is None or not file.is_file():
            return JSONResponse({"ok": False}, status_code=404)
        # whatever the file is, it is opened as a document of its own: the header keeps an SVG or an HTML page from
        # running scripts on this site
        save = request.query_params.get("download") == "1"
        return FileResponse(file, filename=file.name, content_disposition_type="attachment" if save else "inline",
                            headers={"Cache-Control": "no-store", "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})

    async def upload(request: Request) -> Response:
        """A file from a phone: the body is the file itself, ?name= its name. -> {ok, path, url, name, size, image}."""
        origin = request.headers.get("origin")
        if uploads is None or request.headers.get("x-watson-upload") != "1" or (origin and urlsplit(origin).netloc != request.headers.get("host")):
            return JSONResponse({"ok": False, "error": "Сюда файлы не принимаются."}, status_code=400)
        limit = uploads.max_bytes
        try:
            if int(request.headers.get("content-length") or 0) > limit:
                raise UploadError(f"Файл больше {limit // (1024 * 1024)} МБ: не принял.")
            data = bytearray()
            async for chunk in request.stream():
                data += chunk
                if len(data) > limit:
                    raise UploadError(f"Файл больше {limit // (1024 * 1024)} МБ: не принял.")
            got = await asyncio.to_thread(uploads.save, request.query_params.get("name", ""), bytes(data))
        except UploadError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=413 if "МБ" in str(e) else 400)
        except (OSError, ValueError):
            return JSONResponse({"ok": False, "error": "Не получилось сохранить файл."}, status_code=500)
        return JSONResponse({"ok": True, **got})

    async def uploaded(request: Request) -> Response:
        file = uploads.find(request.path_params["day"], request.path_params["name"]) if uploads else None
        if file is None:
            return JSONResponse({"ok": False}, status_code=404)
        save = request.query_params.get("download") == "1"
        return FileResponse(file, filename=file.name, content_disposition_type="attachment" if save else "inline",
                            headers={"Cache-Control": "private, max-age=86400", "Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"})

    async def board_close(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("id"), str):
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": hub.board.hide(data["id"])})

    async def session_feed(request: Request) -> Response:
        got = hub.feed(request.path_params["name"])
        return JSONResponse(got, headers={"Cache-Control": "no-store"}) if got else JSONResponse({"ok": False}, status_code=404)

    async def projects(request: Request) -> Response:
        return JSONResponse(desk.find(request.query_params.get("q", "")[:80]) if desk else [])

    async def session_new(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("cwd"), str):
            return JSONResponse({"ok": False}, status_code=400)
        text = str(data.get("text", ""))[:_MAX_TEXT]
        resume = data.get("resume")
        if resume is not None:  # a session closed lately, continued: only one the home panel knows as closed
            ended = hub.ended_session(resume) if isinstance(resume, str) else None
            if ended is None or ended["cwd"] != data["cwd"] or hub.terminals is None:
                return JSONResponse({"ok": False, "error": "Эту сессию отсюда не продолжить."}, status_code=400)
        if hub.terminals is not None:  # in a terminal on the desk; without tmux, in a window of its own
            try:
                hub.open_session(data["cwd"], text, resume=resume or "")
            except TerminalError as e:
                return JSONResponse({"ok": False, "error": str(e)})
            return JSONResponse({"ok": True})
        if desk is None:
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": desk.open(data["cwd"], text)})

    async def session_adopt(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("name"), str):
            return JSONResponse({"ok": False, "error": "Не понял, какую сессию."}, status_code=400)
        try:
            await hub.adopt(data["name"], force=data.get("force") is True)
        except TerminalError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return JSONResponse({"ok": True})

    async def session_dossier(request: Request) -> Response:
        got = await hub.dossier(request.path_params["name"])
        return JSONResponse(got, headers={"Cache-Control": "no-store"}) if got else JSONResponse({"ok": False}, status_code=404)

    async def session_note(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("name"), str) or not isinstance(data.get("text"), str):
            return JSONResponse({"ok": False}, status_code=400)
        ok = hub.note(data["name"], data["text"])
        return JSONResponse({"ok": ok}, status_code=200 if ok else 400)

    async def session_note_delete(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("id"), str):
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": hub.drop_note(data["id"])})

    async def session_summary(request: Request) -> Response:
        data = await _body(request)
        if data is None or not isinstance(data.get("name"), str):
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": hub.resummarise(data["name"])})

    async def static(request: Request) -> Response:
        file = (STATIC / request.path_params["path"]).resolve()
        vendored = file.is_relative_to(STATIC / "vendor")
        if not (vendored or file.is_relative_to(STATIC / "app")) or not file.is_file():
            return JSONResponse({"ok": False}, status_code=404)
        return FileResponse(file, headers={"Cache-Control": "public, max-age=86400" if vendored else "no-store"})

    def desk_action(act: Any) -> Any:
        async def handler(request: Request) -> Response:
            data = await _body(request)
            if data is None:
                return JSONResponse({"ok": False}, status_code=400)
            try:
                result = act(data)
            except (KeyError, TypeError, AttributeError):
                return JSONResponse({"ok": False}, status_code=400)
            return JSONResponse(result if isinstance(result, dict) else {"ok": bool(result)})
        return handler

    def close_panel(data: dict) -> bool:
        return hub.close_panel(str(data["panel"]))  # on this desk only; a tile closed on its last desk leaves the board

    terms = hub.terminals

    async def term_new(request: Request) -> Response:
        data = await _body(request)
        if data is None or terms is None:
            return JSONResponse({"ok": False, "error": "Терминалы выключены."}, status_code=400)
        try:
            id = terms.create(str(data.get("cwd") or ""), str(data.get("host") or ""), str(data.get("title") or ""))
        except TerminalError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        hub.desks.open(f"term:{id}", data.get("near") if isinstance(data.get("near"), str) else None, str(data.get("side") or "tab"))
        return JSONResponse({"ok": True, "id": id})

    async def term_kill(request: Request) -> Response:
        data = await _body(request)
        if data is None or terms is None or not isinstance(data.get("id"), str):
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": terms.kill(data["id"])})

    async def term_hosts(request: Request) -> Response:
        return JSONResponse(terms.hosts() if terms else [], headers={"Cache-Control": "no-store"})

    async def term_ws(ws: WebSocket) -> None:
        origin = ws.headers.get("origin")
        if not origin or urlsplit(origin).netloc != ws.headers.get("host"):
            await ws.close(code=1008)
            return
        await ws.accept()
        id = ws.path_params["id"]
        if terms is None or not terms.exists(id):
            await ws.close(code=TERM_GONE)
            return
        ended = False
        try:
            ended = await _attach(ws, terms.attach(id))
        except WebSocketDisconnect:
            return
        if ended:
            terms.refresh()
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await ws.close(code=TERM_GONE if not terms.exists(id) else 1012)

    def _home(request: Request) -> bool:
        return not request.scope.get("watson_outside")

    async def where(request: Request) -> Response:
        """Whether this screen is at home ({"away": false}: the house hears and speaks) or outside (true: it talks
        over the phone's channel, and the answers sound here)."""
        return JSONResponse({"away": not _home(request)}, headers={"Cache-Control": "no-store"})

    async def login(request: Request) -> Response:
        return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-store"})

    async def phone(request: Request) -> Response:
        return FileResponse(STATIC / "phone.html", headers={"Cache-Control": "no-store"})

    async def manifest(request: Request) -> Response:
        return FileResponse(STATIC / "app" / "manifest.webmanifest", media_type="application/manifest+json")

    async def icon(request: Request) -> Response:
        return FileResponse(STATIC / "app" / f"icon-{request.path_params['size']}.png", headers={"Cache-Control": "public, max-age=86400"})

    async def pair(request: Request) -> Response:
        data = await _body(request)
        token = devices.pair(str((data or {}).get("code", "")), _device_label(request.headers.get("user-agent", ""))) if devices and data else None
        if token is None:
            return JSONResponse({"ok": False, "error": "Код не подошёл или устарел. Попроси новый на домашнем экране."}, status_code=400)
        answer = JSONResponse({"ok": True})
        # Lax, not Strict: an installed app is opened by the system, which a browser counts as coming from another
        # site, and a Strict cookie is withheld from that first request. Requests that change anything are POSTs
        # checked for their Origin, so Lax gives nothing away.
        answer.set_cookie(COOKIE, token, max_age=365 * 86400, httponly=True, secure=True, samesite="lax", path="/")
        return answer

    async def signout(request: Request) -> Response:
        if await _body(request) is None:
            return JSONResponse({"ok": False}, status_code=400)
        gone = _device(request.scope)
        ok = bool(devices) and devices.forget_token(request.scope.get("watson_token") or "")
        if ok and notifier is not None:
            notifier.push.forget_device(gone)
        answer = JSONResponse({"ok": ok})
        answer.delete_cookie(COOKIE, path="/")
        return answer

    async def devices_code(request: Request) -> Response:
        if not _home(request) or devices is None:
            return JSONResponse({"ok": False, "error": "Привязать устройство можно только с домашнего экрана."}, status_code=403)
        if await _body(request) is None:
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": True, "code": devices.new_code(), "seconds": CODE_S, "address": hub.remote})

    async def devices_list(request: Request) -> Response:
        if not _home(request) or devices is None:
            return JSONResponse({"ok": False}, status_code=403)
        return JSONResponse(devices.listing(), headers={"Cache-Control": "no-store"})

    async def devices_forget(request: Request) -> Response:
        if not _home(request) or devices is None:
            return JSONResponse({"ok": False}, status_code=403)
        data = await _body(request)
        if data is None or not isinstance(data.get("id"), str):
            return JSONResponse({"ok": False}, status_code=400)
        ok = devices.forget(data["id"])
        if ok and notifier is not None:
            notifier.push.forget_device(data["id"])
        return JSONResponse({"ok": ok})

    def _device(scope: Any) -> str:
        """Whose request this is: a paired device, or a browser on this very machine."""
        if not scope.get("watson_outside"):
            return HOME
        return devices.id_of(scope.get("watson_token") or "") if devices else ""

    async def sw(request: Request) -> Response:
        # served from the root: a service worker governs only the paths under its own
        return FileResponse(STATIC / "app" / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-store"})

    async def push_key(request: Request) -> Response:
        if notifier is None:
            return JSONResponse({"ok": False}, status_code=404)
        return JSONResponse({"ok": True, "key": notifier.push.public_key}, headers={"Cache-Control": "no-store"})

    async def push_subscribe(request: Request) -> Response:
        """The browser's subscription, as its own toJSON gives it. Answered with a first notification, so that
        whoever has just switched them on sees at once that they arrive."""
        data = await _body(request)
        device = _device(request.scope)
        keys = (data or {}).get("keys")
        if notifier is None or data is None or not device or not isinstance(keys, dict):
            return JSONResponse({"ok": False}, status_code=400)
        endpoint = str(data.get("endpoint") or "")
        if not notifier.push.subscribe(device, endpoint, str(keys.get("p256dh") or ""), str(keys.get("auth") or "")):
            return JSONResponse({"ok": False, "error": "Браузер дал адрес уведомлений, который я не знаю."}, status_code=400)
        if data.get("hello") is True:
            sent = await notifier.push.notify("Ватсон", "Уведомления включены. Сюда придёт ответ, когда экран погашен.",
                                              "watson-hello", only={device})
            if not 200 <= sent.get(device, 0) < 300:
                return JSONResponse({"ok": False, "error": "Подписка сохранена, но пробное уведомление не ушло: "
                                     + ("нет связи с сервисом уведомлений." if not sent.get(device) else f"сервис ответил {sent[device]}.")})
        return JSONResponse({"ok": True})

    async def push_unsubscribe(request: Request) -> Response:
        data = await _body(request)
        if notifier is None or data is None or not isinstance(data.get("endpoint"), str):
            return JSONResponse({"ok": False}, status_code=400)
        device = _device(request.scope)
        mine = notifier.push.subscribed(device, data["endpoint"])  # a device takes off only its own
        return JSONResponse({"ok": mine and notifier.push.unsubscribe(data["endpoint"])})

    async def phone_ws(ws: WebSocket) -> None:
        """The phone's own channel. From it: a text frame {"say": text, "voice": bool} is a typed request, a binary
        frame is what was said while the button was held (int16, 16 kHz). To it: {"heard": text} for what was made
        out, then {"audio": rate} and a binary frame of int16 sound for every sentence of the answer.

        {"speak": text, "id": n} asks to say an answer again: its sound comes the same way, then {"spoken": n}.
        It is not a turn: nothing is asked, nothing is written into the conversation. Every such frame drops what
        is left unsaid of the one before it, so an empty text only hushes.

        {"wake": n} says the next binary frame is a phrase the phone overheard while listening hands-free for the
        name. Only a phrase that calls the assistant becomes a turn (what was said after the name); the answer is
        {"wake": n, "rest": text} — null: not called, nothing done; "": the name alone, the phone records the
        request next; else: the request, already taken. What was overheard is not kept or written anywhere."""
        origin = ws.headers.get("origin")
        if not origin or urlsplit(origin).netloc != ws.headers.get("host"):
            await ws.close(code=1008)
            return
        await ws.accept()

        async def push_state() -> None:
            """The state goes down this same channel, and a ping when nothing changes: the phone sees a dead
            connection by the silence and reconnects, instead of showing a state long gone."""
            queue, last = hub.subscribe(), None
            try:
                while True:
                    state = hub.snapshot()["state"] if last is None else None
                    if state is None:
                        try:
                            state = (await asyncio.wait_for(queue.get(), _PHONE_PING_S))["state"]
                        except asyncio.TimeoutError:
                            await ws.send_json({"ping": 1})
                            continue
                    if state != last:
                        last = state
                        await ws.send_json({"state": state})
            except Exception:
                return
            finally:
                hub.unsubscribe(queue)

        pusher = asyncio.create_task(push_state())
        device = _device(ws.scope)
        again: asyncio.Task | None = None  # the answer being said again on this phone
        overheard: int | None = None  # the next binary frame is a phrase overheard while waiting for the name
        attached: list[Path] = []  # files for the next spoken request: {"files": [...]} came before its sound

        def files_of(given: Any) -> list[Path]:
            """The files a phone attaches: only those it sent itself, at most ten."""
            if uploads is None or not isinstance(given, list):
                return []
            found = [uploads.owns(p) for p in given[:10] if isinstance(p, str)]
            return [f for f in found if f is not None]

        def ask(text: str, away: _Away) -> None:
            if notifier is not None:
                notifier.phone_asked(text)
            loop.submit(text, away)

        async def called(sound: np.ndarray) -> str | None:
            """A phrase overheard hands-free: None unless it starts with the name; else the request after the name,
            which is asked at once when there is one."""
            if hear is None or not 1600 <= len(sound) <= 16000 * _MAX_OVERHEARD_S:
                return None
            try:
                text = str(await asyncio.to_thread(hear, sound)).strip()
            except Exception:
                return None  # the phone keeps listening; a broken ear shows on the next press of the button
            rest = after_wake_word(text, wake_word)
            if rest:
                rest = rest[:_MAX_TEXT]
                await ws.send_json({"heard": rest})  # as if the button had been pressed: the page knows this one
                ask(rest, _Away(ws, True))
            return rest

        async def say_again(text: str, mark: Any) -> None:
            away, chunker = _Away(ws, True), SentenceChunker(spoken_chars)
            try:
                for sentence in chunker.feed(text) + chunker.flush():
                    pcm, sample_rate = await asyncio.to_thread(speak, sentence)  # slow: the channel must stay open to a hush
                    if len(pcm):
                        await away.send(pcm, sample_rate)  # awaited, not queued: header, sound and "spoken" stay in order
            except asyncio.CancelledError:
                raise
            except Exception as e:
                with contextlib.suppress(Exception):
                    await ws.send_json({"error": f"Не получилось озвучить: {e}"[:200]})
                return
            with contextlib.suppress(Exception):
                await ws.send_json({"spoken": mark})

        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                if message.get("bytes") is not None:
                    raw = message["bytes"]
                    sound = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32767.0
                    if overheard is not None:
                        mark, overheard = overheard, None
                        await ws.send_json({"wake": mark, "rest": await called(sound)})
                        continue
                    text = ""
                    if hear is not None and 1600 <= len(sound) <= 16000 * 90:  # a tenth of a second is a slip of the finger
                        try:
                            text = str(await asyncio.to_thread(hear, sound)).strip()
                        except Exception as e:
                            await ws.send_json({"error": f"Не получилось распознать: {e}"[:200]})
                            continue
                    files, attached = attached, []
                    await ws.send_json({"heard": text})
                    if text or files:
                        ask(with_files(text[:_MAX_TEXT], files), _Away(ws, True))
                elif message.get("text"):
                    try:
                        data = json.loads(message["text"])
                        if isinstance(data, dict) and data.get("stop") is True:
                            await loop.stop()
                            continue
                        if "files" in data and "say" not in data:  # what the next spoken request carries
                            attached = files_of(data["files"])
                            continue
                        if "wake" in data:
                            overheard = data["wake"] if isinstance(data["wake"], int) else 0
                            continue
                        if isinstance(data.get("news_seen"), int):  # the phone has shown the news up to this one
                            if notifier is not None:
                                notifier.news_seen(data["news_seen"])
                            continue
                        if isinstance(data.get("visible"), bool):  # the app came to the screen or left it
                            if notifier is not None and device:
                                notifier.presence(id(ws), device, data["visible"])
                            continue
                        if "speak" in data:
                            if again is not None:
                                again.cancel()
                            text, again = str(data["speak"] or "").strip(), None
                            if not text or len(text) > _MAX_TEXT:
                                continue
                            if speak is None:
                                await ws.send_json({"error": "Озвучка сейчас недоступна."})
                                continue
                            mark = data.get("id") if isinstance(data.get("id"), int) else None
                            again = asyncio.create_task(say_again(text, mark))
                            continue
                        text, voice = str(data["say"]).strip(), data.get("voice") is True
                        files = files_of(data.get("files"))
                    except (ValueError, TypeError, KeyError, AttributeError):
                        continue
                    if (text or files) and len(text) <= _MAX_TEXT:
                        ask(with_files(text, files), _Away(ws, voice))
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            pusher.cancel()
            if again is not None:
                again.cancel()
            if notifier is not None:
                notifier.presence(id(ws), device, False)

    # ---- the notes panel ----------------------------------------------------------------------------------------
    book = hub.notebook
    dictate = dictate or hear

    def _note_id(data: dict | None) -> str | None:
        return data["id"] if data is not None and isinstance(data.get("id"), str) else None

    def _note_answer(act: Any) -> Response:
        try:
            got = act()
        except NotebookError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        except Conflict as c:
            return JSONResponse({"ok": False, "conflict": True, "note": c.note}, status_code=409)
        return JSONResponse({"ok": True, "note": got} if got is not None else {"ok": False, "error": "Такой заметки нет."},
                            status_code=200 if got is not None else 404)

    async def notes_list(request: Request) -> Response:
        q = request.query_params
        try:
            offset, limit = int(q.get("offset", 0)), int(q.get("limit", 50))
        except ValueError:
            offset, limit = 0, 50
        return JSONResponse(book.search(q.get("q", "")[:200], offset, limit), headers={"Cache-Control": "no-store"})

    async def notes_get(request: Request) -> Response:
        note = book.get(request.path_params["id"])
        return JSONResponse(note, headers={"Cache-Control": "no-store"}) if note else JSONResponse({"ok": False}, status_code=404)

    async def notes_new(request: Request) -> Response:
        data = await _body(request)
        if data is None:
            return JSONResponse({"ok": False}, status_code=400)
        return _note_answer(lambda: book.create(str(data.get("title") or ""), data.get("doc"), str(data.get("text") or "")))

    async def notes_save(request: Request) -> Response:
        data = await _body(request)
        id = _note_id(data)
        if id is None or not isinstance(data.get("base"), int):
            return JSONResponse({"ok": False}, status_code=400)
        title = data.get("title")
        return _note_answer(lambda: book.save(id, data["base"], data.get("doc"), title if isinstance(title, str) else None))

    async def notes_rename(request: Request) -> Response:
        data = await _body(request)
        id = _note_id(data)
        if id is None:
            return JSONResponse({"ok": False}, status_code=400)
        return _note_answer(lambda: book.rename(id, str(data.get("title") or "")))

    async def notes_pin(request: Request) -> Response:
        data = await _body(request)
        id = _note_id(data)
        if id is None:
            return JSONResponse({"ok": False}, status_code=400)
        return _note_answer(lambda: book.pin(id, data.get("pinned") is True))

    async def notes_delete(request: Request) -> Response:
        id = _note_id(await _body(request))
        if id is None:
            return JSONResponse({"ok": False}, status_code=400)
        return JSONResponse({"ok": book.delete(id)})

    async def notes_restore(request: Request) -> Response:
        id = _note_id(await _body(request))
        if id is None:
            return JSONResponse({"ok": False}, status_code=400)
        return _note_answer(lambda: book.restore(id))

    def _raw_allowed(request: Request) -> bool:
        """A body that is not JSON (a picture, a sound) comes only from our own page: it sets a header no form can."""
        origin = request.headers.get("origin")
        return request.headers.get("x-watson-upload") == "1" and not (origin and urlsplit(origin).netloc != request.headers.get("host"))

    async def _raw(request: Request, limit: int) -> bytes | None:
        if int(request.headers.get("content-length") or 0) > limit:
            return None
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > limit:
                return None
        return bytes(data)

    async def notes_image(request: Request) -> Response:
        if not _raw_allowed(request):
            return JSONResponse({"ok": False, "error": "Сюда файлы не принимаются."}, status_code=400)
        data = await _raw(request, 15 * 1024 * 1024)
        if data is None:
            return JSONResponse({"ok": False, "error": "Картинка больше 15 МБ."}, status_code=413)
        try:
            name = await asyncio.to_thread(book.save_image, data)
        except NotebookError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        except OSError:
            return JSONResponse({"ok": False, "error": "Не получилось сохранить картинку."}, status_code=500)
        return JSONResponse({"ok": True, "url": f"/api/notes/images/{name}"})

    async def notes_image_file(request: Request) -> Response:
        file = book.image(request.path_params["name"])
        if file is None:
            return JSONResponse({"ok": False}, status_code=404)
        return FileResponse(file, media_type=IMAGE_TYPES[file.suffix[1:]],
                            headers={"Cache-Control": "private, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "sandbox"})

    async def notes_dictate(request: Request) -> Response:
        """A piece of dictation: the body is the sound (int16, 16 kHz). -> {ok, text}. Nothing of it reaches the
        assistant: it is only written where the cursor is."""
        if dictate is None:
            return JSONResponse({"ok": False, "error": "Распознавание речи здесь не работает."}, status_code=400)
        if not _raw_allowed(request):
            return JSONResponse({"ok": False}, status_code=400)
        data = await _raw(request, 16000 * 2 * _MAX_DICTATED_S)
        if data is None:
            return JSONResponse({"ok": False, "error": "Слишком длинный кусок."}, status_code=413)
        sound = np.frombuffer(data[: len(data) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
        if len(sound) < 3200:  # a fifth of a second: nothing was said
            return JSONResponse({"ok": True, "text": ""})
        try:
            text = str(await asyncio.to_thread(dictate, sound)).strip()
        except Exception:  # the models' process restarting: the page says so and keeps the dictation going
            return JSONResponse({"ok": False, "error": "Распознавание не ответило."}, status_code=503)
        return JSONResponse({"ok": True, "text": text})

    async def notes_dictating(request: Request) -> Response:
        """The page dictates and says so every few seconds: meanwhile what the microphone at home hears is not a
        word to the assistant (the user is speaking to the note). Away from home there is nothing to quiet."""
        data = await _body(request)
        if data is None:
            return JSONResponse({"ok": False}, status_code=400)
        deafen = getattr(loop, "deafen", None)
        if _home(request) and deafen is not None:
            deafen(_DEAF_S if data.get("on") is True else 0.0)
        return JSONResponse({"ok": True})

    desks = hub.desks
    desk_routes = {
        "open": lambda d: desks.open(str(d["panel"]), d.get("near"), str(d.get("side") or "tab")),
        "close": close_panel,
        "stage": lambda d: desks.set_stage(d["stage"]),
        "switch": lambda d: desks.switch(str(d["name"])),
        "new": lambda d: {"ok": True, "name": desks.create(str(d.get("title") or ""))},
        "rename": lambda d: desks.rename(str(d["name"]), str(d["title"])),
        "remove": lambda d: desks.remove(str(d["name"])),
    }

    app = Starlette(routes=[
        *[Route(f"/api/desk/{name}", desk_action(act), methods=["POST"]) for name, act in desk_routes.items()],
        Route("/static/{path:path}", static),
        Route("/", index), Route("/api/state", state), Route("/api/events", events), Route("/api/pulse", pulse),
        Route("/api/where", where),
        Route("/login", login), Route("/m", phone), Route("/manifest.webmanifest", manifest), Route("/icon-{size:int}.png", icon),
        Route("/api/pair", pair, methods=["POST"]), Route("/api/signout", signout, methods=["POST"]),
        Route("/api/devices", devices_list), Route("/api/devices/code", devices_code, methods=["POST"]),
        Route("/api/devices/forget", devices_forget, methods=["POST"]), WebSocketRoute("/api/phone/ws", phone_ws),
        Route("/sw.js", sw), Route("/api/push/key", push_key),
        Route("/api/push/subscribe", push_subscribe, methods=["POST"]),
        Route("/api/push/unsubscribe", push_unsubscribe, methods=["POST"]),
        Route("/api/phone/upload", upload, methods=["POST"]), Route("/api/uploads/{day}/{name}", uploaded),
        Route("/api/say", say, methods=["POST"]), Route("/api/answer", answer, methods=["POST"]),
        Route("/api/stop", stop, methods=["POST"]), Route("/api/speak", speak_again, methods=["POST"]),
        Route("/api/usage", usage_now),
        Route("/api/session/new", session_new, methods=["POST"]),
        Route("/api/session/adopt", session_adopt, methods=["POST"]), Route("/api/session/{name}/feed", session_feed),
        Route("/api/session/note", session_note, methods=["POST"]),
        Route("/api/session/note/delete", session_note_delete, methods=["POST"]),
        Route("/api/session/summary", session_summary, methods=["POST"]),
        Route("/api/session/{name}/dossier", session_dossier),
        Route("/api/projects", projects),
        Route("/api/term/new", term_new, methods=["POST"]), Route("/api/term/kill", term_kill, methods=["POST"]),
        Route("/api/term/hosts", term_hosts), WebSocketRoute("/api/term/{id}/ws", term_ws),
        Route("/api/board/close", board_close, methods=["POST"]),
        Route("/api/board/{id}/speak", board_speak, methods=["POST"]),
        Route("/api/board/{id}", board_tile), Route("/api/board/{id}/file", board_file),
        Route("/api/notes", notes_list), Route("/api/notes/new", notes_new, methods=["POST"]),
        Route("/api/notes/save", notes_save, methods=["POST"]), Route("/api/notes/rename", notes_rename, methods=["POST"]),
        Route("/api/notes/pin", notes_pin, methods=["POST"]), Route("/api/notes/delete", notes_delete, methods=["POST"]),
        Route("/api/notes/restore", notes_restore, methods=["POST"]), Route("/api/notes/image", notes_image, methods=["POST"]),
        Route("/api/notes/images/{name}", notes_image_file), Route("/api/notes/dictate", notes_dictate, methods=["POST"]),
        Route("/api/notes/dictating", notes_dictating, methods=["POST"]), Route("/api/notes/{id}", notes_get),
    ])
    app = _Gate(app, devices, local_hosts)
    return _OwnHost(app, hosts) if hosts else app


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):  # Ctrl+C belongs to the voice loop, not to the web server
        yield


def tailscale_name() -> str:
    """This machine's name in the user's Tailscale network (my-pc.something.ts.net), '' when there is none."""
    try:
        got = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=5)
        return str(json.loads(got.stdout)["Self"]["DNSName"]).rstrip(".").lower() if got.returncode == 0 else ""
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return ""


async def serve(hub: UiHub, loop: Any, host: str, port: int, on_error: Any = None, desk: Any = None,
                devices: Devices | None = None, hear: Any = None, remote_hosts: list[str] | None = None,
                notifier: Notifier | None = None, speak: Any = None, usage: Any = None, wake_word: str = "ватсон",
                uploads: Uploads | None = None, dictate: Any = None) -> None:
    """A screen that cannot start (the port is taken) is reported and skipped: the voice goes on without it.
    remote_hosts: the names under which the screen is reached from outside (through a tunnel that ends on this
    machine); whoever comes under them must be a paired device. speak: text -> (sound, sample rate), see build_app; usage: the Claude limits."""
    local = {f"{name}:{port}" for name in {host, "127.0.0.1", "localhost"}}
    outside = {h.lower() for h in remote_hosts or [] if h}
    if outside:
        hub.remote = "https://" + sorted(outside)[0]
    app = build_app(hub, loop, desk, local | outside, local_hosts=local, devices=devices, hear=hear, notifier=notifier,
                    speak=speak, usage=usage, wake_word=wake_word, uploads=uploads, dictate=dictate)
    config = uvicorn.Config(app, host=host, port=port, log_level="critical", access_log=False)
    try:
        await _Server(config).serve()
    except (SystemExit, OSError):  # uvicorn exits the process when it cannot bind
        if on_error:
            on_error(f"Экран не открылся: адрес {host}:{port} занят. Возможно, уже запущен другой Ватсон.")
