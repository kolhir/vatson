"""Text REPL over the brain: type instead of speaking. Shows time to first text and total time per turn.

  check_brain.py                 interactive
  check_brain.py "q1" "q2" ...   run the given turns and exit (confirmations answered "нет")
"""
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from watson.brain import Brain, BrainError  # noqa: E402
from watson.config import load_config  # noqa: E402
from watson.confirm import is_confirmation  # noqa: E402

cfg = load_config(str(ROOT / "config.toml"))
scripted = sys.argv[1:]


async def confirm(spoken: str) -> bool:
    print(f"\n  [подтверждение] {spoken}", flush=True)
    if scripted:
        print("  [ответ] нет")
        return False
    return is_confirmation(await asyncio.to_thread(input, "  > "))


async def main() -> None:
    async with Brain(cfg.brain_cwd, confirm, lambda n, i: print(f"\n  [tool] {n} {str(i)[:120]}", flush=True),
                     model=cfg.brain_model or None, effort=cfg.brain_effort or None,
                     name=cfg.wake_word) as brain:
        turns = iter(scripted) if scripted else iter(lambda: input("\nты> "), "")
        for text in turns:
            if scripted:
                print(f"\nты> {text}")
            t0, first = time.perf_counter(), None
            try:
                async for delta in brain.ask(text):
                    if first is None and delta.strip():
                        first = time.perf_counter() - t0
                    print(delta, end="", flush=True)
            except BrainError as e:
                print(f"\n  [ошибка] {e}")
            print(f"\n  [время] до первого текста {first or 0:.1f} с, всего {time.perf_counter() - t0:.1f} с")


asyncio.run(main())
