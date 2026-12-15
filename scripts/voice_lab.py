"""Build samples/voice-lab.html: a self-contained page for tuning Watson's voice by ear.

Tempo and pitch are produced by the TTS model, so every rate x pitch combination is pre-rendered and
embedded. Equaliser, compressor and room are applied live in the browser (Web Audio). The page prints
the chosen settings as JSON to paste back into the chat.

Usage: voice_lab.py [voice ...]      default: aidar
"""
import base64
import io
import json
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from watson.tts import Speaker  # noqa: E402

PHRASES = {
    "Рабочая": "Тесты прошли, две ошибки исправил. Пушить пока не стал. *Запушить* в мэйн?",
    "Статус": "Сессия по каталогу закончила работу. Добавила фильтр по цене и обновила 42 файла. *Посмотришь* сейчас?",
    "Разговор": "Слушай, тут такое дело. Миграция упала на проде, но я уже всё откатил. Ты *точно* хочешь накатить её ещё раз?",
}
RATES = ["100%", "105%", "110%", "115%", "120%"]
PITCHES = ["x-low", "low", "medium", "high"]


def wav_b64(pcm: np.ndarray, sr: int) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(pcm, -1, 1) * 32767).astype(np.int16).tobytes())
    return base64.b64encode(buf.getvalue()).decode()


def main() -> None:
    voices = sys.argv[1:] or ["aidar"]
    clips: dict[str, str] = {}
    speaker = Speaker("silero", voices[0], preset="plain")  # the page applies effects itself
    for voice in voices:
        speaker._voice = voice
        for rate in RATES:
            for pitch in PITCHES:
                speaker._rate, speaker._pitch = rate, pitch
                for name, text in PHRASES.items():
                    pcm, sr = speaker.synth(text)
                    clips[f"{voice}|{rate}|{pitch}|{name}"] = wav_b64(pcm, sr)
        print(voice, "готов", flush=True)
    data = {"voices": voices, "rates": RATES, "pitches": PITCHES, "phrases": list(PHRASES), "clips": clips}
    html = (ROOT / "scripts" / "voice_lab.html").read_text("utf-8").replace("/*DATA*/null", json.dumps(data))
    out = ROOT / "samples" / "voice-lab.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html, "utf-8")
    print(f"{out}  ({out.stat().st_size / 2**20:.1f} МБ, {len(clips)} вариантов)")


if __name__ == "__main__":
    main()
