import asyncio

from watson.asks import DROPPED, REFUSED, UNANSWERED, Asks, bare


class Put:
    """Stands in for VoiceLoop.ask: each question waits until the test answers it."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, bool]] = []  # (question, put to the phone)
        self.waits: list[asyncio.Future] = []

    async def __call__(self, text, strict, explain, remote, wait_s):
        self.asked.append((text, remote))
        future = asyncio.get_running_loop().create_future()
        self.waits.append(future)
        return await future

    def answer(self, how: str) -> None:
        self.waits[-1].set_result(how)


def line(away=False):
    put, lines, shown = Put(), [], []
    asks = Asks(put, lambda: away, lambda kind, text: lines.append((kind, text)))
    asks.on_change = lambda now, waiting, ended: shown.append((now and now["text"], [q["text"] for q in waiting]))
    return asks, put, lines, shown


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_one_question_is_asked_at_a_time_and_the_others_wait_in_order():
    asks, put, lines, shown = line()
    first = asyncio.ensure_future(asks.ask("Удалить build? Скажи «подтверждаю»."))
    second = asyncio.ensure_future(asks.ask("Отправить письмо? Скажи «подтверждаю»."))
    await settle()
    assert put.asked == [("Удалить build? Скажи «подтверждаю».", False)]  # only the first is put
    assert shown[-1] == ("Удалить build?", ["Отправить письмо?"])  # the screens see the line
    put.answer("yes")
    assert bool(await first) is True
    await settle()
    assert [q for q, _ in put.asked] == ["Удалить build? Скажи «подтверждаю».", "Отправить письмо? Скажи «подтверждаю»."]
    assert shown[-1] == ("Отправить письмо?", [])
    put.answer("no")
    answer = await second
    assert bool(answer) is False and answer.reason == REFUSED
    assert shown[-1] == (None, []) and lines == []  # answered by the user himself: nothing to tell him
    assert [(q["text"], q["how"]) for q in asks.ended] == [("Удалить build?", "yes"), ("Отправить письмо?", "no")]


async def test_while_the_user_is_away_a_question_goes_to_the_phone_and_waits_half_an_hour():
    asks, put, _, _ = line(away=True)
    put_now = []
    asks.on_put = put_now.append
    task = asyncio.ensure_future(asks.ask("Удалить? Можно?", strict=False))
    await settle()
    assert put.asked == [("Удалить? Можно?", True)]
    assert put_now[0].remote is True and put_now[0].until is not None and asks.current.view()["until"] - put_now[0].asked_at > 29 * 60
    put.answer("yes")
    assert bool(await task) is True


async def test_a_question_nobody_answered_is_not_dropped_silently():
    asks, put, lines, _ = line(away=True)
    ended = []
    asks.on_end = lambda q, how: ended.append((q.text, how))
    task = asyncio.ensure_future(asks.ask("Запушить в main? Скажи «подтверждаю»."))
    await settle()
    put.answer("timeout")
    answer = await task
    assert bool(answer) is False and answer.reason == UNANSWERED  # the assistant is told it was not answered
    assert lines == [("notice", "Не дождался ответа (30 мин), не стал делать: Запушить в main?")]
    assert ended == [("Запушить в main? Скажи «подтверждаю».", "timeout")]


async def test_a_question_taken_off_takes_the_ones_waiting_behind_it_and_the_user_is_told_of_each():
    asks, put, lines, shown = line()
    first = asyncio.ensure_future(asks.ask("Удалить build? Можно?"))
    second = asyncio.ensure_future(asks.ask("Удалить dist? Можно?"))
    await settle()
    put.answer("dropped")  # the user stopped the turn, or sent something else
    a, b = await first, await second
    assert (a.how, b.how) == ("dropped", "dropped") and a.reason == DROPPED
    assert len(put.asked) == 1  # the second was never put
    assert lines == [("notice", "Вопрос снят, не стал делать: Удалить build?"), ("notice", "Вопрос снят, не стал делать: Удалить dist?")]
    assert shown[-1] == (None, [])


async def test_a_turn_cancelled_while_its_question_waits_ends_it_as_taken_off():
    asks, put, lines, _ = line()
    task = asyncio.ensure_future(asks.ask("Удалить? Можно?"))
    await settle()
    task.cancel()
    await settle()
    assert asks.current is None and [q["how"] for q in asks.ended] == ["dropped"]
    assert lines == [("notice", "Вопрос снят, не стал делать: Удалить?")]


async def test_a_broken_put_is_a_refusal_and_the_line_goes_on():
    async def put(*args):
        raise RuntimeError("microphone died")

    asks = Asks(put)
    assert (await asks.ask("Удалить?")).how == "no"
    assert asks.current is None and asks.waiting() == []


def test_the_spoken_ending_is_not_shown_on_a_screen():
    assert bare("Удалить папку build? Скажи «подтверждаю» или «нет».") == "Удалить папку build?"
    assert bare("Открыть сессию? Можно?") == "Открыть сессию?"
    assert bare("Отправляю письмо. Скажи «подтверждаю».") == "Отправляю письмо."
