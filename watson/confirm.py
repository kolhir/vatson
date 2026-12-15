"""Recognise the spoken answer to a confirmation question.

Strict (the forbidden list): only a clear "подтверждаю" is a yes.
Lenient (commands the policy merely does not recognise): a plain "да" is enough.
A negation or silence is a refusal in both modes. Anything else (a question back, a mumble) is neither: the
loop explains what it is about to do and asks again.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

_CONFIRM_WORD = "подтверждаю"
_YES_WORDS = frozenset(
    {_CONFIRM_WORD, "да", "ага", "угу", "давай", "ок", "окей", "ok", "okay", "можно", "делай", "конечно",
     "разрешаю", "выполняй", "хорошо", "ладно", "валяй"}
)
_NEGATIONS = frozenset({"не", "нет", "стоп", "отмена", "отмени", "отбой", "подожди", "погоди", "нельзя"})


def _close(word: str) -> bool:
    """The confirmation word, or what the recogniser makes of it when a letter or two is lost («отверждаю»)."""
    return word == _CONFIRM_WORD or (len(word) >= 9 and word.endswith("ю")
                                     and SequenceMatcher(None, word, _CONFIRM_WORD).ratio() >= 0.85)


def is_confirmation(text: str, strict: bool = True) -> bool:
    words = set(re.findall(r"[а-яёa-z]+", text.lower()))
    if _NEGATIONS & words:
        return False
    said_the_word = any(_close(word) for word in words)
    return said_the_word if strict else said_the_word or bool(_YES_WORDS & words)


def is_refusal(text: str) -> bool:
    words = set(re.findall(r"[а-яёa-z]+", text.lower()))
    return not words or bool(_NEGATIONS & words)
