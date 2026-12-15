"""Notifications for the paired devices: a phone learns that the assistant has answered, or waits for a word, while
its screen is off and the app is closed.

The way there is Web Push, the browsers' own: the phone's browser gives the page an address at its push service
(Google's for Chrome on Android) and a key; what is sent to that address is encrypted for that key (RFC 8291), so
the service in between carries a blob it cannot read, and is signed with this installation's own key (VAPID,
RFC 8292), so nobody else can send in its name. No account, no bot, no third party that sees the text.

Push keeps the keys and the addresses and does the sending. Notifier decides what is worth a notification and
for whom: only while the user is away (the last request came from a phone), and only for a device that is not
looking at the app at the moment.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from watson.asks import bare

# A paired device names the address itself; only the push services of the browsers are ever written to.
_SERVICES = ("fcm.googleapis.com", "android.googleapis.com", ".push.services.mozilla.com", ".notify.windows.com", ".push.apple.com")
_CONTACT = "mailto:watson@example.org"  # whom the push service could write to about this sender; nobody's real address
_TTL_S = 12 * 3600  # how long the service keeps a notification for a phone that is offline
_MAX_BODY = 600
_GONE = (404, 410)  # the browser has dropped this subscription
HOME = "home"  # a browser on this very machine: it has no device of its own


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf(salt: bytes, key: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(key)


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(plain: bytes, p256dh: bytes, auth: bytes) -> bytes:
    """The body of a push message that only the browser holding the subscription can read (RFC 8291, aes128gcm)."""
    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    ours = ec.generate_private_key(ec.SECP256R1())
    ours_public = _point(ours.public_key())
    shared = ours.exchange(ec.ECDH(), theirs)
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + p256dh + ours_public, 32)
    salt = os.urandom(16)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    sealed = AESGCM(key).encrypt(nonce, plain + b"\x02", None)  # 0x02: this record is the last one
    return salt + (4096).to_bytes(4, "big") + bytes([len(ours_public)]) + ours_public + sealed


def _post(url: str, headers: dict[str, str], body: bytes, timeout: float = 15.0) -> int:
    """-> the HTTP status, or 0 when the service could not be reached at all."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as e:
        return int(e.code)
    except (OSError, ValueError):
        return 0


def allowed(endpoint: str) -> bool:
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == s or (s.startswith(".") and host.endswith(s)) for s in _SERVICES)


class Push:
    def __init__(self, path: Path | None = None, post: Callable[[str, dict[str, str], bytes], int] = _post,
                 now: Callable[[], float] = time.time) -> None:
        self._path, self._post, self._now = path, post, now
        self._subs: list[dict] = []
        self.away = False  # the user was last heard from a phone; kept across the assistant's restarts
        saved: Any = {}
        try:
            saved = json.loads(path.read_text("utf-8")) if path else {}
        except (OSError, ValueError):
            pass
        saved = saved if isinstance(saved, dict) else {}
        try:
            self._key = ec.derive_private_key(int(saved["key"], 16), ec.SECP256R1())
        except (KeyError, TypeError, ValueError):
            self._key = ec.generate_private_key(ec.SECP256R1())
            saved = {}  # subscriptions made for another key are of no use
        self._subs = [s for s in saved.get("subs", []) if isinstance(s, dict) and all(
            isinstance(s.get(k), str) and s.get(k) for k in ("device", "endpoint", "p256dh", "auth"))]
        self.away = saved.get("away") is True
        if not saved:
            self.save()

    @property
    def public_key(self) -> str:
        """What the page hands to the browser when it subscribes."""
        return _b64(_point(self._key.public_key()))

    def save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"key": format(self._key.private_numbers().private_value, "x"), "away": self.away,
                                       "subs": self._subs}, ensure_ascii=False, indent=1), "utf-8")
            tmp.chmod(0o600)
            tmp.replace(self._path)
        except OSError:
            pass

    # ---- who is subscribed

    def subscribe(self, device: str, endpoint: str, p256dh: str, auth: str) -> bool:
        try:
            ok = allowed(endpoint) and len(_unb64(p256dh)) == 65 and len(_unb64(auth)) == 16 and len(endpoint) < 2000
            if ok:
                ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), _unb64(p256dh))
        except (ValueError, TypeError):
            ok = False
        if not ok or not device:
            return False
        self._subs = [s for s in self._subs if s["endpoint"] != endpoint]
        self._subs.append({"device": device, "endpoint": endpoint, "p256dh": p256dh, "auth": auth, "added": int(self._now())})
        self.save()
        return True

    def unsubscribe(self, endpoint: str) -> bool:
        return self._drop(lambda s: s["endpoint"] == endpoint)

    def forget_device(self, device: str) -> bool:
        return self._drop(lambda s: s["device"] == device)

    def _drop(self, which: Callable[[dict], bool]) -> bool:
        kept = [s for s in self._subs if not which(s)]
        changed = len(kept) != len(self._subs)
        self._subs = kept
        if changed:
            self.save()
        return changed

    def devices(self) -> set[str]:
        return {s["device"] for s in self._subs}

    def subscribed(self, device: str, endpoint: str) -> bool:
        return any(s["device"] == device and s["endpoint"] == endpoint for s in self._subs)

    # ---- sending

    def _authorization(self, endpoint: str) -> str:
        parts = urlsplit(endpoint)
        head = _b64(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        claims = _b64(json.dumps({"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(self._now()) + _TTL_S, "sub": _CONTACT},
                                 separators=(",", ":")).encode())
        r, s = decode_dss_signature(self._key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
        return f"vapid t={head}.{claims}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={self.public_key}"

    def _send(self, sub: dict, message: dict) -> int:
        body = encrypt(json.dumps(message, ensure_ascii=False).encode(), _unb64(sub["p256dh"]), _unb64(sub["auth"]))
        headers = {"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(_TTL_S),
                   "Urgency": "high", "Authorization": self._authorization(sub["endpoint"])}
        return self._post(sub["endpoint"], headers, body)

    async def notify(self, title: str, body: str, tag: str = "watson", url: str = "/m",
                     only: set[str] | None = None, skip: set[str] | None = None, extra: dict | None = None,
                     lines: bool = False) -> dict[str, int]:
        """Send to every subscribed device (only: these ones; skip: not these). -> {device: the last status}.
        extra: more for the app's worker (actions, require, silent, ask). The text is put on one line; with lines,
        each of its lines stays one.
        A subscription the browser has dropped is forgotten."""
        body = "\n".join(" ".join(line.split()) for line in str(body).splitlines() if line.strip()) if lines \
            else " ".join(str(body).split())
        message = {"title": title, "body": body if len(body) <= _MAX_BODY else body[:_MAX_BODY - 1].rstrip() + "…", "tag": tag,
                   "url": url, **(extra or {})}
        sent: dict[str, int] = {}
        for sub in list(self._subs):
            if (only is not None and sub["device"] not in only) or (skip and sub["device"] in skip):
                continue
            try:
                status = await asyncio.to_thread(self._send, sub, message)
            except Exception:  # a subscription whose key will not even load: as good as gone
                status = 410
            sent[sub["device"]] = status
            if status in _GONE:
                self.unsubscribe(sub["endpoint"])
        return sent




_SESSION_DONE = {"done": "закончила", "waiting_answer": "ждёт ответа", "waiting_permission": "ждёт разрешения"}
_EVENT_SESSION = re.compile(r"\[событие\] Сессия (\S+)")
_NEWS_SHOWN = 6  # lines of news in the one notification; the app has them all
_GIST_CHARS = 160
_ENDED = {"yes": "Подтверждено", "no": "Отказано", "timeout": "Не дождался ответа", "dropped": "Вопрос снят"}


def gist(text: str, limit: int = _GIST_CHARS) -> str:
    """The first sentence or two of what a session said: what a glance at the phone needs."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end >= 20 else cut.rsplit(" ", 1)[0] + "…"


class Notifier:
    """Listens to what the assistant does (its journal) and tells the phones what they would otherwise miss.

    Three kinds of notifications, all only while the user is away (his last word came from a phone):
    - the answer to a request the phone sent (tag watson): a tap opens that answer in the conversation;
    - a question that waits for a yes (tag ask-<id>): with the buttons in the notification itself, kept on the
      screen until answered; when it is over the notification says how it ended;
    - the news (tag watson-news): what the assistant learned meanwhile, one notification for all of it, a line per
      session (finished, stopped, waits), its latest word replacing the earlier one. A session that waits for a
      permission comes besides as one of its own (tag perm-<name>) with a button that opens it.
    """

    def __init__(self, push: Push, log: Callable[[str, str], None] | None = None,
                 spawn: Callable[[Coroutine], Any] | None = None, entry: Callable[[], int | None] | None = None) -> None:
        self.push = push
        self._log = log or (lambda kind, text: None)
        self._spawn = spawn or self._background
        self._entry = entry or (lambda: None)  # the id of the conversation's last entry: where a tap leads
        self._tasks: set[asyncio.Task] = set()
        self._from_phone: deque[str] = deque(maxlen=20)  # requests the phones have sent and the loop has not taken up yet
        self._said: list[str] = []  # the answer being given, sentence by sentence
        self._said_at: int | None = None  # the conversation entry of its first sentence
        self._about: str | None = None  # what is being said: "reply" to the phone, else the news key it is about
        self._looking: dict[int, str] = {}  # connection -> the device whose app is on its screen right now
        self._sessions: dict[str, tuple[str, int]] | None = None  # name -> (status, updated_at) as last seen
        self._news: dict[str, dict] = {}  # key -> {"seq", "session", "text", "at"}, oldest first
        self._news_seq = 0
        self.on_news: Callable[[list[dict]], None] | None = None
        self._ask: Any = None  # the question put to the phones now (asks.Question)
        self._ask_sent: set[str] = set()  # the devices it went to

    def _background(self, coro: Coroutine) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- what the phones tell

    def phone_asked(self, text: str) -> None:
        """A phone has sent this request: when the loop takes it up, the user is known to be away."""
        self._from_phone.append(text)

    def presence(self, connection: int, device: str, visible: bool) -> None:
        """A phone's app came to the screen or left it (visible False also when its connection is gone). A
        question it was not sent while it looked at the app comes as a notification once it stops looking."""
        if visible:
            self._looking[connection] = device
            return
        self._looking.pop(connection, None)
        if self._ask is not None and device not in self._ask_sent and device in self._targets():
            self._send_ask({device})

    def news_seen(self, upto: int) -> None:
        """The phone has shown the news up to this one: the next notification starts after it."""
        kept = {key: item for key, item in self._news.items() if item["seq"] > upto}
        if len(kept) != len(self._news):
            self._news = kept
            self._news_changed()

    @property
    def news(self) -> list[dict]:
        return [{"key": key, **item} for key, item in self._news.items()]

    # ---- what the assistant does

    def sessions(self, rows: list[dict]) -> None:
        """The sessions as the screen lists them, every time the list changes. One that has stopped since the last
        look (finished, or waits for an answer or a permission) goes into the news while the user is away: he
        is not there to hear the assistant say it. The first look only learns what there is."""
        now = {str(r["name"]): (str(r["status"]), int(r.get("updated_at") or 0)) for r in rows if r.get("name")}
        before, self._sessions = self._sessions, now
        if before is None:
            return
        for row in rows:
            name = str(row.get("name") or "")
            status, at = now.get(name, ("", 0))
            if status not in _SESSION_DONE or name not in before:
                continue
            was, was_at = before[name]
            if was == status and was_at == at:
                continue
            if was == status and status == "waiting_permission":
                continue  # the same request for a permission, only touched again
            if not self.push.away:
                continue
            if status == "waiting_permission":
                what = gist(row.get("now") or "")
                self._news_add(f"session:{name}", name, f"{name} ждёт разрешения" + (f": {what}" if what else ""), loud=False)
                self._tell(f"Сессия {name} ждёт разрешения",
                           (what + "\n" if what else "") + "Стоит, пока не разрешишь в ней самой.", f"perm-{name}",
                           url=f"/m#session={quote(name)}",
                           extra={"actions": [{"action": "open", "title": "Открыть"}], "require": True})
                continue
            what = gist(row.get("reply") or row.get("now") or row.get("title") or "")
            self._news_add(f"session:{name}", name, f"{name} {_SESSION_DONE[status]}" + (f": {what}" if what else ""))

    def on_log(self, kind: str, text: str) -> None:
        if kind == "heard":
            if text.startswith("("):  # a confirmation, silence, noise: neither a request nor a sign of where the user is
                return
            self._said, self._about = [], None
            if text.startswith("[событие]"):  # a program speaking, not the user
                return
            if self._from_phone and text in self._from_phone:
                self._from_phone.remove(text)
                self._set_away(True)
                self._about = "reply"
            else:
                self._set_away(False)
        elif kind == "event":
            self._said = []
            found = _EVENT_SESSION.match(text)
            self._about = f"session:{found.group(1)}" if found else None
        elif kind == "said":
            if not self._said:
                self._said_at = self._entry()
            self._said.append(text)
        elif kind == "state" and text == "CONFIRMING":
            self._said = []  # the question was said: it went as a notification of its own
        elif kind == "state" and text in ("IDLE", "FOLLOW_UP") and self._said:
            said, about, self._said, self._about = " ".join(self._said), self._about, [], None
            if about == "reply":
                self._tell("Ватсон", said, "watson", url=f"/m#said={self._said_at}" if self._said_at else "/m")
            elif self.push.away:  # the assistant on its own: news, about a session or not
                key = about or f"watson:{self._said_at or self._news_seq + 1}"
                name = key.split(":", 1)[1] if key.startswith("session:") else ""
                self._news_add(key, name, gist(said, 2 * _GIST_CHARS), loud=key not in self._news)

    # ---- the line of questions (watson.asks)

    def question_put(self, question: Any) -> None:
        """A question became the one asked. Put to the phone (the user is away), it goes as a notification with
        the buttons; asked at home, it is said there and nothing is sent."""
        self._ask, self._ask_sent = None, set()
        if not question.remote:
            return
        self._ask = question
        targets = self._targets()
        if targets:
            self._send_ask(targets)

    def question_ended(self, question: Any, how: str) -> None:
        """How a question ended: the notification with its buttons says so instead, so no stale button stays.
        One that nobody answered rings again; the others were ended by the user himself and come quietly."""
        sent = self._ask_sent if self._ask is question else set()
        if self._ask is question:
            self._ask, self._ask_sent = None, set()
        text = bare(question.text)
        if how == "timeout" and question.remote:
            sent = sent or self._targets()
            body = f"Не стал делать: {text}"
        else:
            body = text
        if sent:
            self._spawn(self._deliver(_ENDED.get(how, "Вопрос закрыт"), body, f"ask-{question.id}", sent,
                                      f"/m#ask={question.id}", {"ask": question.id, "silent": how != "timeout"}))

    def _send_ask(self, devices: set[str]) -> None:
        question = self._ask
        self._ask_sent |= devices
        actions = [{"action": "yes", "title": "Подтверждаю" if question.strict else "Да"}, {"action": "no", "title": "Нет"}]
        self._spawn(self._deliver("Ватсон ждёт подтверждения", bare(question.text), f"ask-{question.id}", devices,
                                  f"/m#ask={question.id}", {"ask": question.id, "actions": actions, "require": True}))

    # ---- the news

    def _news_add(self, key: str, session: str, text: str, loud: bool = True) -> None:
        self._news_seq += 1
        self._news.pop(key, None)  # the latest word about it, and at the end
        self._news[key] = {"seq": self._news_seq, "session": session, "text": text, "at": int(time.time())}
        self._news_changed()
        items = list(self._news.values())
        body = "\n".join("• " + item["text"] for item in items[-_NEWS_SHOWN:])
        if len(items) > _NEWS_SHOWN:
            body = f"…и ещё {len(items) - _NEWS_SHOWN}\n" + body
        only = items[0]["session"] if len(items) == 1 else ""
        self._tell("Пока тебя нет" + (f" · {len(items)}" if len(items) > 1 else ""), body, "watson-news",
                   url=f"/m#session={quote(only)}" if only else "/m#news", extra={"silent": not loud})

    def _news_changed(self) -> None:
        if self.on_news is not None:
            self.on_news(self.news)

    # ---- sending

    def _set_away(self, away: bool) -> None:
        if away != self.push.away:
            self.push.away = away
            self.push.save()
        if not away and self._news:  # he is back: what happened is told at home, or he sees it there
            self._news = {}
            self._news_changed()

    def _targets(self) -> set[str]:
        return self.push.devices() - set(self._looking.values())

    def _tell(self, title: str, body: str, tag: str, url: str = "/m", extra: dict | None = None) -> bool:
        """-> whether it went out (to be sent: the user is away, and some device does not have the app on screen)."""
        if not self.push.away or not body.strip():
            return False
        targets = self._targets()
        if targets:
            self._spawn(self._deliver(title, body, tag, targets, url, extra))
        return bool(targets)

    async def send(self, title: str, body: str) -> tuple[int, int]:
        """What the assistant sends on purpose: to every subscribed device, at home or not, looking or not.
        -> (delivered, devices)."""
        devices = self.push.devices()
        if not devices or not body.strip():
            return 0, len(devices)
        sent = await self.push.notify(title or "Ватсон", body, "watson-note")
        return sum(1 for status in sent.values() if 200 <= status < 300), len(devices)

    async def _deliver(self, title: str, body: str, tag: str, targets: set[str], url: str = "/m",
                       extra: dict | None = None) -> None:
        sent = await self.push.notify(title, body, tag, url=url, only=targets, extra=extra, lines=tag == "watson-news")
        failed = {device: status for device, status in sent.items() if not 200 <= status < 300}
        if failed:
            self._log("error", "Уведомление на телефон не ушло: " + ", ".join(
                "подписка устарела" if status in _GONE else "нет связи с сервисом уведомлений" if status == 0
                else f"сервис ответил {status}" for status in failed.values()))
