"""Parsing Telegram's raw answers, and the server itself.

The answers here are Telethon's own types, put through the wire format (bytes and back), the way the server
receives them. Real answers from the user's account are recorded with `python -m watson.telegram record`
into the session folder (never into git); when they are there, they are parsed too.
The network part is checked live in tests/test_telegram_live.py, after the user has signed in."""
import asyncio
import datetime as dt
import os
import sys
from pathlib import Path

import pytest
from telethon.tl import types
from telethon.tl.types import contacts, messages, users

from watson import telegram as tg
from watson.telegram import (contact_of, dialogs_of, found_of, load_answer, messages_of, name_matches, render_contact,
                             render_dialogs, render_messages, render_search)

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
ME, IVAN, BOT = 1000, 2001, 3001
GROUP, CHANNEL = 4001, 1500000001  # a basic group (-4001) and a supergroup (-1001500000001)


def wire(obj):
    """The object as the server gets it from Telegram."""
    return load_answer(bytes(obj))


def user(uid, first, last=None, username=None, **kw):
    return types.User(id=uid, access_hash=uid * 7, first_name=first, last_name=last, username=username, **kw)


ME_U = user(ME, "Алекс", is_self=True, username="alex", phone="79990000000")
IVAN_U = user(IVAN, "Иван", "Петров", username="ivanp", phone="79991112233", contact=True, mutual_contact=True,
              status=types.UserStatusOffline(was_online=dt.datetime(2026, 12, 11, 13, 5, tzinfo=UTC)))
BOT_U = user(BOT, "Погода", bot=True, bot_info_version=1)
GROUP_C = types.Chat(id=GROUP, title="Семья", photo=types.ChatPhotoEmpty(), participants_count=4,
                     date=dt.datetime(2020, 1, 1, tzinfo=UTC), version=1)
CHANNEL_C = types.Channel(id=CHANNEL, title="Барахолка Тушино", photo=types.ChatPhotoEmpty(),
                          date=dt.datetime(2021, 1, 1, tzinfo=UTC), megagroup=True, access_hash=99, participants_count=812)


def msg(mid, peer, text="", sender=None, out=False, minutes_ago=0, **kw):
    return types.Message(id=mid, peer_id=peer, date=NOW - dt.timedelta(minutes=minutes_ago), message=text, out=out,
                         from_id=types.PeerUser(sender) if sender else None, **kw)


def notify(muted=False):
    return types.PeerNotifySettings(mute_until=NOW + dt.timedelta(days=365) if muted else None)


def dialog(peer, top, unread=0, mentions=0, muted=False, **kw):
    return types.Dialog(peer=peer, top_message=top, read_inbox_max_id=0, read_outbox_max_id=0, unread_count=unread,
                        unread_mentions_count=mentions, unread_reactions_count=0, unread_poll_votes_count=0, notify_settings=notify(muted), **kw)


def dialogs_answer():
    return wire(messages.DialogsSlice(
        count=4,
        dialogs=[
            dialog(types.PeerUser(IVAN), 50, unread=2, pinned=True),
            dialog(types.PeerChannel(CHANNEL), 900, unread=37, mentions=1, muted=True),
            dialog(types.PeerChat(GROUP), 12),
            dialog(types.PeerUser(ME), 3),
        ],
        messages=[
            msg(50, types.PeerUser(IVAN), "Ты  где?\nЖду у входа", sender=IVAN),
            msg(900, types.PeerChannel(CHANNEL), "Продам велосипед", sender=IVAN, minutes_ago=60 * 30),
            msg(12, types.PeerChat(GROUP), "", sender=ME, out=True, minutes_ago=5,
                media=types.MessageMediaPhoto(photo=types.PhotoEmpty(id=1))),
            msg(3, types.PeerUser(ME), "список покупок", sender=ME, out=True),
        ],
        chats=[GROUP_C, CHANNEL_C],
        users=[ME_U, IVAN_U],
    ))


def test_dialogs_carry_names_kinds_unread_and_the_last_message():
    got = {d["name"]: d for d in dialogs_of(dialogs_answer(), now=NOW)}
    assert list(got) == ["Иван Петров", "Барахолка Тушино", "Семья", "Избранное"]
    ivan = got["Иван Петров"]
    assert (ivan["id"], ivan["kind"], ivan["username"], ivan["unread"], ivan["pinned"]) == (IVAN, "личный", "ivanp", 2, True)
    assert ivan["last"]["from"] == "Иван Петров" and ivan["last"]["text"].startswith("Ты")
    flea = got["Барахолка Тушино"]
    assert flea["id"] == -1001500000001 and flea["kind"] == "группа" and flea["muted"] and flea["mentions"] == 1
    assert got["Семья"]["id"] == -GROUP and got["Семья"]["last"]["from"] == "я" and got["Семья"]["last"]["media"] == "фото"


def test_only_unread_dialogs_when_asked():
    assert [d["name"] for d in dialogs_of(dialogs_answer(), unread_only=True, now=NOW)] == ["Иван Петров", "Барахолка Тушино"]


def test_rendered_dialogs_give_the_brain_ids_to_come_back_with_and_mark_the_text_as_data():
    text = render_dialogs(dialogs_of(dialogs_answer(), now=NOW), NOW)
    assert text.startswith(tg.DATA_NOTE)
    assert "Иван Петров (личный, id 2001, @ivanp) — непрочитанных 2" in text
    assert "Барахолка Тушино (группа, id -1001500000001, без звука) — непрочитанных 37, упоминаний 1" in text
    assert "Ты где? Жду у входа" in text  # the one-line preview folds the line break
    assert "10.12" in text  # yesterday's message carries its date, today's only the time
    assert render_dialogs([], NOW) == "Непрочитанных нет."


def history_answer():
    doc = lambda *attrs: types.MessageMediaDocument(document=types.Document(  # noqa: E731
        id=1, access_hash=1, file_reference=b"", date=NOW, mime_type="x", size=1, dc_id=2, attributes=list(attrs)))
    peer = types.PeerChannel(CHANNEL)
    return wire(messages.ChannelMessages(
        pts=1, count=200, topics=[], chats=[CHANNEL_C], users=[IVAN_U, ME_U, BOT_U],
        messages=[  # newest first, as Telegram sends them
            types.MessageService(id=909, peer_id=peer, date=NOW, from_id=types.PeerUser(IVAN),
                                 action=types.MessageActionPinMessage()),
            msg(908, peer, "", sender=IVAN, media=doc(types.DocumentAttributeAudio(duration=12, voice=True))),
            msg(907, peer, "", sender=IVAN, media=doc(types.DocumentAttributeVideo(duration=75, w=1, h=1, round_message=True))),
            msg(906, peer, "отчёт", sender=IVAN, media=doc(types.DocumentAttributeFilename(file_name="акт.pdf"))),
            msg(905, peer, "", sender=IVAN, media=doc(types.DocumentAttributeSticker(alt="👍", stickerset=types.InputStickerSetEmpty()),
                                                     types.DocumentAttributeImageSize(w=1, h=1))),
            msg(904, peer, "Уже продано", out=True, sender=ME, edit_date=NOW,
                reply_to=types.MessageReplyHeader(reply_to_msg_id=900)),
            msg(903, peer, "Смотри", sender=IVAN,
                fwd_from=types.MessageFwdHeader(date=NOW, from_id=types.PeerUser(BOT))),
            msg(902, peer, "Из скрытого", sender=IVAN, fwd_from=types.MessageFwdHeader(date=NOW, from_name="Аноним")),
            msg(901, peer, "", sender=IVAN, media=types.MessageMediaPoll(
                poll=types.Poll(id=1, hash=0, question=types.TextWithEntities(text="Когда встречаемся?", entities=[]), answers=[]),
                results=types.PollResults())),
            types.MessageEmpty(id=899, peer_id=peer),
        ],
    ))


def test_history_comes_oldest_first_with_senders_media_replies_and_forwards():
    got = messages_of(history_answer())
    assert [m["id"] for m in got] == [901, 902, 903, 904, 905, 906, 907, 908, 909]
    by = {m["id"]: m for m in got}
    assert by[901]["media"] == "опрос «Когда встречаемся?»"
    assert by[902]["forwarded"] == "Аноним" and by[903]["forwarded"] == "Погода"
    assert by[904]["from"] == "я" and by[904]["reply_to"] == 900 and by[904]["edited"]
    assert by[905]["media"] == "стикер 👍"
    assert by[906]["media"] == "файл акт.pdf" and by[906]["text"] == "отчёт"
    assert by[907]["media"] == "кружок 1:15" and by[908]["media"] == "голосовое 0:12"
    assert by[909]["media"] == "закрепил сообщение" and by[909]["from"] == "Иван Петров"


def test_rendered_history_reads_as_a_conversation():
    text = render_messages("Барахолка Тушино", messages_of(history_answer()), NOW)
    assert text.splitlines()[:2] == [tg.DATA_NOTE, "«Барахолка Тушино», от старых к новым:"]
    assert "[904] 15:00 я: ответ на [900] (изм.) Уже продано" in text
    assert "[903] 15:00 Иван Петров: переслано от Погода Смотри" in text
    assert "[908] 15:00 Иван Петров: [голосовое 0:12]" in text
    assert render_messages("X", [], NOW) == "В «X» таких сообщений нет."


def test_a_message_from_someone_not_in_the_answer_is_named_by_id_not_dropped():
    answer = wire(messages.Messages(messages=[msg(1, types.PeerChat(GROUP), "привет", sender=5555)], topics=[], chats=[GROUP_C], users=[]))
    assert messages_of(answer)[0]["from"] == "id 5555"


def test_global_search_names_the_chat_of_every_message_and_the_matching_people():
    found = wire(contacts.Found(my_results=[types.PeerUser(IVAN)], results=[types.PeerChannel(CHANNEL), types.PeerUser(IVAN)],
                                chats=[CHANNEL_C], users=[IVAN_U]))
    people = found_of(found)
    assert [(p["name"], p["kind"]) for p in people] == [("Иван Петров", "личный"), ("Барахолка Тушино", "группа")]
    assert people[1]["members"] == 812
    hits = wire(messages.MessagesSlice(count=2, messages=[msg(900, types.PeerChannel(CHANNEL), "Продам велосипед", sender=IVAN),
                                                          msg(50, types.PeerUser(IVAN), "про велосипед", sender=IVAN, minutes_ago=1)],
                                       topics=[], chats=[CHANNEL_C], users=[IVAN_U]))
    text = render_search(people, hits, NOW)
    assert "Иван Петров (личный, id 2001, @ivanp)" in text
    assert "[50] 14:59 в «Иван Петров, id 2001» Иван Петров: про велосипед" in text
    assert "[900] 15:00 в «Барахолка Тушино, id -1001500000001» Иван Петров: Продам велосипед" in text
    assert render_search([], wire(messages.Messages(messages=[], topics=[], chats=[], users=[])), NOW) == "Ничего не нашёл."


def test_a_contact_card():
    full = wire(users.UserFull(
        full_user=types.UserFull(id=IVAN, settings=types.PeerSettings(), notify_settings=notify(), common_chats_count=3,
                                 about="Сантехник, звонить после 10", birthday=types.Birthday(day=7, month=3)),
        chats=[], users=[IVAN_U]))
    c = contact_of(full, NOW)
    assert (c["name"], c["phone"], c["status"], c["birthday"], c["mutual"]) == ("Иван Петров", "+79991112233", "был(а) 13:05", "07.03", True)
    text = render_contact(c)
    assert "О себе: Сантехник, звонить после 10" in text and "В контактах: взаимно" in text and "Бот" not in text


def test_names_of_odd_accounts():
    assert tg.name_of(user(7, "", username="only_nick")) == "@only_nick"
    assert tg.name_of(user(8, "", deleted=True)) == "Удалённый аккаунт"
    assert tg.kind_of(BOT_U) == "бот" and tg.kind_of(ME_U) == "Избранное"
    assert tg.kind_of(types.Channel(id=1, title="Новости", photo=types.ChatPhotoEmpty(), date=NOW, broadcast=True)) == "канал"


@pytest.mark.parametrize("said,ok", [
    ("Иван Петров", True), ("иван", True), ("Петров", True), ("@ivanp", True), ("ivanp", True), ("Иван  Петров!", True),
    ("Ивану", False), ("Мама", False), ("", False), ("ив", False),
])
def test_the_name_the_user_heard_must_be_the_chats(said, ok):
    assert name_matches(said, IVAN_U) is ok


def test_saved_messages_answer_to_their_russian_name():
    assert name_matches("Избранное", ME_U) and name_matches("Алекс", ME_U)


def test_the_brain_is_told_how_to_start_the_server_from_this_checkout():
    cfg = tg.mcp_server("~/x")
    assert cfg["command"] == sys.executable and cfg["args"] == ["-m", "watson.telegram", "serve", "--home", "~/x"]
    assert Path(cfg["env"]["PYTHONPATH"], "watson", "telegram.py").is_file()


def test_the_server_starts_and_says_how_to_sign_in_when_nobody_has(tmp_path):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    cfg = tg.mcp_server(str(tmp_path / "empty"))

    async def go():
        params = StdioServerParameters(command=cfg["command"], args=cfg["args"], env={**os.environ, **cfg["env"]})
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            result = await session.call_tool("list_dialogs", {"unread_only": True})
            return names, result

    names, result = asyncio.run(go())
    assert names == {"list_dialogs", "read_messages", "search", "get_contact", "download_media", "send_message", "reply", "forward_messages",
                     "delete_messages", "edit_message", "join_chat", "leave_chat"}
    assert result.is_error and "watson.telegram login" in result.content[0].text
    assert not (tmp_path / "empty").exists()  # serving never creates a session by itself


def test_what_a_message_carries_to_disk():
    got = {m.id: tg.attachment_of(m) for m in history_answer().messages}
    assert got[906] == {"name": "906_акт.pdf", "size": 1, "kind": "файл акт.pdf", "image": False}
    assert got[908]["name"].startswith("908_голосовое") and got[907]["name"].startswith("907_кружок")
    assert got[905]["image"] is False  # a sticker is not a picture to look at
    assert got[901] is None and got[909] is None  # a poll, a service message
    peer = types.PeerUser(IVAN)
    photo = types.Photo(id=5, access_hash=1, file_reference=b"", date=NOW, dc_id=2, sizes=[
        types.PhotoStrippedSize(type="i", bytes=b"xx"), types.PhotoSize(type="m", w=320, h=240, size=20_000),
        types.PhotoSizeProgressive(type="y", w=1280, h=960, sizes=[10_000, 90_000, 240_000])])
    shot = wire(messages.Messages(messages=[
        msg(60, peer, "вот скрин", sender=IVAN, media=types.MessageMediaPhoto(photo=photo)),
        msg(61, peer, "", sender=IVAN, media=types.MessageMediaDocument(document=types.Document(
            id=2, access_hash=1, file_reference=b"", date=NOW, mime_type="image/png", size=345_678, dc_id=2,
            attributes=[types.DocumentAttributeFilename(file_name="../../.bashrc/Снимок экрана.png")]))),
        msg(62, peer, "https://example.com", sender=IVAN, media=types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1))),
        msg(63, peer, "", sender=IVAN, media=types.MessageMediaPhoto(photo=types.PhotoEmpty(id=9))),
    ], topics=[], chats=[], users=[IVAN_U]))
    found = {m.id: tg.attachment_of(m) for m in shot.messages}
    assert found[60] == {"name": "60_photo.jpg", "size": 240_000, "kind": "фото", "image": True}
    assert found[61]["image"] and found[61]["size"] == 345_678
    assert "/" not in found[61]["name"] and found[61]["name"].endswith("Снимок экрана.png") and not found[61]["name"].startswith("61_.")
    assert found[62] is None and found[63] is None  # a link preview; a photo that expired


def test_safe_names_and_sizes():
    assert tg._safe("....") == "file"
    assert len(tg._safe("а" * 300 + ".pdf")) <= 120 and tg._safe("а" * 300 + ".pdf").endswith(".pdf")
    assert tg.human_size(512) == "512 Б" and tg.human_size(345_678) == "337.6 КБ" and tg.human_size(5 << 20) == "5 МБ"


SAMPLES = Path(os.path.expanduser(tg.HOME)) / "samples"


@pytest.mark.skipif(not SAMPLES.is_dir(), reason="нет записанных ответов: python -m watson.telegram record")
def test_recorded_answers_from_the_users_account_parse():
    now = dt.datetime.now().astimezone()
    files = sorted(SAMPLES.glob("*.tl"))
    assert files
    for path in files:
        answer = load_answer(path.read_bytes())
        if path.stem == "dialogs":
            items = dialogs_of(answer, now=now)
            assert items and all(d["name"] and isinstance(d["id"], int) for d in items)
            render_dialogs(items, now)
        elif path.stem == "full_user":
            render_contact(contact_of(answer, now))
        elif path.stem == "contacts_found":
            found_of(answer)
        else:
            items = messages_of(answer)
            for m in getattr(answer, "messages", []):
                tg.attachment_of(m)
            assert all(m["from"] for m in items)
            render_messages(path.stem, items, now)


def test_in_saved_messages_his_own_posts_are_his_though_telegram_does_not_mark_them_out():
    answer = wire(messages.Messages(messages=[msg(7, types.PeerUser(ME), "заметка", sender=ME)], topics=[], chats=[], users=[ME_U]))
    assert messages_of(answer)[0]["from"] == "я"
