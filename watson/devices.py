"""Devices that may open the workstation from outside this machine (a phone).

A device is let in after someone at home asked for a code and typed it on the device: six digits, good for five
minutes, for one device, and gone after five wrong guesses. The device then holds a long random token in a cookie;
this file keeps only its hash, so reading it gives nobody a way in.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path

CODE_S = 300
_GUESSES = 5
_SEEN_EVERY_S = 60


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Devices:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._devices: list[dict] = []
        self._code: tuple[str, float, int] | None = None  # the code, until when, wrong guesses so far
        try:
            saved = json.loads(path.read_text("utf-8")) if path else []
            self._devices = [d for d in saved if isinstance(d, dict) and d.get("id") and d.get("hash")]
        except (OSError, ValueError):
            pass

    def new_code(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._code = (code, now + CODE_S, 0)
        return code

    def pair(self, code: str, label: str, now: float | None = None) -> str | None:
        """The token for the device that typed the right code, or None. A wrong guess counts against the code."""
        now = time.time() if now is None else now
        if self._code is None or now > self._code[1]:
            self._code = None
            return None
        right, until, wrong = self._code
        if not hmac.compare_digest(str(code).strip().encode(), right.encode()):
            self._code = None if wrong + 1 >= _GUESSES else (right, until, wrong + 1)
            return None
        self._code = None
        token = secrets.token_urlsafe(32)
        self._devices.append({"id": secrets.token_hex(4), "hash": _hash(token), "label": " ".join(label.split())[:80] or "устройство",
                              "paired": int(now), "seen": int(now)})
        self._save()
        return token

    def _find(self, token: str) -> dict | None:
        if not token:
            return None
        wanted = _hash(token)
        return next((d for d in self._devices if hmac.compare_digest(d["hash"], wanted)), None)

    def known(self, token: str, now: float | None = None) -> bool:
        device = self._find(token)
        if device is None:
            return False
        now = time.time() if now is None else now
        if now - device.get("seen", 0) >= _SEEN_EVERY_S:
            device["seen"] = int(now)
            self._save()
        return True

    def id_of(self, token: str) -> str:
        """Which device holds this token: '' when none does."""
        device = self._find(token)
        return device["id"] if device else ""

    def listing(self) -> list[dict]:
        return [{"id": d["id"], "label": d.get("label", ""), "paired": d.get("paired", 0), "seen": d.get("seen", 0)} for d in self._devices]

    def forget(self, id: str) -> bool:
        kept = [d for d in self._devices if d["id"] != id]
        changed = len(kept) != len(self._devices)
        self._devices = kept
        if changed:
            self._save()
        return changed

    def forget_token(self, token: str) -> bool:
        """The device itself asks to be forgotten (signing out on the phone)."""
        device = self._find(token)
        return bool(device) and self.forget(device["id"])

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._devices, ensure_ascii=False, indent=1), "utf-8")
            tmp.chmod(0o600)
            tmp.replace(self._path)
        except OSError:
            pass
