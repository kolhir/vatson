import asyncio
import base64
import json
import os
import stat

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from watson.asks import Question
from watson.push import Notifier, Push, encrypt, gist

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc"
NOW = 1_800_000_000.0


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Phone:
    """The browser's side of a subscription: its own key pair and secret, and the reading of what is sent to it."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = self.key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.auth = os.urandom(16)

    def keys(self) -> tuple[str, str]:
        return b64(self.public), b64(self.auth)

    def read(self, body: bytes) -> bytes:
        """RFC 8291, written here apart from the code under test."""
        salt, size, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
        sender, sealed = body[21:21 + idlen], body[21 + idlen:]
        assert idlen == 65 and sender[0] == 4 and size == 4096 and len(sealed) <= size
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))

        def hkdf(salt: bytes, key: bytes, info: bytes, length: int) -> bytes:
            return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(key)

        ikm = hkdf(self.auth, shared, b"WebPush: info\x00" + self.public + sender, 32)
        key, nonce = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16), hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
        plain = AESGCM(key).decrypt(nonce, sealed, None)
        assert plain[-1:] == b"\x02"  # the mark of the last record
        return plain[:-1]


class Service:
    """Stands in for the browsers' push service: keeps what was posted and answers as told."""

    def __init__(self) -> None:
        self.posted: list[tuple[str, dict, bytes]] = []
        self.status: dict[str, int] = {}

    def __call__(self, url: str, headers: dict, body: bytes) -> int:
        self.posted.append((url, headers, body))
        return self.status.get(url, 201)


class Later:
    """Notifier's spawn: keeps what it wants sent, sends it when the test says so."""

    def __init__(self) -> None:
        self.waiting: list = []

    def __call__(self, coro) -> None:
        self.waiting.append(coro)

    def run(self) -> None:
        waiting, self.waiting = self.waiting, []
        for coro in waiting:
            asyncio.run(coro)


def away(tmp_path, devices=("phone",)):
    """A notifier whose user is away, with these devices subscribed -> notifier, service, {device: Phone}, read."""
    service, later, lines = Service(), Later(), []
    notifier = Notifier(Push(tmp_path / "push.json", post=service, now=lambda: NOW), lambda kind, text: lines.append((kind, text)), spawn=later)
    phones = {}
    for name in devices:
        phones[name] = Phone()
        assert notifier.push.subscribe(name, f"{ENDPOINT}-{name}", *phones[name].keys())

    def sent() -> list[tuple[str, dict]]:
        """Everything sent since the last look: (device, the message as its phone reads it)."""
        later.run()
        got = [(url.rsplit("-", 1)[1], json.loads(phones[url.rsplit("-", 1)[1]].read(body))) for url, _, body in service.posted]
        service.posted.clear()
        return got

    notifier.phone_asked("что нового")
    notifier.on_log("heard", "что нового")
    assert notifier.push.away is True
    notifier.lines, notifier.service = lines, service
    return notifier, sent


# ---- the message itself --------------------------------------------------------------------------------------

def test_what_is_encrypted_for_a_phone_is_read_by_that_phone_and_by_no_other():
    phone, other = Phone(), Phone()
    text = "Готово. Сессия закончила.".encode()
    body = encrypt(text, phone.public, phone.auth)
    assert phone.read(body) == text
    assert text not in body and body != encrypt(text, phone.public, phone.auth)  # a fresh key and salt every time
    for wrong in (lambda: other.read(body), lambda: Phone.read(_with_auth(phone, os.urandom(16)), body)):
        try:
            wrong()
        except Exception:
            continue
        raise AssertionError("read without the right key")


def _with_auth(phone: Phone, auth: bytes) -> Phone:
    twin = Phone()
    twin.key, twin.public, twin.auth = phone.key, phone.public, auth
    return twin


async def test_a_notification_is_posted_encrypted_and_signed_with_this_installations_key(tmp_path):
    service, phone = Service(), Phone()
    push = Push(tmp_path / "push.json", post=service, now=lambda: NOW)
    assert push.subscribe("phone", ENDPOINT, *phone.keys())
    assert await push.notify("Ватсон", "Привет.") == {"phone": 201}
    (url, headers, body), = service.posted
    assert url == ENDPOINT and headers["Content-Encoding"] == "aes128gcm" and int(headers["TTL"]) > 0
    assert json.loads(phone.read(body)) == {"title": "Ватсон", "body": "Привет.", "tag": "watson", "url": "/m"}

    scheme, _, rest = headers["Authorization"].partition(" ")
    fields = dict(part.strip().split("=", 1) for part in rest.split(","))
    assert scheme == "vapid" and set(fields) == {"t", "k"} and fields["k"] == push.public_key
    head, claims, signature = fields["t"].split(".")
    assert json.loads(unb64(head)) == {"typ": "JWT", "alg": "ES256"}
    told = json.loads(unb64(claims))
    assert told["aud"] == "https://fcm.googleapis.com" and told["sub"].startswith("mailto:")
    assert NOW < told["exp"] <= NOW + 24 * 3600
    raw = unb64(signature)
    assert len(raw) == 64
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(fields["k"]))
    key.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
               f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))  # raises when the signature is not this key's


async def test_a_long_text_is_cut_to_six_hundred_characters_and_put_on_one_line(tmp_path):
    service, phone = Service(), Phone()
    push = Push(tmp_path / "push.json", post=service)
    push.subscribe("phone", ENDPOINT, *phone.keys())
    await push.notify("Ватсон", "слово \n" * 400)
    await push.notify("Ватсон", "раз\n\nдва   три")
    long, short = (json.loads(phone.read(body))["body"] for _, _, body in service.posted)
    assert len(long) == 600 and long.endswith("слово…") and "\n" not in long and "  " not in long
    assert short == "раз два три"


# ---- who is subscribed -----------------------------------------------------------------------------------------

def test_only_an_address_at_a_browsers_push_service_with_real_keys_is_taken(tmp_path):
    push, (key, auth) = Push(tmp_path / "push.json", post=Service()), Phone().keys()
    for endpoint in ("https://fcm.googleapis.com/fcm/send/a", "https://updates.push.services.mozilla.com/wpush/v2/a",
                     "https://web.push.apple.com/a", "https://db5p.notify.windows.com/w/?token=a"):
        assert push.subscribe("phone", endpoint, key, auth), endpoint
    assert push.devices() == {"phone"}
    for endpoint in ("http://fcm.googleapis.com/fcm/send/a", "https://evil.example/fcm.googleapis.com", "https://127.0.0.1:8765/api/say",
                     "https://fcm.googleapis.com.evil.example/a", "https://evilpush.apple.com/a", "https://push.services.mozilla.com.evil.example/a",
                     "https://fcm.googleapis.com@evil.example/a", "file:///etc/passwd", "", "https://fcm.googleapis.com/" + "a" * 2000):
        assert not push.subscribe("other", endpoint, key, auth), endpoint
    good = "https://fcm.googleapis.com/fcm/send/b"
    not_a_point = b64(b"\x04" + b"\x01" * 64)
    for bad_key, bad_auth in ((key[:-4], auth), (not_a_point, auth), ("", auth), ("не ключ", auth), (key, auth[:-2]), (key, ""), (key, b64(b"x" * 17))):
        assert not push.subscribe("other", good, bad_key, bad_auth), (bad_key, bad_auth)
    assert not push.subscribe("", good, key, auth)  # nobody's
    assert push.devices() == {"phone"}


def test_an_address_subscribed_again_belongs_to_whoever_came_last(tmp_path):
    push, (key, auth) = Push(tmp_path / "push.json", post=Service()), Phone().keys()
    assert push.subscribe("a", ENDPOINT, key, auth) and push.subscribe("b", ENDPOINT, key, auth)
    assert push.devices() == {"b"} and push.subscribed("b", ENDPOINT) and not push.subscribed("a", ENDPOINT)
    assert push.forget_device("b") and not push.forget_device("b") and push.devices() == set()


async def test_a_subscription_the_browser_has_dropped_is_forgotten_and_a_passing_failure_is_not(tmp_path):
    service = Service()
    push = Push(tmp_path / "push.json", post=service)
    for name in ("gone404", "gone410", "offline", "broken", "fine"):
        push.subscribe(name, f"{ENDPOINT}-{name}", *Phone().keys())
    service.status = {f"{ENDPOINT}-gone404": 404, f"{ENDPOINT}-gone410": 410, f"{ENDPOINT}-offline": 0, f"{ENDPOINT}-broken": 500}
    assert await push.notify("Ватсон", "Привет.") == {"gone404": 404, "gone410": 410, "offline": 0, "broken": 500, "fine": 201}
    assert push.devices() == {"offline", "broken", "fine"}
    assert Push(tmp_path / "push.json").devices() == {"offline", "broken", "fine"}  # and it is written down


async def test_a_notification_goes_only_to_the_devices_named_and_not_to_those_left_out(tmp_path):
    service = Service()
    push = Push(tmp_path / "push.json", post=service)
    for name in ("a", "b", "c"):
        push.subscribe(name, f"{ENDPOINT}-{name}", *Phone().keys())
    assert set(await push.notify("Ватсон", "Привет.", only={"a", "b"}, skip={"b"})) == {"a"}
    assert set(await push.notify("Ватсон", "Привет.", skip={"a"})) == {"b", "c"}
    assert await push.notify("Ватсон", "Привет.", only=set()) == {}


def test_the_key_the_subscriptions_and_where_the_user_is_outlive_a_restart(tmp_path):
    path = tmp_path / "ui" / "push.json"
    first = Push(path, post=Service())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600  # the key is written down as soon as it is made
    assert first.subscribe("phone", ENDPOINT, *Phone().keys())
    first.away = True
    first.save()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and not path.with_suffix(".tmp").exists()
    second = Push(path, post=Service())
    assert second.public_key == first.public_key and len(unb64(first.public_key)) == 65
    assert second.devices() == {"phone"} and second.subscribed("phone", ENDPOINT) and second.away is True


def test_a_spoiled_file_gives_a_new_key_and_no_subscriptions(tmp_path):
    path = tmp_path / "push.json"
    first = Push(path, post=Service())
    first.subscribe("phone", ENDPOINT, *Phone().keys())
    saved = json.loads(path.read_text("utf-8"))
    for spoiled in ("не json", "[]", json.dumps({**saved, "key": "zz"}), json.dumps({"subs": saved["subs"], "away": True})):
        path.write_text(spoiled, "utf-8")
        again = Push(path, post=Service())
        assert again.public_key != first.public_key and again.devices() == set() and again.away is False
    path.write_text(json.dumps({**saved, "subs": [{"device": "phone"}, "x", saved["subs"][0]]}), "utf-8")
    assert Push(path, post=Service()).devices() == {"phone"}  # a broken line does not take the good ones with it
    assert Push(None).public_key  # no file at all: it still works, for the time it lives


# ---- what is worth a notification, and for whom ------------------------------------------------------------------

def test_an_answer_to_a_request_from_a_phone_comes_as_one_notification_when_it_is_all_said(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.on_log("state", "THINKING")
    notifier.on_log("tool", "Bash")
    notifier.on_log("state", "SPEAKING")
    notifier.on_log("said", "Три сессии работают.")
    notifier.on_log("state", "THINKING")
    notifier.on_log("state", "SPEAKING")
    notifier.on_log("said", "Одна ждёт тебя.")
    assert sent() == []  # not sentence by sentence
    notifier.on_log("state", "IDLE")
    assert sent() == [("phone", {"title": "Ватсон", "body": "Три сессии работают. Одна ждёт тебя.", "tag": "watson", "url": "/m"})]
    notifier.on_log("state", "IDLE")
    assert sent() == []  # and once
    assert notifier.lines == []


def test_a_request_made_at_home_sends_nothing_and_means_the_user_is_back(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.on_log("heard", "который час")  # not one the phone sent
    assert notifier.push.away is False and Push(tmp_path / "push.json").away is False
    notifier.on_log("said", "Половина пятого.")
    notifier.on_log("state", "IDLE")
    assert sent() == []
    notifier.phone_asked("а теперь")
    notifier.on_log("heard", "а теперь")
    assert Push(tmp_path / "push.json").away is True  # kept for the assistant's own restart
    notifier.on_log("said", "Без двадцати.")
    notifier.on_log("state", "FOLLOW_UP")
    assert [told["body"] for _, told in sent()] == ["Без двадцати."]


def test_the_same_words_said_at_home_after_the_phone_said_them_are_not_taken_for_the_phones(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.on_log("heard", "что нового")  # the phone's request was taken up already, in away()
    assert notifier.push.away is False


def test_a_device_whose_app_is_on_its_screen_gets_no_notification(tmp_path):
    notifier, sent = away(tmp_path, ("phone", "tablet"))

    def answer() -> list[str]:
        notifier.on_log("said", "Готово.")
        notifier.on_log("state", "IDLE")
        return sorted(device for device, _ in sent())

    notifier.presence(1, "phone", True)
    assert answer() == ["tablet"]
    notifier.presence(2, "tablet", True)
    assert answer() == [] and notifier.lines == []
    notifier.presence(1, "phone", False)  # went to the background, or its connection is gone
    assert answer() == ["phone"]
    notifier.presence(3, "tablet", True)
    notifier.presence(2, "tablet", False)  # an old connection closing after the new one opened
    assert answer() == ["phone"]
    notifier.presence(3, "tablet", False)
    notifier.presence(3, "tablet", False)
    assert answer() == ["phone", "tablet"]


def test_lines_that_are_not_the_users_requests_do_not_tell_where_the_user_is(tmp_path):
    notifier, sent = away(tmp_path)
    for line in ("(тишина)", "(не разобрал: «э»)", "(подтверждение) нет", "[событие] Сессия crm-12 закончила."):
        notifier.on_log("heard", line)
        assert notifier.push.away is True, line
    notifier.on_log("heard", "я дома")
    for line in ("(тишина)", "[событие] Сессия crm-12 закончила."):
        notifier.on_log("heard", line)
        assert notifier.push.away is False, line


def test_a_new_request_drops_what_was_being_said_before_it(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.on_log("said", "Начало ответа, который перебили.")
    notifier.phone_asked("стоп, другое")
    notifier.on_log("heard", "стоп, другое")
    notifier.on_log("said", "Хорошо.")
    notifier.on_log("state", "IDLE")
    assert [told["body"] for _, told in sent()] == ["Хорошо."]


def test_a_long_answer_is_cut_in_the_notification(tmp_path):
    notifier, sent = away(tmp_path)
    for _ in range(100):
        notifier.on_log("said", "Очень длинный ответ.")
    notifier.on_log("state", "IDLE")
    (_, told), = sent()
    assert len(told["body"]) == 600 and told["body"].startswith("Очень длинный ответ. Очень") and told["body"].endswith("…")


def test_a_notification_that_did_not_go_is_written_to_the_journal(tmp_path):
    notifier, sent = away(tmp_path, ("phone", "tablet"))
    notifier.service.status = {f"{ENDPOINT}-phone": 0, f"{ENDPOINT}-tablet": 410}
    notifier.on_log("said", "Готово.")
    notifier.on_log("state", "IDLE")
    sent()
    (kind, text), = notifier.lines
    assert kind == "error" and "нет связи" in text and "устарела" in text
    assert notifier.push.devices() == {"phone"}


async def test_without_a_spawn_of_its_own_the_notifier_sends_in_the_background_of_the_running_loop(tmp_path):
    service, phone = Service(), Phone()
    notifier = Notifier(Push(tmp_path / "push.json", post=service))
    notifier.push.subscribe("phone", ENDPOINT, *phone.keys())
    notifier.phone_asked("привет")
    notifier.on_log("heard", "привет")
    notifier.on_log("said", "Привет.")
    notifier.on_log("state", "IDLE")
    for _ in range(200):
        if service.posted:
            break
        await asyncio.sleep(0.01)
    assert json.loads(phone.read(service.posted[0][2]))["body"] == "Привет."


# ---- sessions that stop while the user is away -------------------------------------------------------------------

def row(name, status, at, reply="", now="", title=""):
    return {"name": name, "status": status, "updated_at": at, "reply": reply, "now": now, "title": title}


def test_a_notification_the_assistant_sends_on_purpose_goes_to_every_phone_even_at_home(tmp_path):
    notifier, sent = away(tmp_path, ("phone", "tablet"))
    notifier.on_log("heard", "напомни мне на телефон")  # at home
    notifier.presence(1, "phone", True)  # and looking at the app
    assert asyncio.run(notifier.send("Напоминание", "Позвонить в банк.")) == (2, 2)
    got = sorted((device, told["title"], told["body"], told["tag"]) for device, told in sent())
    assert got == [("phone", "Напоминание", "Позвонить в банк.", "watson-note"), ("tablet", "Напоминание", "Позвонить в банк.", "watson-note")]
    notifier.service.status[f"{ENDPOINT}-tablet"] = 500
    assert asyncio.run(notifier.send("", "Ещё раз.")) == (1, 2)


# ---- the reply to the phone opens where it is in the conversation ------------------------------------------------

def test_a_tap_on_an_answer_opens_that_answer(tmp_path):
    notifier, sent = away(tmp_path)
    entries = iter([41, 42])
    notifier._entry = lambda: next(entries)
    notifier.on_log("said", "Готово.")
    notifier.on_log("said", "Ещё что-то?")
    notifier.on_log("state", "IDLE")
    assert [told["url"] for _, told in sent()] == ["/m#said=41"]  # the first sentence of the answer


# ---- questions: a notification with the buttons ------------------------------------------------------------------

def ask(id=3, text="Удалить папку build в crm? Скажи «подтверждаю» или «нет».", strict=True, remote=True):
    return Question(id, text, strict, remote=remote)


def test_a_question_put_to_the_phone_comes_with_its_buttons_and_stays_until_answered(tmp_path):
    notifier, sent = away(tmp_path)
    question = ask()
    notifier.question_put(question)
    assert sent() == [("phone", {"title": "Ватсон ждёт подтверждения", "body": "Удалить папку build в crm?", "tag": "ask-3",
                                 "url": "/m#ask=3", "ask": 3, "require": True,
                                 "actions": [{"action": "yes", "title": "Подтверждаю"}, {"action": "no", "title": "Нет"}]})]
    notifier.question_ended(question, "yes")  # answered: the buttons are taken off, quietly
    assert sent() == [("phone", {"title": "Подтверждено", "body": "Удалить папку build в crm?", "tag": "ask-3", "url": "/m#ask=3",
                                 "ask": 3, "silent": True})]
    lenient = ask(4, "Открыть сессию? Можно?", strict=False)
    notifier.question_put(lenient)
    assert sent()[0][1]["actions"][0] == {"action": "yes", "title": "Да"}


def test_a_question_asked_at_home_sends_nothing(tmp_path):
    notifier, sent = away(tmp_path)
    question = ask(remote=False)
    notifier.question_put(question)
    notifier.question_ended(question, "timeout")
    assert sent() == []


def test_a_question_nobody_answered_rings_again_and_says_what_was_not_done(tmp_path):
    notifier, sent = away(tmp_path)
    question = ask()
    notifier.question_put(question)
    sent()
    notifier.question_ended(question, "timeout")
    assert sent() == [("phone", {"title": "Не дождался ответа", "body": "Не стал делать: Удалить папку build в crm?", "tag": "ask-3",
                                 "url": "/m#ask=3", "ask": 3, "silent": False})]


def test_a_question_comes_to_a_phone_once_it_stops_looking_at_the_app(tmp_path):
    notifier, sent = away(tmp_path, ("phone", "tablet"))
    notifier.presence(1, "phone", True)
    question = ask()
    notifier.question_put(question)
    assert [device for device, _ in sent()] == ["tablet"]  # the phone shows it in the app
    notifier.presence(1, "phone", False)
    assert [(device, told["tag"]) for device, told in sent()] == [("phone", "ask-3")]
    notifier.presence(2, "phone", True)
    notifier.presence(2, "phone", False)
    assert sent() == []  # once
    notifier.question_ended(question, "dropped")
    assert sorted((device, told["title"]) for device, told in sent()) == [("phone", "Вопрос снят"), ("tablet", "Вопрос снят")]
    notifier.presence(3, "tablet", False)
    assert sent() == []  # over: nothing comes after


# ---- the news: what happened while the user is away, one notification for all of it --------------------------------

def row(name, status, at, reply="", now="", title=""):
    return {"name": name, "status": status, "updated_at": at, "reply": reply, "now": now, "title": title}


def test_sessions_that_stop_while_the_user_is_away_come_as_one_notification_with_the_gist(tmp_path):
    notifier, sent = away(tmp_path)
    shown = []
    notifier.on_news = shown.append
    notifier.sessions([row("crm-12", "done", 1, "старое"), row("lab", "working", 1)])  # the first look only learns
    assert sent() == []
    notifier.sessions([row("crm-12", "done", 1, "старое"), row("lab", "done", 2, "Тесты проходят. Подробности ниже: длинный отчёт.")])
    assert sent() == [("phone", {"title": "Пока тебя нет", "body": "• lab закончила: Тесты проходят. Подробности ниже: длинный отчёт.",
                                 "tag": "watson-news", "url": "/m#session=lab", "silent": False})]
    notifier.sessions([row("crm-12", "working", 2), row("lab", "done", 2, "Тесты проходят.")])
    notifier.sessions([row("crm-12", "waiting_answer", 3, "Какую ветку взять?"), row("lab", "done", 2, "Тесты проходят.")])
    told = sent()
    assert told == [("phone", {"title": "Пока тебя нет · 2", "tag": "watson-news", "url": "/m#news", "silent": False,
                               "body": "• lab закончила: Тесты проходят. Подробности ниже: длинный отчёт.\n• crm-12 ждёт ответа: Какую ветку взять?"})]
    assert [item["session"] for item in shown[-1]] == ["lab", "crm-12"] and notifier.lines == []


def test_a_session_that_waits_for_a_permission_comes_with_a_button_that_opens_it(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.sessions([row("crm-12", "working", 1)])
    notifier.sessions([row("crm-12", "waiting_permission", 4, now="Bash: rm -rf build")])
    told = {t["tag"]: t for _, t in sent()}
    assert told["perm-crm-12"] == {"title": "Сессия crm-12 ждёт разрешения", "body": "Bash: rm -rf build Стоит, пока не разрешишь в ней самой.",
                                   "tag": "perm-crm-12", "url": "/m#session=crm-12", "require": True,
                                   "actions": [{"action": "open", "title": "Открыть"}]}
    assert told["watson-news"]["silent"] is True  # the news has it too, without a second ring
    notifier.sessions([row("crm-12", "waiting_permission", 5, now="Bash: rm -rf build")])  # the same request, touched again
    assert sent() == []


def test_what_the_assistant_says_about_a_session_replaces_its_line_quietly(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.sessions([row("lab", "working", 1)])
    notifier.sessions([row("lab", "done", 2, "Готово. " + "очень длинный сырой отчёт " * 20)])
    assert len(sent()) == 1
    notifier.on_log("event", "[событие] Сессия lab закончила работу.")
    notifier.on_log("said", "Сессия lab закончила: тесты зелёные.")
    notifier.on_log("state", "IDLE")
    assert sent() == [("phone", {"title": "Пока тебя нет", "body": "• Сессия lab закончила: тесты зелёные.", "tag": "watson-news",
                                 "url": "/m#session=lab", "silent": True})]
    notifier.on_log("event", "[событие] Сессия other закончила работу.")  # one the news has not had yet
    notifier.on_log("said", "Сессия other закончила.")
    notifier.on_log("state", "IDLE")
    told = sent()
    assert told[0][1]["silent"] is False and told[0][1]["body"].endswith("• Сессия other закончила.")


def test_what_the_assistant_says_on_its_own_while_the_user_is_away_is_news_too(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.on_log("said", "Ответ на прошлый вопрос.")
    notifier.on_log("state", "IDLE")
    assert [t["tag"] for _, t in sent()] == ["watson"]
    notifier.on_log("said", "Фоновый помощник закончил проверку.")  # nobody asked: an announcement
    notifier.on_log("state", "IDLE")
    assert [(t["tag"], t["body"]) for _, t in sent()] == [("watson-news", "• Фоновый помощник закончил проверку.")]


def test_the_news_is_over_when_the_user_is_back_or_has_seen_it_on_the_phone(tmp_path):
    notifier, sent = away(tmp_path)
    notifier.sessions([row("a", "working", 1), row("b", "working", 1)])
    notifier.sessions([row("a", "done", 2, "A."), row("b", "working", 1)])
    seen = notifier.news[-1]["seq"]
    notifier.sessions([row("a", "done", 2, "A."), row("b", "done", 3, "B.")])
    notifier.news_seen(seen)
    assert [item["session"] for item in notifier.news] == ["b"]
    sent()
    notifier.on_log("heard", "я дома")
    assert notifier.news == []
    notifier.sessions([row("a", "working", 4), row("b", "done", 3, "B.")])
    notifier.sessions([row("a", "done", 5, "A2."), row("b", "done", 3, "B.")])
    assert sent() == [] and notifier.news == []  # at home it is heard there


def test_the_gist_is_the_first_sentences_that_fit():
    assert gist("Коротко.") == "Коротко."
    long = "Первая фраза отчёта. Вторая фраза. " + "слово " * 60
    assert gist(long) == "Первая фраза отчёта. Вторая фраза."
    assert gist("слово " * 60).endswith("…") and len(gist("слово " * 60)) <= 161
