"""No-microphone smoke test: synthesise speech, then run it through VAD, wake word and STT. Prints timings."""
import subprocess
import sys
import time
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=DeprecationWarning)
sys.path.insert(0, ".")
from watson.stt import Transcriber, build_vocabulary  # noqa: E402
from watson.tts import Speaker  # noqa: E402
from watson.vad import Vad  # noqa: E402
from watson.tts import MODELS_DIR  # noqa: E402
from watson.wake import VoskSpotter, WakeDetector  # noqa: E402

voice = sys.argv[1] if len(sys.argv) > 1 else "aidar"


def to_16k(pcm: np.ndarray, sr: int) -> np.ndarray:
    n = int(len(pcm) * 16000 / sr)
    return np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)


def frames(pcm: np.ndarray):
    pad = (-len(pcm)) % 1280
    pcm = np.concatenate([pcm, np.zeros(pad, dtype=np.float32)])
    return pcm.reshape(-1, 1280)


speaker = Speaker("silero", voice)
t = time.perf_counter()
pcm, sr = speaker.synth("Тесты в проекте прошли, две ошибки исправил, осталось только запушить.")
print(f"tts: {time.perf_counter() - t:.2f}s for {len(pcm) / sr:.1f}s of audio, sr={sr}")

t = time.perf_counter()
stt = Transcriber("large-v3-turbo", build_vocabulary("~/developing"))
print(f"stt load: {time.perf_counter() - t:.1f}s")
vad = Vad()
wake = WakeDetector(VoskSpotter(MODELS_DIR / "vosk", "джарвис"), stt.hear)
for phrase in ["Джарвис", "Джарвис, прогони тесты", "Слушай, Джарвис, что с сессиями"] * 4 + [
        "Сегодня хорошая погода, пойдём гулять", "Дай мне сервис и жар-птицу, Борис",
        "Подай шпатель и саморезы, сейчас повесим профиль", "В гараже стоит старый джип, а рядом сервис"] * 3:
    audio = np.concatenate([np.zeros(16000, np.float32), to_16k(*speaker.synth(phrase)), np.zeros(8000, np.float32)])
    wake.reset(); vad.reset()
    fired, speech = False, 0
    for f in frames(audio):
        fired = wake.feed(f) or fired
        speech += vad.is_speech(f)
    print(f"wake {'YES' if fired else 'no '}  speech frames {speech:3d}/{len(audio) // 1280}  «{phrase}»")
silence = [vad.is_speech(f) for f in frames(np.zeros(32000, np.float32))]
print("vad on silence:", sum(silence), "of", len(silence))

for phrase in ["Прогони тесты в проекте си эр эм и скажи, что упало", "Что сейчас делают мои сессии?"]:
    audio = to_16k(*speaker.synth(phrase))
    t = time.perf_counter()
    text = stt.transcribe(audio)
    print(f"stt: {time.perf_counter() - t:.2f}s for {len(audio) / 16000:.1f}s  -> {text!r}")
for name, audio in [("silence", np.zeros(48000, np.float32)),
                    ("noise", (np.random.default_rng(0).normal(0, 0.05, 48000)).astype(np.float32))]:
    print(f"stt on {name}: {stt.transcribe(audio)!r}")
print(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"],
                     capture_output=True, text=True).stdout.strip(), "VRAM used")
