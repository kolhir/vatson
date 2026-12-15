"""Turn the brain's text into something worth saying aloud: no markdown, no code, bounded length."""
from __future__ import annotations

import re

CODE_POINTER = "Код в терминале."
REST_POINTER = "Остальное в терминале."

_FENCE = "```"
_FENCED_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_LINE_PREFIX = re.compile(r"^\s*(?:#+|[-*•])\s+", re.MULTILINE)
_EMPHASIS = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ONE_WORD = re.compile(r"[\w+-]+")
_TERMINATOR = re.compile(r"[.!?…]+|\n+")


def _keep_one_word_emphasis(match: re.Match[str]) -> str:
    inner = match.group(1) or match.group(2)
    return match.group(0) if match.group(1) and _ONE_WORD.fullmatch(inner) else inner


def to_speakable(text: str) -> str:
    text = _FENCED_BLOCK.sub(f" {CODE_POINTER} ", text)
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("ссылка", text)
    text = _LINE_PREFIX.sub("", text)
    # Silero marks: *слово* = focus of a question, **слово** = emphasis. Both stay when they wrap one word.
    # Bold over a phrase is markdown and loses its asterisks.
    text = _EMPHASIS.sub(_keep_one_word_emphasis, text)
    text = text.replace("`", "").replace("|", ", ").replace("#", "")
    text = re.sub(r"(?<!\S)\*+(?!\S)", "", text)  # asterisks standing alone
    return re.sub(r"\s+", " ", text).strip()


def _is_boundary(text: str, start: int, end: int) -> bool:
    """Is the terminator at text[start:end] a real sentence end, or part of `3.14` / `т.е.`?"""
    if text[start] == "\n":
        return True
    before = re.search(r"(\w+)$", text[:start])
    word = before.group(1) if before else ""
    abbreviation = len(word) == 1 and word.isalpha()
    if end == len(text):  # nothing after it yet: the next delta may continue a number or an abbreviation
        return not (abbreviation or word[-1:].isdigit())
    return text[end].isspace() and not abbreviation


class SentenceChunker:
    """Feed streamed text deltas, get back complete speakable sentences, up to a total character budget."""

    def __init__(self, max_spoken_chars: int) -> None:
        self._max = max_spoken_chars
        self._buf = ""
        self._in_code = False
        self._spoken = 0
        self.truncated = False

    def feed(self, delta: str) -> list[str]:
        if self.truncated:
            return []
        self._buf += delta
        out: list[str] = []
        while True:
            i = self._buf.find(_FENCE)
            if self._in_code:
                if i < 0:
                    self._buf = self._buf[-2:]  # keep a possibly half-arrived closing fence
                    break
                self._buf, self._in_code = self._buf[i + 3:], False
            else:
                if i < 0:
                    break
                out += self._emit(self._buf[:i]) + self._emit(CODE_POINTER)
                self._buf, self._in_code = self._buf[i + 3:], True
        if not self._in_code:
            held = len(self._buf) - len(self._buf.rstrip("`"))  # may be the start of a fence
            text, tail = (self._buf[:-held], self._buf[-held:]) if held else (self._buf, "")
            cut = 0
            for m in _TERMINATOR.finditer(text):
                if _is_boundary(text, m.start(), m.end()):
                    out += self._emit(text[cut:m.end()])
                    cut = m.end()
            self._buf = text[cut:] + tail
        return out

    def flush(self) -> list[str]:
        if self.truncated:
            return [REST_POINTER]
        rest, self._buf = ("" if self._in_code else self._buf), ""
        out = self._emit(rest)
        return [REST_POINTER] if self.truncated else out

    def _emit(self, raw: str) -> list[str]:
        sentence = to_speakable(raw)
        if self.truncated or not re.search(r"\w", sentence):
            return []
        cost = len(sentence) + (1 if self._spoken else 0)
        if self._spoken + cost > self._max:
            self.truncated = True
            return []
        self._spoken += cost
        return [sentence]
