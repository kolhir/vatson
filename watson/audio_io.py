"""Microphone and speaker access through PipeWire's own CLI tools (parec / pacat): no native deps to install."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Literal

import numpy as np

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 1280  # 80 ms

BeepKind = Literal["wake", "accepted", "tick", "notify", "error"]
# kind -> list of (frequency Hz, duration s); played back to back
_BEEPS: dict[str, list[tuple[float, float]]] = {
    "wake": [(880.0, 0.09)],
    "accepted": [(660.0, 0.07), (990.0, 0.09)],
    "tick": [(440.0, 0.04)],
    "notify": [(784.0, 0.1), (1047.0, 0.1), (1319.0, 0.14)],
    "error": [(330.0, 0.14), (220.0, 0.22)],
}
_BEEP_RATE = 22_050
_BEEP_VOLUME = 0.25


def beep_pcm(kind: BeepKind) -> np.ndarray:
    parts = []
    for freq, dur in _BEEPS[kind]:
        t = np.arange(int(_BEEP_RATE * dur)) / _BEEP_RATE
        fade = np.minimum(1.0, np.minimum(t, dur - t) / 0.01)  # 10 ms fade in/out, no clicks
        parts.append(np.sin(2 * np.pi * freq * t) * fade * _BEEP_VOLUME)
    return np.concatenate(parts).astype(np.float32)


class MicStream:
    """`async with MicStream(dev) as mic: async for frame in mic.frames(): ...` — float32, 1280 samples, 16 kHz mono.

    With `barge=True` a second stream is read in step from `barge_device`: `mic.barge_frame` is the same moment
    as heard by that device (the microphone before echo cancellation).
    """

    def __init__(self, device: str | None, barge: bool = False, barge_device: str | None = None) -> None:
        self._devices = [device, barge_device] if barge else [device]
        self._procs: list[asyncio.subprocess.Process] = []
        self.barge_frame: np.ndarray | None = None

    async def __aenter__(self) -> "MicStream":
        for device in self._devices:
            cmd = ["parec", "--raw", "--format=float32le", f"--rate={SAMPLE_RATE}", "--channels=1",
                   "--latency-msec=80"]
            if device:
                cmd.append(f"--device={device}")
            self._procs.append(await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            ))
        return self

    async def __aexit__(self, *exc) -> None:
        for proc in self._procs:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def _read(self, proc: asyncio.subprocess.Process) -> np.ndarray:
        assert proc.stdout
        try:
            data = await proc.stdout.readexactly(FRAME_SAMPLES * 4)
        except asyncio.IncompleteReadError:
            err = (await proc.stderr.read()).decode(errors="replace").strip() if proc.stderr else ""
            raise RuntimeError(f"microphone stream ended: {err or 'parec exited'}") from None
        return np.frombuffer(data, dtype="<f4")

    async def flush(self) -> None:
        """Throw away what piled up while nobody was reading (e.g. our own greeting)."""
        for proc in self._procs:
            while True:
                try:
                    await asyncio.wait_for(self._read(proc), timeout=0.03)
                except asyncio.TimeoutError:
                    break

    async def frames(self) -> AsyncIterator[np.ndarray]:
        while True:
            frame = await self._read(self._procs[0])
            if len(self._procs) > 1:
                self.barge_frame = await self._read(self._procs[1])
            yield frame


class Player:
    def __init__(self, device: str | None) -> None:
        self._device = device
        self._proc: asyncio.subprocess.Process | None = None

    async def play(self, pcm: np.ndarray, sample_rate: int) -> None:
        """Play mono float32 audio; returns when it has finished or stop() was called."""
        cmd = ["pacat", "--playback", "--raw", "--format=s16le", f"--rate={sample_rate}", "--channels=1",
               "--latency-msec=60"]
        if self._device:
            cmd.append(f"--device={self._device}")
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        self._proc = proc
        data = (np.clip(pcm, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        try:
            assert proc.stdin
            proc.stdin.write(data)
            await proc.stdin.drain()
            proc.stdin.close()
            await proc.wait()
        except (BrokenPipeError, ConnectionResetError):
            pass  # stopped mid-playback
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            if self._proc is proc:
                self._proc = None

    def stop(self) -> None:
        if self._proc and self._proc.returncode is None:
            self._proc.kill()

    async def beep(self, kind: BeepKind) -> None:
        await self.play(beep_pcm(kind), _BEEP_RATE)


async def _pactl(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "pactl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip() or f"pactl {args[0]} failed")
    return out.decode(errors="replace")


class EchoCancel:
    """`async with EchoCancel(mic, out) as (mic, out)` — a microphone that does not hear our own speaker.

    Without it the assistant's voice from the laptop speakers drowns the user's, and it cannot be interrupted.
    Loads PipeWire's echo canceller for the lifetime of the program; other programs keep their default devices.
    If the module is unavailable, hands back the plain devices.
    """

    SOURCE, SINK = "watson_mic", "watson_out"

    def __init__(self, source: str | None, sink: str | None, run=_pactl) -> None:
        self._source, self._sink, self._run = source, sink, run
        self._module: str | None = None

    async def __aenter__(self) -> tuple[str | None, str | None]:
        try:
            for line in (await self._run("list", "short", "modules")).splitlines():
                if f"source_name={self.SOURCE}" in line:  # left over from a run that crashed
                    await self._run("unload-module", line.split()[0])
            default_source = (await self._run("get-default-source")).strip()
            default_sink = (await self._run("get-default-sink")).strip()
            self._module = (await self._run(
                "load-module", "module-echo-cancel", "aec_method=webrtc",
                f"source_name={self.SOURCE}", f"sink_name={self.SINK}",
                f"source_master={self._source or default_source}", f"sink_master={self._sink or default_sink}",
            )).strip()
            await self._run("set-default-source", default_source)
            await self._run("set-default-sink", default_sink)
        except (RuntimeError, OSError):
            return self._source, self._sink
        return self.SOURCE, self.SINK

    async def __aexit__(self, *exc) -> None:
        if self._module:
            try:
                await self._run("unload-module", self._module)
            except (RuntimeError, OSError):
                pass


def mic_overloaded(frames: list[np.ndarray]) -> bool:
    """Is the gain so high that most of what the microphone gives is clipped noise? Nothing is recognised then."""
    clipped = sum(float(np.abs(f).max()) >= 1.0 for f in frames)
    return clipped > len(frames) / 2
