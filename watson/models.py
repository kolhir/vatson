"""The models in a process of their own, so that the assistant can restart itself in seconds.

Loading Whisper and Silero takes ten seconds; the code around them changes many times a day. This process holds
only the two loaded models and answers three requests over a local socket: what was said in this sound, say this
text, who are you. Everything that is edited often (what to throw away from a transcript, how to spell a word for
the voice, the effects on the voice) stays on the assistant's side.

The process is started by the assistant when it is not there, outlives the assistant's restarts and leaves by
itself when nobody has been connected for a while. If THIS file changes, the assistant replaces the process.

A message is a 4-byte length, a JSON header of that length and, if the header has "bytes": n, n bytes of float32
sound after it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SOCKET = ROOT / "ui" / "models.sock"
SAMPLE_RATE = 48_000  # of what the voice model gives back


class ModelsError(Exception):
    """The models' process is not there, would not start, or failed on a request."""


def code_stamp() -> str:
    """Changes when this file does: a running process with another stamp runs old code."""
    return hashlib.sha1(Path(__file__).read_bytes()).hexdigest()[:16]


# ---- the models themselves (only ever loaded inside the models' process, or by a script that wants them itself) ----

def _preload_cuda_libs() -> None:
    """ctranslate2 needs cuBLAS/cuDNN; they come as pip wheels that are not on the loader path."""
    import ctypes
    import importlib.util

    for package in ("nvidia.cublas", "nvidia.cudnn"):
        spec = importlib.util.find_spec(package)
        if spec is None or not spec.submodule_search_locations:
            continue
        for lib in sorted((Path(list(spec.submodule_search_locations)[0]) / "lib").glob("*.so*")):
            if "nvblas" in lib.name:  # a BLAS interposer: loading it breaks numpy/torch in the same process
                continue
            try:
                ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass


class Whisper:
    def __init__(self, model: str, device: str = "cuda") -> None:
        if device == "cuda":
            _preload_cuda_libs()
        from faster_whisper import WhisperModel

        self._model = WhisperModel(model, device=device, compute_type="float16" if device == "cuda" else "int8")

    def segments(self, audio: np.ndarray, prompt: str | None) -> list[tuple[str, float, float]]:
        """What was said, piece by piece: (text, how likely it is no speech at all, how sure the model is)."""
        segments, _ = self._model.transcribe(
            audio.astype(np.float32, copy=False),
            language="ru",
            initial_prompt=prompt or None,
            beam_size=5,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        return [(s.text, float(s.no_speech_prob), float(s.avg_logprob)) for s in segments]


class Silero:
    def __init__(self, model: str = "v5_6_ru", accentor: bool = True) -> None:
        from silero import silero_tts

        self._model, _ = silero_tts(language="ru", speaker=model)
        self._accentor = None
        if accentor:
            from silero_stress import load_accentor

            self._accentor = load_accentor()
        self.speakers = list(self._model.speakers)

    def speak(self, text: str, voice: str, rate: str, pitch: str) -> np.ndarray:
        """The sound of a text already spelled for the voice; empty when nothing in it can be pronounced."""
        if self._accentor is not None:
            # Stress and homographs ("зам+ок" / "з+амок"). Pluses already set by the assistant's own rules are kept.
            text = self._accentor(text)
        ssml = f'<speak><prosody rate="{rate}" pitch="{pitch}">{escape(text)}</prosody></speak>'
        try:
            audio = self._model.apply_tts(ssml_text=ssml, speaker=voice, sample_rate=SAMPLE_RATE)
        except ValueError:
            return np.zeros(0, dtype=np.float32)
        return audio.numpy().astype(np.float32)


# ---- the wire ----------------------------------------------------------------------------------------------------

def _send(conn: socket.socket, header: dict, sound: np.ndarray | None = None) -> None:
    payload = b"" if sound is None else np.ascontiguousarray(sound, dtype=np.float32).tobytes()
    head = json.dumps({**header, "bytes": len(payload)}, ensure_ascii=False).encode("utf-8")
    conn.sendall(struct.pack(">I", len(head)) + head + payload)


def _exactly(conn: socket.socket, n: int) -> bytes:
    parts, left = [], n
    while left:
        part = conn.recv(min(left, 1 << 20))
        if not part:
            raise EOFError("the other side went away")
        parts.append(part)
        left -= len(part)
    return b"".join(parts)


def _receive(conn: socket.socket) -> tuple[dict, np.ndarray]:
    (size,) = struct.unpack(">I", _exactly(conn, 4))
    header = json.loads(_exactly(conn, size))
    sound = np.frombuffer(_exactly(conn, int(header.get("bytes") or 0)), dtype=np.float32)
    return header, sound


# ---- the process ---------------------------------------------------------------------------------------------------

class Server:
    def __init__(self, path: Path, whisper: Any, silero: Any, spec: dict, linger_s: float = 600.0) -> None:
        self._path, self._whisper, self._silero, self._spec, self._linger_s = Path(path), whisper, silero, spec, linger_s
        self._hearing, self._speaking = threading.Lock(), threading.Lock()  # a model does one thing at a time
        self._open = 0
        self._alone_since = time.monotonic()
        self._count = threading.Lock()
        self._stopping = threading.Event()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.exists():
            self._path.unlink()
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(self._path))
        os.chmod(self._path, 0o600)
        self._listener.listen(8)
        self._listener.settimeout(0.2)

    def run(self) -> None:
        try:
            while not self._stopping.is_set():
                with self._count:
                    deserted = self._open == 0 and time.monotonic() - self._alone_since > self._linger_s
                if deserted:
                    break
                try:
                    conn, _ = self._listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with self._count:
                    self._open += 1
                threading.Thread(target=self._talk, args=(conn,), daemon=True).start()
        finally:
            self._stopping.set()
            self._listener.close()
            try:
                self._path.unlink()
            except OSError:
                pass

    def stop(self) -> None:
        self._stopping.set()

    def poll(self) -> int | None:  # like a process: has it ended
        return 0 if self._stopping.is_set() else None

    def _talk(self, conn: socket.socket) -> None:
        conn.settimeout(0.5)
        try:
            while not self._stopping.is_set():
                try:
                    header, sound = _receive(conn)
                except socket.timeout:
                    continue
                conn.settimeout(None)
                try:
                    answer, back = self._answer(header, sound)
                except Exception as e:  # the caller must learn why, and the next request must still be served
                    answer, back = {"error": f"{type(e).__name__}: {e}"[:400]}, None
                _send(conn, answer, back)
                conn.settimeout(0.5)
                if header.get("op") == "quit":
                    self._stopping.set()
        except (EOFError, OSError, ValueError):
            pass
        finally:
            conn.close()
            with self._count:
                self._open -= 1
                self._alone_since = time.monotonic()

    def _answer(self, header: dict, sound: np.ndarray) -> tuple[dict, np.ndarray | None]:
        op = header.get("op")
        if op == "hello":
            return {"spec": self._spec, "stamp": code_stamp(), "pid": os.getpid(), "speakers": list(self._silero.speakers)}, None
        if op == "segments":
            with self._hearing:
                return {"segments": [list(s) for s in self._whisper.segments(sound, header.get("prompt"))]}, None
        if op == "speak":
            with self._speaking:
                return {}, self._silero.speak(str(header["text"]), str(header["voice"]), str(header["rate"]), str(header["pitch"]))
        if op == "quit":
            return {}, None
        raise ValueError(f"unknown request {op!r}")


# ---- the assistant's side ------------------------------------------------------------------------------------------

class Models:
    """The models as the assistant sees them: the same two calls the loaded models have, sent to their process."""

    def __init__(self, path: Path = SOCKET, revive: Callable[[], None] | None = None) -> None:
        self._path, self._revive = Path(path), revive
        self._conn: socket.socket | None = None
        self._lock = threading.Lock()
        self.speakers: list[str] = []

    def _connect(self) -> None:
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.connect(str(self._path))
        except OSError:
            conn.close()
            raise
        self._conn = conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _once(self, header: dict, sound: np.ndarray | None) -> tuple[dict, np.ndarray]:
        if self._conn is None:
            self._connect()
        _send(self._conn, header, sound)
        return _receive(self._conn)

    def _call(self, header: dict, sound: np.ndarray | None = None) -> tuple[dict, np.ndarray]:
        with self._lock:
            try:
                answer, back = self._once(header, sound)
            except (OSError, EOFError, ValueError):
                self.close()
                try:
                    answer, back = self._once(header, sound)  # the process may have been replaced: a new connection
                except (OSError, EOFError, ValueError) as e:
                    self.close()
                    if self._revive is None:
                        raise ModelsError(f"модели не отвечают: {e or type(e).__name__}") from e
                    self._revive()  # it died: start it again, however long that takes, rather than stay deaf and mute
                    try:
                        answer, back = self._once(header, sound)
                    except (OSError, EOFError, ValueError) as again:
                        self.close()
                        raise ModelsError(f"модели не отвечают: {again or type(again).__name__}") from again
        if answer.get("error"):
            raise ModelsError(str(answer["error"]))
        return answer, back

    def hello(self) -> dict:
        answer, _ = self._call({"op": "hello"})
        self.speakers = list(answer.get("speakers") or [])
        return answer

    def segments(self, audio: np.ndarray, prompt: str | None) -> list[tuple[str, float, float]]:
        answer, _ = self._call({"op": "segments", "prompt": prompt or ""}, audio)
        return [(str(t), float(a), float(b)) for t, a, b in answer["segments"]]

    def speak(self, text: str, voice: str, rate: str, pitch: str) -> np.ndarray:
        _, sound = self._call({"op": "speak", "text": text, "voice": voice, "rate": rate, "pitch": pitch})
        return sound.copy()

    def quit(self) -> None:
        """Ask the process to leave (its models were asked to be other ones, or its code is old)."""
        try:
            self._call({"op": "quit"})
        except ModelsError:
            pass
        self.close()


def _spawn(path: Path, spec: dict, linger_s: float) -> subprocess.Popen:
    log = ROOT / "logs" / "models.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "watson.models", "--socket", str(path), "--stt", str(spec["stt"]), "--tts", str(spec["tts"]),
            "--linger", str(linger_s), *([] if spec.get("accentor") else ["--no-accentor"])]
    with log.open("ab") as out:  # a session of its own: Ctrl+C in the assistant's terminal is not for the models
        proc = subprocess.Popen(argv, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    threading.Thread(target=proc.wait, daemon=True).start()  # so that one that left while we run does not stay a zombie
    return proc


def _log_tail() -> str:
    try:
        lines = (ROOT / "logs" / "models.log").read_text("utf-8", "replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1][:300] if lines else ""


def ensure(spec: dict, log: Callable[[str, str], None], path: Path = SOCKET, linger_s: float = 600.0,
           spawn: Callable[[Path, dict, float], Any] = _spawn, wait_s: float = 180.0) -> Models:
    """The models' process, running these very models with the current code: found, or started and waited for."""
    path = Path(path)

    def fits(models: Models) -> bool:
        try:
            told = models.hello()
        except (ModelsError, OSError):
            return False
        return told.get("spec") == spec and told.get("stamp") == code_stamp()

    def start() -> None:
        started = time.monotonic()
        proc = spawn(path, spec, linger_s)
        while time.monotonic() - started < wait_s:
            probe = Models(path)
            try:
                probe.hello()
                return
            except (ModelsError, OSError):
                pass
            finally:
                probe.close()
            if proc.poll() is not None and not path.exists():
                raise ModelsError(f"служба моделей не запустилась. {_log_tail()}".strip())
            time.sleep(0.2)
        raise ModelsError("служба моделей не запустилась за отведённое время.")

    def revive() -> None:
        log("error", "Служба моделей пропала, поднимаю её заново: несколько секунд я не слышу и не говорю.")
        start()

    models = Models(path, revive)
    if path.exists():
        if fits(models):
            return models
        if models._conn is not None:  # it answers, but with other models or old code: replace it
            log("info", "Модели нужны другие или их код изменился: перезапускаю службу моделей.")
            models.quit()
            for _ in range(100):
                if not path.exists():
                    break
                time.sleep(0.1)
        models.close()
    log("info", "Загружаю модели…")
    start()
    if not fits(models):
        raise ModelsError("служба моделей запустилась не с теми моделями.")
    return models


def main() -> None:
    parser = argparse.ArgumentParser(prog="watson.models", description="Держит загруженные модели для Ватсона.")
    parser.add_argument("--socket", default=str(SOCKET))
    parser.add_argument("--stt", default="large-v3-turbo")
    parser.add_argument("--tts", default="v5_6_ru")
    parser.add_argument("--no-accentor", action="store_true")
    parser.add_argument("--linger", type=float, default=600.0, help="сколько секунд жить без подключений")
    args = parser.parse_args()
    spec = {"stt": args.stt, "tts": args.tts, "accentor": not args.no_accentor}
    stamp = lambda: time.strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    print(f"{stamp()} загружаю модели: {spec}", flush=True)
    whisper, silero = Whisper(args.stt), Silero(args.tts, not args.no_accentor)
    silero.speak("Прогрев.", silero.speakers[0], "100%", "medium")
    server = Server(Path(args.socket), whisper, silero, spec, args.linger)
    print(f"{stamp()} готово, pid {os.getpid()}", flush=True)
    server.run()
    print(f"{stamp()} ухожу: никого нет дольше {args.linger:.0f} с или попросили", flush=True)


if __name__ == "__main__":
    main()
