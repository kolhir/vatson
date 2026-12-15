"""`python -m watson` — wire the real microphone, models and Claude session into the voice loop."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import functools
import json
import os
import shutil
import sys
import time
import warnings
from dataclasses import replace
from typing import Any
from pathlib import Path

from watson.config import Config, load_config

ROOT = Path(__file__).resolve().parent.parent
_LABELS = {"state": "·", "heard": "ты>", "said": "он>", "tool": "  инструмент:", "error": "ОШИБКА:",
           "timing": "  задержка:", "info": "", "wake": "  имя не подтвердилось, услышал:",
           "level": "  громкость речи:", "event": "событие>", "ask": "  спрашиваю, потому что:",
           "notice": "заметка>"}


class Log:
    def __init__(self, log_dir: str) -> None:
        directory = Path(log_dir)
        directory.mkdir(parents=True, exist_ok=True)
        self.sinks: list = []  # others who want every line: the screen
        self._file = (directory / f"{dt.date.today().isoformat()}.log").open("a", encoding="utf-8")

    def __call__(self, kind: str, text: str) -> None:
        for sink in self.sinks:
            sink(kind, text)
        line = f"{dt.datetime.now():%H:%M:%S} {_LABELS.get(kind, kind)} {text}"
        print(line, flush=True)
        self._file.write(line + "\n")
        self._file.flush()


RESTART = ROOT / "ui" / "restart.json"  # what one run hands over to the next when it restarts itself
_HANDOVER_S = 300


def _handover() -> dict:
    """What the previous run left when it restarted itself a moment ago: the conversation and what it watched."""
    try:
        left = json.loads(RESTART.read_text("utf-8"))
        RESTART.unlink()
    except (OSError, ValueError):
        return {}
    fresh = isinstance(left, dict) and time.time() - float(left.get("at") or 0) < _HANDOVER_S
    return left if fresh else {}


def _fail(message: str) -> "SystemExit":
    print(f"Не могу запуститься: {message}", file=sys.stderr)
    return SystemExit(1)


def _preflight() -> None:
    for tool in ("parec", "pacat"):
        if shutil.which(tool) is None:
            raise _fail(f"не найден {tool} (нужен PipeWire/PulseAudio).")
    if shutil.which("claude") is None:
        raise _fail("не найден Claude Code (команда claude).")
    import ctranslate2

    if ctranslate2.get_cuda_device_count() == 0:
        raise _fail("видеокарта с CUDA недоступна, распознавание речи не запустится.")


async def _run(cfg: Config, check_only: bool) -> bool:
    """True: the code has changed and the assistant should be started again."""
    from watson.audio_io import EchoCancel, MicStream, Player, mic_overloaded
    from watson.brain import Brain, BrainError, quick_answer
    from watson.loop import State, VoiceLoop
    from watson.models import ModelsError, ensure
    from watson.stt import Transcriber, build_vocabulary
    from watson.tts import MODELS_DIR, Speaker
    from watson.board import Board, adopt_notes
    from watson.browser import Browser
    from watson.telegram import mcp_server as telegram_server
    from watson.screen import Screen, screen_server
    from watson.desks import Desks
    from watson.dossier import Notes, Summaries, ask_claude
    from watson.notebook import Notebook
    from watson.usage import Usage, read_usage
    from watson.terminals import Terminals
    from watson.ui import UiHub
    from watson.asks import Answer, Asks
    from watson.vad import Vad
    from watson.sessions import SessionWatcher
    from watson.wake import VoskSpotter, WakeDetector

    log = Log(cfg.log_dir)
    (ROOT / "ui" / "summaries").mkdir(parents=True, exist_ok=True)  # the summary requests run there, outside any project
    summaries = Summaries(ROOT / "ui" / "summaries", functools.partial(ask_claude, cwd=str(ROOT / "ui" / "summaries")))
    usage = Usage(functools.partial(read_usage, cwd=str(ROOT / "ui" / "summaries")))  # outside any project, like the summaries
    hub = UiHub(board=Board(ROOT / "ui" / "board.json"), desks=Desks(ROOT / "ui" / "desks.json"),
                terminals=Terminals(ROOT / "ui" / "terminals.json") if shutil.which("tmux") else None,
                notes=Notes(ROOT / "ui" / "notes.json"), summaries=summaries, ended_path=ROOT / "ui" / "ended.json",
                notebook=Notebook(ROOT / "ui" / "notebook"))
    hub.projects_root = Path(cfg.projects_root).expanduser()  # a folder right under it is a project with a desk of its own
    adopt_notes(ROOT / "ui" / "layout.json", hub.board)
    log.sinks.append(hub.log)
    notifier = None
    if cfg.ui:  # the phones are reached through the screen's server: without it there is nobody to notify
        from watson.push import Notifier, Push

        notifier = Notifier(Push(ROOT / "ui" / "push.json"), log, entry=hub.last_entry)
        log.sinks.append(notifier.on_log)
        hub.on_sessions = notifier.sessions  # a session that stopped while the user is away goes to his phone
        notifier.on_news = hub.news
    name = cfg.wake_word.capitalize()
    if cfg.tts_engine != "silero":
        raise _fail(f"голосовой движок {cfg.tts_engine!r} не поддерживается, есть только silero.")
    try:  # the models live in a process of their own and stay loaded while the assistant restarts itself
        models = ensure({"stt": cfg.stt_model, "tts": cfg.tts_model, "accentor": cfg.tts_accentor}, log,
                        linger_s=cfg.models_linger_s)
    except ModelsError as e:
        raise _fail(f"модели не загрузились ({e}). Подробности в logs/models.log.") from None
    stt = Transcriber(models, [name, *build_vocabulary(cfg.projects_root, cfg.stt_terms)])
    wake = WakeDetector(VoskSpotter(MODELS_DIR / "vosk", cfg.wake_word), stt.hear, cfg.wake_word,
                        on_reject=lambda heard: on_reject(heard))
    speaker = Speaker(models, cfg.tts_voice, cfg.tts_model, cfg.tts_rate, cfg.tts_pitch, cfg.tts_preset)
    loop_ref: list[VoiceLoop] = []

    def on_reject(heard: str) -> None:
        # While it speaks the raw microphone hears its own voice all the time: expected, not worth a line each.
        if not loop_ref or loop_ref[0].state is not State.SPEAKING:
            log("wake", f"«{heard.strip()}»")

    def user_away() -> bool:
        """The user's last word came from a phone: questions go there, and the news too."""
        return notifier is not None and notifier.push.away

    async def put(spoken: str, strict: bool, explain: Any, remote: bool, wait_s: float) -> str:
        return await loop_ref[0].ask(spoken, strict, explain, remote, wait_s)

    asks = Asks(put, user_away, log)  # one question at a time; the others wait, on the screens too
    asks.on_change = hub.questions
    if notifier is not None:
        asks.on_put, asks.on_end = notifier.question_put, notifier.question_ended

    async def confirm(spoken: str, strict: bool = True, explain=None) -> Answer:
        return await asks.ask(spoken, strict, explain)

    watcher = SessionWatcher(lambda text, short: loop_ref[0].event(text, watcher.current, short) if loop_ref else None)
    watcher.on_pending = hub.pending_sessions  # the block «Ждут тебя» on the home panel
    left = {} if check_only else _handover()
    watcher.restore(left.get("watched"))
    hub.pending_sessions(watcher.pending())
    hub.restore_entries(left.get("entries"))

    def on_tool(name: str, tool_input: dict) -> None:
        detail = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("to") or tool_input.get("title") or \
            tool_input.get("id") or ""
        log("tool", f"{name} {str(detail)[:140]}".strip())
        watcher.on_tool(name, tool_input)  # a session written to, by any means, is followed

    log("info", "Подключаюсь к Claude…")
    try:
        def on_ask(tool: str, tool_input: dict, reason: str) -> None:
            detail = str(tool_input.get("command") or tool_input.get("message") or "")[:1500]
            log("ask", f"{reason} | {tool} {detail}".strip())

        def servers() -> dict | None:
            """The screen and the assistant's own browser (both need the screen to show the user anything), and the
            user's Telegram (it stands alone: until he signs in, its tools say how)."""
            found: dict = {}
            if cfg.ui:
                browser = Browser(cfg.browser_command, cfg.browser_profile, cfg.browser_port) if cfg.browser else None
                found["screen"] = screen_server(Screen(hub, browser, notifier))
                if browser is not None:
                    found["browser"] = browser.mcp_server(cfg.browser_output)
            if cfg.telegram:
                found["telegram"] = telegram_server(cfg.telegram_home)
            return found or None

        def on_memory(memory: dict) -> None:
            hub.memory(memory["tokens"], memory["compacting"])
            if memory["compacting"]:
                log("info", "Сжимаю память разговора…")
            elif memory["compacted"] is not None:
                log("info", f"Память разговора сжата (было {memory['compacted'] // 1000}k токенов).")

        def on_unasked(said: str) -> None:
            """A turn the session took on its own (a background agent finished): nobody asked, so it is announced."""
            if loop_ref:
                loop_ref[0].announce(said)

        memory_args = dict(compact_window=cfg.compact_window, idle_compact_tokens=cfg.idle_compact_tokens,
                           on_memory=on_memory, on_unasked=on_unasked)
        brain = Brain(cfg.brain_cwd, confirm, on_tool, model=cfg.brain_model or None, effort=cfg.brain_effort or None,
                      name=cfg.wake_word, on_ask=on_ask, explainer=quick_answer,
                      mcp_servers=servers(), **memory_args,
                      resume=left.get("session") if isinstance(left.get("session"), str) else None)
        try:
            await brain.__aenter__()
        except BrainError:
            if not left.get("session"):
                raise
            log("info", "Прежний разговор продолжить не вышло, начинаю новый.")
            brain = Brain(cfg.brain_cwd, confirm, on_tool, model=cfg.brain_model or None, effort=cfg.brain_effort or None,
                          name=cfg.wake_word, on_ask=on_ask, explainer=quick_answer,
                          mcp_servers=servers(), **memory_args)
            await brain.__aenter__()
    except BrainError as e:
        raise _fail(f"нет связи с Claude ({e}). Проверь логин и прокси.") from None
    try:
        async with contextlib.AsyncExitStack() as stack:
            source, sink = cfg.input_device, cfg.output_device
            if cfg.echo_cancel:
                source, sink = await stack.enter_async_context(EchoCancel(source, sink))
                if source != EchoCancel.SOURCE:
                    log("info", "Эхоподавление не включилось: перебить на полуслове будет трудно.")
            player = Player(sink)
            cancelled = source == EchoCancel.SOURCE
            mic = await stack.enter_async_context(MicStream(source, barge=cancelled, barge_device=cfg.input_device))
            try:
                first = [await asyncio.wait_for(anext(mic.frames()), timeout=5) for _ in range(12)]
            except (RuntimeError, asyncio.TimeoutError) as e:
                raise _fail(f"микрофон не отвечает ({e}).") from None
            if mic_overloaded(first):
                log("error", "микрофон перегружен, я почти ничего не разберу. Убавь его громкость: "
                             "pactl set-source-volume @DEFAULT_SOURCE@ 35%")
            if check_only:
                log("info", "Проверка пройдена: модели, микрофон и Claude на месте.")
                return False
            loop = VoiceLoop(cfg, mic, wake, Vad(), stt, speaker, player, brain, log)
            loop_ref.append(loop)
            for item in left.get("events") or []:  # news the previous run had no time to tell
                if isinstance(item, list) and len(item) == 2:
                    loop.event(str(item[0]), watcher.current, str(item[1]))
            loop.user_away = user_away
            loop.on_reading = hub.reading
            loop.on_mic, loop.on_voice = hub.mic, hub.voice  # the home panel moves with the voice
            await player.play(*speaker.synth("Обновился." if left else f"{name} на связи."))
            await asyncio.sleep(0.3)  # let the room go quiet
            await mic.flush()  # the greeting itself must not be taken for speech
            log("info", f"Слушаю. Скажи «{name}». Ctrl+C — выход.")
            side = [asyncio.create_task(watcher.run())]
            if cfg.ui:
                from watson.devices import Devices
                from watson.uploads import Uploads
                from watson.web import serve, tailscale_name
                from watson.workspace import Desk

                outside = [tailscale_name() if h == "auto" else h for h in cfg.ui_remote_hosts]
                phone_ears = Transcriber(models, [name, *build_vocabulary(cfg.projects_root, cfg.stt_terms)])  # its own: the loop's keeps state per phrase
                # dictation into a note: punctuated text as it was said, not a request to the assistant
                note_ears = Transcriber(models, build_vocabulary(cfg.projects_root, cfg.stt_terms), lead="Диктовка заметки, с пунктуацией.")

                side += [asyncio.create_task(hub.run()), asyncio.create_task(
                    serve(hub, loop, cfg.ui_host, cfg.ui_port, on_error=lambda text: log("error", text),
                          desk=Desk(root=Path(cfg.projects_root).expanduser(), terminal=cfg.terminal),
                          devices=Devices(ROOT / "ui" / "devices.json"), hear=phone_ears.transcribe,
                          remote_hosts=[h for h in outside if h], notifier=notifier,
                          speak=speaker.synth, usage=usage, wake_word=cfg.wake_word,
                          uploads=Uploads(ROOT / "ui" / "uploads"), dictate=note_ears.transcribe))]
                log("info", f"Экран: http://{cfg.ui_host}:{cfg.ui_port}")
            restart = asyncio.Event()
            if cfg.auto_reload:
                from watson.reload import Reloader

                async def new_prompt() -> None:
                    try:
                        await brain.reconnect()
                        log("info", "Подсказка изменилась: подхватил её, разговор продолжается.")
                    except BrainError as e:
                        log("error", f"Подсказка изменилась, но переподключиться к Claude не вышло: {e}")

                side.append(asyncio.create_task(Reloader(ROOT, hub.set_build, lambda: loop.idle and hub.snapshot()["question"] is None,
                                                         new_prompt, restart.set, log).run()))
            running = asyncio.create_task(loop.run())
            leaving = asyncio.create_task(restart.wait())
            try:
                await asyncio.wait({running, leaving}, return_when=asyncio.FIRST_COMPLETED)
                if not restart.is_set():
                    await running  # the loop ended by itself: let its error out
                    return False
                log("info", "Код изменился: перезапускаюсь.")
                await player.play(*speaker.synth("Обновляюсь."))
                RESTART.parent.mkdir(parents=True, exist_ok=True)
                RESTART.write_text(json.dumps({"at": time.time(), "session": brain.session_id, "watched": watcher.watched(),
                                               "events": loop.unsaid(), "entries": hub.entries()}, ensure_ascii=False), "utf-8")
                return True
            finally:
                for task in (running, leaving, *side):
                    task.cancel()
                await asyncio.gather(running, return_exceptions=True)
    finally:
        await brain.__aexit__(None, None, None)


def apply_config(cfg: Config) -> Config:
    """Paths made absolute, and the settings that live in modules handed to them."""
    from watson import policy, projects

    log_dir = Path(cfg.log_dir).expanduser()
    cfg = replace(cfg, brain_cwd=str(Path(cfg.brain_cwd).expanduser()),
                  log_dir=str(log_dir if log_dir.is_absolute() else ROOT / log_dir))
    projects.KNOWN[:] = list(cfg.projects.items())
    policy._BROWSER_TRUSTED_HOSTS = tuple(h.strip().lower() for h in cfg.browser_trusted_hosts if h.strip())
    return cfg


def main() -> None:
    parser = argparse.ArgumentParser(prog="watson", description="Голосовой Claude Code.")
    parser.add_argument("--config", default=str(ROOT / "config.toml"))
    parser.add_argument("--check", action="store_true", help="проверить модели, микрофон и связь с Claude и выйти")
    args = parser.parse_args()
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    cfg = apply_config(load_config(args.config if Path(args.config).exists() else None))
    _preflight()
    try:
        again = asyncio.run(_run(cfg, args.check))
    except KeyboardInterrupt:
        print("\nПока.")
        return
    if again:  # the same process becomes the new run: the terminal it was started in keeps it, the models load anew
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-m", "watson", *sys.argv[1:]])


if __name__ == "__main__":
    main()
