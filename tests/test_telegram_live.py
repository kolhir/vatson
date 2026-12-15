"""The network part, live, on the user's account after he has signed in (python -m watson.telegram login).

Off by default. WATSON_TELEGRAM_LIVE=1 reads; WATSON_TELEGRAM_LIVE=write also sends, replies, forwards, edits and
deletes, only in his Saved Messages and only what it sent itself. Works on a copy of the session, so the running
assistant's server is never locked out."""
import asyncio
import os
import shutil
from pathlib import Path

import pytest

from watson.telegram import HOME, SESSION, Telegram, TelegramError

LIVE = os.environ.get("WATSON_TELEGRAM_LIVE", "")
SOURCE = Path(os.path.expanduser(HOME)) / f"{SESSION}.session"
pytestmark = pytest.mark.skipif(not LIVE or not SOURCE.exists(), reason="живой Телеграм: WATSON_TELEGRAM_LIVE=1 после входа")


@pytest.fixture
def account(tmp_path):
    copy = tmp_path / "copy.session"
    shutil.copy(SOURCE, copy)
    return Telegram(HOME, session=copy)


def run(account, coro):
    async def go():
        try:
            return await coro
        finally:
            await account.close()
    return asyncio.run(go())


def test_reading(account):
    async def go():
        dialogs = await account.list_dialogs(False, 20)
        saved = await account.read_messages("me", 5, 0, False)
        found = await account.search("а", "", 5)
        first = next(line for line in dialogs.splitlines()[1:] if "(личный" in line)
        who = first.split("id ", 1)[1].split(",")[0].split(")")[0]
        card = await account.contact(who)
        return dialogs, saved, found, card
    dialogs, saved, found, card = run(account, go())
    assert "id " in dialogs and ("Избранное" in saved or "нет" in saved) and found and "Имя:" in card


@pytest.mark.skipif(LIVE != "write", reason="запись: WATSON_TELEGRAM_LIVE=write (только «Избранное»)")
def test_writing_in_saved_messages(account):
    async def go():
        sent = await account.send("me", "Избранное", "Проверка Ватсона: отправка")
        first = int(sent.rsplit(" ", 1)[1].rstrip("."))
        await account.edit("me", "Избранное", first, "Проверка Ватсона: правка")
        replied = await account.send("me", "Избранное", "Проверка Ватсона: ответ", reply_to=first)
        second = int(replied.rsplit(" ", 1)[1].rstrip("."))
        await account.forward("me", "Избранное", [first], "me", "Избранное")
        history = await account.read_messages("me", 5, 0, False)
        with pytest.raises(TelegramError, match="называется"):
            await account.send("me", "Мама", "не должно уйти")
        ids = [int(line[1:].split("]")[0]) for line in history.splitlines() if line.startswith("[") and "Проверка Ватсона" in line]
        await account.delete("me", "Избранное", sorted({first, second, *ids}), True)
        after = await account.read_messages("me", 10, 0, False)
        return history, after
    history, after = run(account, go())
    # forwarding his own post into Saved Messages carries no forward header: the copy is a second «правка»
    assert history.count("Проверка Ватсона: правка") == 2 and "(изм.)" in history and "ответ на" in history
    assert "я: Проверка Ватсона" in history  # his posts there are not marked `out`, yet they are his
    assert "Проверка Ватсона" not in after


@pytest.mark.skipif(LIVE != "write", reason="запись: WATSON_TELEGRAM_LIVE=write (только «Избранное»)")
def test_downloading_what_a_message_carries(account, tmp_path):
    picture = tmp_path / "проверка.png"
    picture.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                                      "0000000d49444154789c6360f8ffff3f0005fe02fe0dc7d9b50000000049454e44ae426082"))

    async def go():
        c = await account.client()
        sent = await c.send_file("me", str(picture), force_document=True, caption="Проверка Ватсона: файл")
        try:
            return await account.download("me", [sent.id], 50), sent.id
        finally:
            await c.delete_messages("me", [sent.id])
    said, mid = run(account, go())
    path = Path(said.splitlines()[1].split("] ", 1)[1].split(" (", 1)[0])
    assert path.name == f"{mid}_проверка.png" and path.read_bytes() == picture.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600 and "открой её Read" in said
    path.unlink()
