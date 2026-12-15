"""Hands-on checks of the audio chain with a real microphone and speakers.

  check_voice.py mic            record 5 s, show levels, play it back, then play every signal sound
  check_voice.py wake           live: prints each time the wake word fires (Ctrl+C to stop)
  check_voice.py stt            say the wake word, then a phrase; prints the recognised text and timing
  check_voice.py tts "текст"    speak the text with the configured voice
"""
import asyncio
import sys
import time
import warnings
from pathlib import Path

import numpy as np

warnings.filterwarnings("ignore", category=DeprecationWarning)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from watson.audio_io import SAMPLE_RATE, MicStream, Player  # noqa: E402
from watson.config import load_config  # noqa: E402

cfg = load_config(str(ROOT / "config.toml"))


def load_wake():
    from watson.stt import Transcriber, build_vocabulary
    from watson.tts import MODELS_DIR
    from watson.wake import VoskSpotter, WakeDetector

    print("загружаю модели…", flush=True)
    stt = Transcriber(cfg.stt_model, [cfg.wake_word.capitalize(), *build_vocabulary(cfg.projects_root, cfg.stt_terms)])
    heard: list[str] = []

    def confirm(audio):
        heard.append(stt.hear(audio))
        return heard[-1]

    return stt, WakeDetector(VoskSpotter(MODELS_DIR / "vosk", cfg.wake_word), confirm, cfg.wake_word), heard


async def mic() -> None:
    player = Player(cfg.output_device)
    frames = []
    print("Говори 5 секунд…")
    async with MicStream(cfg.input_device) as m:
        async for f in m.frames():
            frames.append(f)
            rms = float(np.sqrt(np.mean(f ** 2)))
            print(f"\r уровень {'#' * min(60, int(rms * 400)):60s}", end="", flush=True)
            if len(frames) >= 63:
                break
    audio = np.concatenate(frames)
    print(f"\nпик {float(np.abs(audio).max()):.2f}. Воспроизвожу запись…")
    await player.play(audio, SAMPLE_RATE)
    for kind in ("wake", "accepted", "tick", "notify", "error"):
        print("сигнал:", kind)
        await player.beep(kind)
        await asyncio.sleep(0.4)


async def wake() -> None:
    from watson.vad import Vad

    _, detector, heard = load_wake()
    vad, player, n, seen = Vad(), Player(cfg.output_device), 0, 0
    print(f"Слушаю. Скажи «{cfg.wake_word}». Ctrl+C — выход.")
    async with MicStream(cfg.input_device) as m:
        async for f in m.frames():
            fired = detector.feed(f)
            speech = vad.is_speech(f)
            if len(heard) > seen:
                seen = len(heard)
                n += fired
                print(f"\n{'СРАБОТАЛ №%d' % n if fired else 'отклонён'}: Whisper услышал {heard[-1]!r}")
                if fired:
                    asyncio.create_task(player.beep("wake"))
            print(f"\r речь: {'да ' if speech else 'нет'}", end="", flush=True)


async def stt() -> None:
    from watson.recorder import RecResult, UtteranceRecorder
    from watson.vad import Vad

    transcriber, detector, _ = load_wake()
    vad, player = Vad(), Player(cfg.output_device)
    rec = UtteranceRecorder(cfg.silence_end_s, cfg.max_utterance_s, cfg.no_speech_timeout_s)
    print(f"Скажи «{cfg.wake_word}», после сигнала — фразу. Ctrl+C — выход.")
    recording = False
    async with MicStream(cfg.input_device) as m:
        async for f in m.frames():
            if not recording:
                if detector.feed(f):
                    recording = True
                    rec.reset(); vad.reset()
                    asyncio.create_task(player.beep("wake"))
                continue
            result = rec.feed(f, vad.is_speech(f))
            if result is RecResult.CONTINUE:
                continue
            recording = False
            detector.reset()
            if result is RecResult.NO_SPEECH:
                print("— тишина, жду слово снова")
                continue
            asyncio.create_task(player.beep("accepted"))
            audio = rec.audio()
            t = time.perf_counter()
            text = transcriber.transcribe(audio)
            print(f"[{len(audio) / SAMPLE_RATE:.1f} с речи, распознано за {time.perf_counter() - t:.2f} с] {text!r}")


async def tts(text: str) -> None:
    from watson.tts import Speaker

    speaker = Speaker(cfg.tts_engine, cfg.tts_voice, cfg.tts_model, cfg.tts_rate, cfg.tts_pitch, cfg.tts_preset, cfg.tts_accentor)
    t = time.perf_counter()
    pcm, sr = speaker.synth(text)
    print(f"синтез {time.perf_counter() - t:.2f} с, звук {len(pcm) / sr:.1f} с")
    await Player(cfg.output_device).play(pcm, sr)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in {"mic", "wake", "stt", "tts"}:
        sys.exit(__doc__)
    try:
        asyncio.run(tts(" ".join(sys.argv[2:]) or f"{cfg.wake_word.capitalize()} на связи.") if mode == "tts" else globals()[mode]())
    except KeyboardInterrupt:
        print()
