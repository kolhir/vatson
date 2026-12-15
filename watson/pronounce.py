"""Make text pronounceable for Silero TTS.

Silero silently skips Latin letters and digits, and stresses dev jargon the wrong way ("пушИть").
`prepare` spells known English terms in Russian, transliterates the rest, turns numbers into words and
puts `+` before the stressed vowel where the model is known to get it wrong.
"""
from __future__ import annotations

import re

from num2words import num2words

# Stress and vowel fixes for Russian jargon: (pattern, replacement). Add a line when the user hears a mistake.
_JARGON: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE), r)
    for p, r in [
        # "тэст": hard т. Noun and adjective forms keep the stress on the stem; verbs ("тестировать") do not.
        (r"\bтест(?=(?:ы|а|у|ом|е|ов|ам|ами|ах|ов(?:ый|ая|ое|ые|ых|ым|ом|ой|ую|ого))?\b)(?!о\b)", "т+эст"),
        (r"\b((?:про|от)?)тест(?=ир)", r"\1тэст"),
        (r"\b((?:за|от|про|на)?)пуш(?=(?:ить|у|ишь|ит|им|ите|ат|ил|ила|или|ь|ьте|ен|ено|ены)\b)", r"\1п+уш"),
        (r"\b((?:за)?)коммит", r"\1к+оммит"),
        # "стэк", not "стёк": only the noun and "стектрейс", never "стекло" / "стекает"
        (r"\b([Сс])тек(?=(?:а|у|ом|е|и|ов|ам|ами|ах|трейс\w*)?\b)", r"\1т+эк"),
        (r"\bв связи с\b", "в связ+и с"),  # only "в связИ с ..." has the stress at the end
        (r"\bсвязи\b", "св+язи"),
        (r"\b([Уу])дали(те)?\b", r"\1дал+и\2"),  # imperative "удалИ", not "удАли"  # "на свЯзи", "нет свЯзи"
    ]
]

# English terms as they should sound. Keys are lowercase.
_TERMS: dict[str, str] = {
    "git": "гит", "push": "пуш", "pull": "пул", "main": "мэйн", "master": "м+астер", "commit": "к+оммит",
    "merge": "мёрдж", "rebase": "риб+эйс", "branch": "бранч", "docker": "д+окер", "compose": "комп+оуз",
    "claude": "клод", "code": "код", "jarvis": "дж+арвис", "crm": "си эр +эм",
    "api": "эй пи +ай", "linear": "л+иниар", "python": "п+айтон", "pytest": "пайт+эст", "alembic": "ал+ембик",
    "celery": "с+елери", "redis": "р+едис", "postgres": "п+остгрес", "sql": "эс кью +эль", "json": "джейс+он",
    "yaml": "ям+л", "url": "ю ар +эл", "ok": "ок+ей", "telegram": "телегр+ам", "frontend": "фронт+энд",
    "backend": "бэк+энд", "pr": "пи +ар", "ci": "си +ай", "ui": "ю +ай", "id": "айд+и", "readme": "ридм+и",
    "todo": "туд+у", "bug": "баг", "fix": "фикс", "deploy": "депл+ой", "prod": "прод", "dev": "дэв",
    "test": "тэст", "tests": "тэсты", "tmux": "тим+акс", "ssh": "эс эс +эйч", "gpu": "джи пи +ю",
    "cpu": "си пи +ю", "whisper": "в+испер", "silero": "сил+еро", "linux": "л+инукс", "github": "гитх+аб",
    "read": "рид", "only": "+онли", "live": "лайв", "openai": "оуп+эн эй +ай", "ai": "эй +ай", "readonly": "рид +онли",
    "google": "гугл", "ru": "ру", "com": "ком", "watson": "в+атсон", "lab": "лаб", "db": "ди б+и",
}

_LETTER_NAMES = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    "эй би си ди и эф джи эйч ай джей кей эл эм эн оу пи кью ар эс ти ю ви дабл-ю икс уай зэд".split(),
))
_DIGRAPHS = [("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"), ("ck", "к"), ("oo", "у"), ("ee", "и"), ("qu", "кв"),
             ("ei", "ей"), ("ai", "эй"), ("ay", "эй"), ("ou", "ау"), ("ow", "оу")]
_LETTERS = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж", "k": "к",
    "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
    "w": "в", "x": "кс", "y": "и", "z": "з",
}
# English sounds (ARPAbet, as in the CMU pronouncing dictionary) in Russian letters.
_SOUNDS = {
    "AA": "а", "AE": "э", "AH": "а", "AO": "о", "AW": "ау", "AY": "ай", "EH": "э", "ER": "эр", "EY": "эй", "IH": "и",
    "IY": "и", "OW": "оу", "OY": "ой", "UH": "у", "UW": "у",
    "B": "б", "CH": "ч", "D": "д", "DH": "з", "F": "ф", "G": "г", "HH": "х", "JH": "дж", "K": "к", "L": "л", "M": "м",
    "N": "н", "NG": "нг", "P": "п", "R": "р", "S": "с", "SH": "ш", "T": "т", "TH": "с", "V": "в", "W": "в", "Y": "й",
    "Z": "з", "ZH": "ж",
}
_english: dict[str, list[list[str]]] | None = None


def _by_sound(word: str) -> str | None:
    """Russian spelling of an English word by its dictionary pronunciation, `+` before the stressed vowel."""
    global _english
    if _english is None:
        import cmudict

        _english = cmudict.dict()
    variants = _english.get(word)
    if not variants:
        return None
    phones = variants[0]
    syllables = sum(p[-1].isdigit() for p in phones)
    out = []
    for i, phone in enumerate(phones):
        base, stress = (phone[:-1], phone[-1]) if phone[-1].isdigit() else (phone, "")
        if base == "UW" and i and phones[i - 1] == "Y":
            out[-1] = ""  # "й" + "у" = "ю"
            letters = "ю"
        else:
            letters = _SOUNDS.get(base, "")
        out.append(("+" if stress == "1" and syllables > 1 else "") + letters)
    return "".join(out)

_LATIN_WORD = re.compile(r"[A-Za-z]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _keep_case(source: str, replacement: str) -> str:
    return replacement[:1].upper() + replacement[1:] if source[:1].isupper() and not source.isupper() else replacement


def _latin(match: re.Match[str]) -> str:
    word = match.group(0)
    low = word.lower()
    if low in _TERMS:
        return _TERMS[low]
    if word.isupper() and len(word) <= 4:  # unknown abbreviation: spell it
        return " ".join(_LETTER_NAMES[c] for c in low)
    spoken = _by_sound(low)
    if spoken:
        return _keep_case(word, spoken)
    for latin, cyrillic in _DIGRAPHS:
        low = low.replace(latin, cyrillic)
    return "".join(_LETTERS.get(c, c) for c in low)


def _number(match: re.Match[str]) -> str:
    parts = re.split(r"[.,]", match.group(0))
    return " точка ".join(num2words(int(p), lang="ru") for p in parts)


def prepare(text: str) -> str:
    text = text.replace("%", " процентов").replace("_", " ")
    text = _NUMBER.sub(_number, text)
    text = re.sub(r"(?<=[A-Za-z])(?=[а-яё])|(?<=[а-яё])(?=[A-Za-z])", " ", text)
    text = _LATIN_WORD.sub(_latin, text)
    for pattern, replacement in _JARGON:
        text = pattern.sub(lambda m: _keep_case(m.group(0), m.expand(replacement)), text)
    return re.sub(r"\s+", " ", text).strip()
