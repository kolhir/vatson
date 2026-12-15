"""Render the same phrase with candidate local Russian voices into samples/ so the user can pick one.

Usage: tts_samples.py piper|silero
"""
import sys
import time
import wave
from pathlib import Path

TEXT = "Тесты в проекте CRM прошли, две ошибки исправил. Запушить?"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "samples"
MODELS = ROOT / "models"
PIPER_VOICES = ["ru_RU-dmitri-medium", "ru_RU-ruslan-medium", "ru_RU-irina-medium"]
SILERO_VOICES = ["aidar", "eugene", "xenia"]


def piper() -> None:
    from piper_tts import PiperVoice
    from piper_tts.download_voices import download_voice

    d = MODELS / "piper"
    d.mkdir(parents=True, exist_ok=True)
    for name in PIPER_VOICES:
        if not (d / f"{name}.onnx").exists():
            download_voice(name, d)
        voice = PiperVoice.load(str(d / f"{name}.onnx"))
        t = time.perf_counter()
        with wave.open(str(OUT / f"piper-{name}.wav"), "wb") as w:
            voice.synthesize_wav(TEXT, w)
        print(f"piper  {name:24s} synth {time.perf_counter() - t:.2f}s (cpu)")


def silero() -> None:
    import torch

    model, _ = torch.hub.load("snakers4/silero-models", "silero_tts", language="ru", speaker="v4_ru", trust_repo=True)
    for name in SILERO_VOICES:
        t = time.perf_counter()
        audio = model.apply_tts(text=TEXT, speaker=name, sample_rate=48000)
        dt = time.perf_counter() - t
        pcm = (audio.clamp(-1, 1) * 32767).short().numpy().tobytes()
        with wave.open(str(OUT / f"silero-{name}.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000); w.writeframes(pcm)
        print(f"silero {name:24s} synth {dt:.2f}s (cpu)")


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    {"piper": piper, "silero": silero}[sys.argv[1]]()
