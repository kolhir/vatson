import asyncio

import numpy as np

from watson.config import Config
from watson.loop import State, VoiceLoop
from tests.fakes import WAKE, FakeBrain, FakeMic, FakePlayer, FakeSpeaker, FakeTranscriber, FakeVad, FakeWake

SAY = [("wake",), ("speech", 5), ("silence", 13)]  # wake word, a short phrase, 1.04 s of silence


def build(script, heard, answers, cfg=None, hold=False):
    events: list[tuple[str, str]] = []
    parts = dict(
        mic=FakeMic(script), wake=FakeWake(), vad=FakeVad(), stt=FakeTranscriber(heard),
        speaker=FakeSpeaker(), player=FakePlayer(hold=hold), brain=FakeBrain(answers),
    )
    loop = VoiceLoop(cfg or Config(), log=lambda kind, text: events.append((kind, text)), **parts)
    parts["brain"].confirm = loop.confirm
    return loop, parts, events


def states(events):
    return [text for kind, text in events if kind == "state"]


def idle(loop):
    return lambda: loop.state is State.IDLE


async def test_happy_path():
    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP)],
                            ["привет"], [["Привет. Чем ", "помочь?"]])
    await loop.run()
    assert p["brain"].asked == ["привет"]
    assert p["speaker"].sentences == ["Привет.", "Чем помочь?"]
    assert states(events)[:4] == ["RECORDING", "THINKING", "SPEAKING", "FOLLOW_UP"]  # the answer ends with a question
    assert p["player"].beeps[:2] == ["wake", "accepted"]


async def test_plain_answer_returns_to_idle():
    loop, p, events = build(SAY + [("wait", lambda: "Готово." in p["speaker"].sentences), ("silence", 3)],
                            ["сделай"], [["Готово."]])
    await loop.run()
    assert states(events) == ["RECORDING", "THINKING", "SPEAKING", "IDLE"]


async def test_empty_transcript_returns_idle():
    loop, p, events = build(SAY + [("silence", 3)], [""], [["не должно прозвучать"]])
    await loop.run()
    assert p["brain"].asked == []
    assert loop.state is State.IDLE
    assert p["speaker"].sentences == []


async def test_no_speech_after_wake():
    loop, p, events = build([("wake",), ("silence", 63), ("silence", 3)], ["?"], [["x"]])
    await loop.run()
    assert p["brain"].asked == [] and p["stt"].calls == 0
    assert states(events) == ["RECORDING", "IDLE"]


async def test_follow_up_after_question_takes_a_phrase_without_wake_word():
    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.FOLLOW_UP), ("speech", 5), ("silence", 13),
               ("wait", lambda: "Понял." in p["speaker"].sentences), ("silence", 3)],
        ["задеплой", "в каталог"], [["В какой проект?"], ["Понял."]])
    await loop.run()
    assert p["brain"].asked == ["задеплой", "в каталог"]
    assert loop.state is State.IDLE


async def test_follow_up_window_closes_after_eight_seconds():
    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP), ("silence", 99)],
                            ["задеплой"], [["В какой проект?"]])
    await loop.run()
    assert loop.state is State.FOLLOW_UP  # 7.92 s: still listening
    loop2, p2, _ = build(SAY + [("wait", lambda: loop2.state is State.FOLLOW_UP), ("silence", 101)],
                         ["задеплой"], [["В какой проект?"]])
    await loop2.run()
    assert loop2.state is State.IDLE
    assert p2["brain"].asked == ["задеплой"]


async def test_follow_up_always_opens_window_after_any_answer():
    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP)], ["сделай"], [["Готово."]],
                            cfg=Config(follow_up_always=True))
    await loop.run()
    assert loop.state is State.FOLLOW_UP


async def _confirm_scenario(answer_steps, heard):
    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.CONFIRMING)] + answer_steps
        + [("wait", lambda: len(p["brain"].confirm_results) == 1), ("wait", lambda: loop.state is State.IDLE)],
        ["запушь"] + heard, [[("confirm", "Собираюсь отправить коммиты. Подтверждаешь?")]])
    await loop.run()
    return loop, p, events


async def test_confirm_yes():
    loop, p, events = await _confirm_scenario([("speech", 5), ("silence", 13)], ["подтверждаю"])
    assert p["brain"].confirm_results == [True]
    assert p["speaker"].sentences == ["Собираюсь отправить коммиты.", "Подтверждаешь?", "Сделал."]
    assert "CONFIRMING" in states(events)


async def test_confirm_no():
    loop, p, _ = await _confirm_scenario([("speech", 5), ("silence", 13)], ["нет, не надо"])
    assert p["brain"].confirm_results == [False]
    assert p["speaker"].sentences[-1] == "Отменил."


async def test_confirm_timeout_is_a_refusal():
    loop, p, _ = await _confirm_scenario([("silence", 250)], [])  # 20 s of silence
    assert p["brain"].confirm_results == [False]
    assert p["stt"].calls == 1  # only the command itself was transcribed


async def test_barge_in_stops_speech_and_listens():
    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("wake",),
               ("wait", lambda: loop.state is State.RECORDING), ("silence", 63), ("silence", 3)],
        ["расскажи"], [["Первое предложение. Второе предложение. Третье предложение."]], hold=True)
    await loop.run()
    assert p["player"].stops >= 1
    assert p["brain"].interrupts == 1
    assert p["speaker"].sentences == ["Первое предложение."]  # the rest was dropped
    assert states(events)[-2:] == ["RECORDING", "IDLE"]


async def test_own_name_in_own_speech_is_not_a_barge_in():
    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("wake",), ("silence", 3),
               ("do", lambda: p["player"].stop()), ("wait", lambda: loop.state is not State.SPEAKING)],
        ["расскажи"], [["Ватсон ещё не перезапустился."]], hold=True)
    await loop.run()
    assert p["brain"].interrupts == 0
    assert any("своё имя" in text for kind, text in events if kind == "info")


async def test_stop_command_after_barge_in_does_not_reach_brain():
    for word in ("Стоп.", "Ватсон, отмена", "Уотсон, хватит"):
        loop, p, _ = build(
            SAY + [("wait", lambda: loop.state is State.SPEAKING), ("wake",), ("speech", 5), ("silence", 13),
                   ("silence", 3)],
            ["расскажи", word], [["Очень длинный рассказ."], ["не должно прозвучать"]], hold=True)
        await loop.run()
        assert p["brain"].asked == ["расскажи"]
        assert loop.state is State.IDLE


async def test_brain_error_is_spoken_and_loop_survives():
    loop, p, events = build(SAY + [("wait", lambda: "Нет связи с Claude." in p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE)]
                            + SAY + [("wait", lambda: "Работаю." in p["speaker"].sentences), ("silence", 3)],
                            ["привет", "ты тут"], [[("error", "network down")], ["Работаю."]])
    await loop.run()
    assert "error" in p["player"].beeps
    assert p["brain"].asked == ["привет", "ты тут"]


async def test_thinking_tick_while_brain_is_silent():
    release = asyncio.Event()
    loop, p, _ = build(SAY + [("silence", 113), ("do", release.set), ("wait", lambda: "Готово." in p["speaker"].sentences)],
                       ["долгая задача"], [[("hang", release), "Готово."]])
    await loop.run()
    assert p["player"].beeps.count("tick") == 2  # 9 s of thinking, a tick every 4 s


async def test_long_answer_truncated():
    long_answer = [f"Это предложение номер {i} из очень длинного ответа. " for i in range(60)]
    loop, p, _ = build(SAY + [("wait", lambda: "Остальное в терминале." in p["speaker"].sentences)],
                       ["расскажи всё"], [long_answer])
    await loop.run()
    spoken = p["speaker"].sentences
    assert spoken[-1] == "Остальное в терминале."
    assert len(" ".join(spoken[:-1])) <= 600


async def test_announce_waits_until_idle():
    def release():
        p["player"].hold = False
        p["player"].stop()

    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("do", lambda: loop.announce("Сессия каталога закончила.")),
               ("silence", 3), ("do", release),
               ("wait", lambda: "Сессия каталога закончила." in p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE)],
        ["сделай"], [["Готово."]], hold=True)
    await loop.run()
    assert p["speaker"].sentences == ["Готово.", "Сессия каталога закончила."]
    assert "notify" in p["player"].beeps


async def test_plain_yes_is_enough_for_a_lenient_confirmation_but_not_for_a_strict_one():
    for step, want in (("confirm_lenient", True), ("confirm", False)):
        loop, p, _ = build(
            SAY + [("wait", lambda: loop.state is State.CONFIRMING), ("speech", 5), ("silence", 13),
                   ("wait", lambda: len(p["brain"].confirm_results) == 1), ("wait", lambda: loop.state is State.IDLE)],
            ["останови сервер", "да"], [[(step, "Собираюсь остановить сервер. Можно?")]])
        await loop.run()
        assert p["brain"].confirm_results == [want]


def heard(events):
    return [text for kind, text in events if kind == "heard"]


async def test_words_said_in_one_breath_with_the_name_reach_the_transcriber():
    loop, p, _ = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP)], ["Ватсон, как дела?"], [["Отлично."]],
                       cfg=Config(follow_up_always=True))
    await loop.run()
    audio = p["stt"].audios[0]
    assert audio[0] == np.float32(WAKE)  # the wake window comes first: "как" spoken right after the name is in it
    assert p["brain"].asked == ["как дела?"]  # the name itself is not part of the request


async def test_the_name_alone_is_not_a_request():
    loop, p, events = build(SAY + [("wait", lambda: heard(events)), ("wait", lambda: loop.state is State.IDLE)], ["Ватсон."], [])
    await loop.run()
    assert p["brain"].asked == []


async def test_follow_up_window_that_nobody_used_is_not_logged_as_a_failure():
    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP), ("silence", 110), ("wait", lambda: loop.state is State.IDLE)],
                            ["сделай"], [["Готово?"]])
    await loop.run()
    assert heard(events) == ["сделай"]


async def test_discarded_speech_is_shown_in_the_log():
    loop, p, events = build(SAY + [("wait", lambda: heard(events)), ("wait", lambda: loop.state is State.IDLE)], [""], [])
    p["stt"].rejected = ["Well, I guess what?"]
    await loop.run()
    assert heard(events) == ["(не разобрал: «Well, I guess what?»)"]


async def test_microphone_level_of_each_phrase_is_logged():
    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.FOLLOW_UP)], ["сделай"], [["Готово?"]])
    await loop.run()
    levels = [text for kind, text in events if kind == "level"]
    assert len(levels) == 1 and levels[0].endswith("дБ") and levels[0].startswith("-")


async def test_event_is_retold_by_the_brain_when_nobody_is_talking():
    loop, p, events = build([("silence", 3), ("do", lambda: loop.event("[событие] Сессия crm закончила работу.")),
                             ("wait", lambda: p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE)],
                            [], [["Сессия CRM закончила."]])
    await loop.run()
    assert p["brain"].asked == ["[событие] Сессия crm закончила работу."]
    assert p["speaker"].sentences == ["Сессия CRM закончила."]
    assert "notify" in p["player"].beeps


async def test_event_waits_until_the_current_conversation_is_over():
    loop, p, events = build(
        [("wake",), ("do", lambda: loop.event("[событие] Готово.")), ("speech", 5), ("silence", 13),
         ("wait", lambda: len(p["brain"].asked) == 2), ("wait", lambda: loop.state is State.IDLE)],
        ["сделай"], [["Сделал."], ["Сессия закончила."]])
    await loop.run()
    assert p["brain"].asked == ["сделай", "[событие] Готово."]


async def test_event_is_said_in_one_breath_right_after_the_answer_when_the_conversation_goes_on():
    loop, p, events = build(
        [("wake",), ("do", lambda: loop.event("[событие] Сессия crm закончила работу. Её последний ответ: x.",
                                              short="Сессия «crm» закончила.")),
         ("speech", 5), ("silence", 13), ("wait", lambda: loop.state is State.FOLLOW_UP),
         ("speech", 5), ("silence", 13), ("wait", lambda: len(p["brain"].asked) == 2), ("wait", lambda: loop.state is State.IDLE)],
        ["сделай", "что там с crm"], [["Сделать ещё?"], ["Она закончила."]])
    await loop.run()
    assert p["speaker"].sentences[:2] == ["Сделать ещё?", "Кстати: Сессия «crm» закончила."]
    assert "notify" in p["player"].beeps
    assert p["brain"].asked[0] == "сделай"  # the news did not wait for a silence nor take a turn of its own
    assert p["brain"].asked[1].endswith("\n\nчто там с crm") and "Её последний ответ: x." in p["brain"].asked[1]
    assert any(kind == "event" for kind, _ in events)


async def test_event_said_mid_conversation_is_not_told_again():
    loop, p, events = build(
        [("wake",), ("do", lambda: loop.event("[событие] A.", short="Сессия a закончила.")),
         ("speech", 5), ("silence", 13), ("wait", lambda: loop.state is State.FOLLOW_UP), ("silence", 120),
         ("wait", lambda: loop.state is State.IDLE), ("silence", 20)],
        ["сделай"], [["Ещё?"]], cfg=Config(follow_up_s=1.0))
    await loop.run()
    assert p["brain"].asked == ["сделай"]
    assert p["speaker"].sentences.count("Кстати: Сессия a закончила.") == 1


async def test_while_away_news_is_not_said_at_home_mid_conversation():
    loop, p, events = build(
        [("wake",), ("do", lambda: loop.event("[событие] A.", short="Сессия a закончила.")),
         ("speech", 5), ("silence", 13), ("wait", lambda: loop.state is State.FOLLOW_UP)],
        ["сделай"], [["Ещё?"]])
    loop.user_away = lambda: True
    await loop.run()
    assert "Кстати: Сессия a закончила." not in p["speaker"].sentences


async def test_news_not_told_yet_can_be_handed_to_the_next_run():
    loop, p, events = build([], [], [])
    loop.event("[событие] A.", short="Сессия a закончила.")
    assert loop.unsaid() == [["[событие] A.", "Сессия a закончила."]]


async def test_event_that_went_stale_while_waiting_is_not_retold():
    stale = {"[событие] Старое."}
    loop, p, events = build(
        [("wake",), ("do", lambda: loop.event("[событие] Старое.", lambda text: text not in stale)),
         ("do", lambda: loop.event("[событие] Свежее.", lambda text: text not in stale)), ("speech", 5), ("silence", 13),
         ("wait", lambda: len(p["brain"].asked) == 2), ("wait", lambda: loop.state is State.IDLE)],
        ["сделай"], [["Сделал."], ["Свежее."]])
    await loop.run()
    assert p["brain"].asked == ["сделай", "[событие] Свежее."]
    assert any("устарело" in text for kind, text in events if kind == "info")


async def test_only_the_configured_beeps_are_played():
    release = asyncio.Event()
    loop, p, _ = build(SAY + [("silence", 113), ("do", release.set), ("wait", lambda: "Готово." in p["speaker"].sentences)],
                       ["долгая задача"], [[("hang", release), "Готово."]], cfg=Config(beeps=["notify", "error"]))
    await loop.run()
    assert p["player"].beeps == []


async def test_while_it_speaks_the_name_is_listened_for_on_the_uncancelled_microphone():
    # The echo canceller mutes the user together with the assistant's own voice; the raw microphone does not.
    from tests.fakes import frame

    class TwoMics(FakeMic):
        barge_frame = None

        async def frames(self):
            async for f in super().frames():
                self.barge_frame = frame(WAKE) if loop.state is State.SPEAKING else f
                yield f

    loop, p, events = build(SAY + [("wait", lambda: loop.state is State.RECORDING), ("silence", 63), ("silence", 3)],
                            ["расскажи"], [["Первое предложение. Второе предложение."]], hold=True)
    loop._mic = p["mic"] = TwoMics(p["mic"].script)
    await loop.run()
    assert p["brain"].interrupts == 1
    assert states(events)[-2:] == ["RECORDING", "IDLE"]


# ---- the screen: typed requests, buttons ------------------------------------------------------


async def test_a_typed_request_is_a_turn_without_the_microphone():
    loop, p, events = build([("do", lambda: loop.submit("что с сессиями")),
                             ("wait", lambda: "Всё тихо." in p["speaker"].sentences)], [], [["Всё тихо."]])
    await loop.run()
    assert p["brain"].asked == ["что с сессиями"]
    assert ("heard", "что с сессиями") in events
    assert p["stt"].calls == 0


async def test_a_typed_request_waits_until_the_current_answer_is_over():
    release = asyncio.Event()
    loop, p, _ = build(SAY + [("wait", lambda: loop.state is State.THINKING), ("do", lambda: loop.submit("второе")),
                              ("silence", 5), ("do", release.set), ("wait", lambda: len(p["brain"].asked) == 2),
                              ("wait", lambda: "Два." in p["speaker"].sentences)],
                       ["первое"], [[("hang", release), "Раз."], ["Два."]])
    await loop.run()
    assert p["brain"].asked == ["первое", "второе"]
    assert p["brain"].interrupts == 0


async def test_the_confirm_button_answers_a_strict_question():
    loop, p, _ = build(SAY + [("wait", lambda: loop.state is State.CONFIRMING), ("do", lambda: loop.answer(True)),
                              ("wait", lambda: len(p["brain"].confirm_results) == 1)],
                       ["запушь"], [[("confirm", "Отправка на сервер. Скажи «подтверждаю».")]])
    await loop.run()
    assert p["brain"].confirm_results == [True]


async def test_the_no_button_refuses():
    loop, p, _ = build(SAY + [("wait", lambda: loop.state is State.CONFIRMING), ("do", lambda: loop.answer(False)),
                              ("wait", lambda: len(p["brain"].confirm_results) == 1)],
                       ["запушь"], [[("confirm", "Отправка на сервер. Скажи «подтверждаю».")]])
    await loop.run()
    assert p["brain"].confirm_results == [False]


async def test_a_button_pressed_when_nothing_is_asked_does_nothing():
    loop, p, _ = build([("silence", 2)], [], [])
    assert loop.answer(True) is False


async def test_the_stop_button_silences_it_and_does_not_start_listening():
    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("do", lambda: asyncio.ensure_future(loop.stop())),
               ("wait", lambda: loop.state is State.IDLE), ("silence", 3)],
        ["расскажи"], [["Первое предложение. Второе предложение. Третье предложение."]], hold=True)
    await loop.run()
    assert p["player"].stops >= 1 and p["brain"].interrupts == 1
    assert p["speaker"].sentences == ["Первое предложение."]
    assert "RECORDING" not in states(events)[2:]


ANSWER = [("speech", 5), ("silence", 13)]


async def _asked_back(heard, rounds, told="Удаляю временный файл с лентой."):
    steps = []
    for i in range(rounds):
        steps += [("wait", lambda i=i: loop.state is State.CONFIRMING and p["stt"].calls == i + 1)] + ANSWER
    loop, p, events = build(
        SAY + steps + [("wait", lambda: len(p["brain"].confirm_results) == 1), ("wait", lambda: loop.state is State.IDLE)],
        ["почисти"] + heard, [[("confirm_explained", "Удаление файлов. Скажи «подтверждаю».", told)]])
    await loop.run()
    return loop, p, events


async def test_a_question_back_is_answered_and_the_confirmation_is_asked_again():
    loop, p, _ = await _asked_back(["что ты удаляешь?", "подтверждаю"], rounds=2)
    assert p["brain"].explained == ["что ты удаляешь?"]
    assert p["brain"].confirm_results == [True]
    said = p["speaker"].sentences
    assert said.index("Удаляю временный файл с лентой.") > said.index("Удаление файлов.")
    assert said.count("Скажи «подтверждаю».") + said.count("Скажи «подтверждаю» или «нет».") == 2


async def test_a_refusal_is_final_and_needs_no_explanation():
    loop, p, _ = await _asked_back(["нет, а что ты удаляешь?"], rounds=1)
    assert p["brain"].explained == [] and p["brain"].confirm_results == [False]


async def test_after_two_explanations_an_unclear_answer_is_a_refusal():
    loop, p, _ = await _asked_back(["что?", "а зачем?", "ну не знаю даже"], rounds=3)
    assert p["brain"].explained == ["что?", "а зачем?"] and p["brain"].confirm_results == [False]


async def test_when_the_explanation_fails_the_question_is_simply_repeated():
    loop, p, _ = await _asked_back(["что ты удаляешь?", "подтверждаю"], rounds=2, told="")
    assert p["brain"].confirm_results == [True]
    assert p["speaker"].sentences.count("Удаление файлов.") == 2


# ---- a request from the phone: the answer goes there, the house stays quiet -----------------------------

class Away:
    def __init__(self, voice=True):
        self.voice, self.played = voice, 0

    def play(self, pcm, sample_rate):
        self.played += 1


async def test_a_request_from_the_phone_is_answered_on_the_phone_and_not_at_home():
    away = Away()
    loop, p, events = build([("do", lambda: loop.submit("что с сессиями", away)),
                             ("wait", lambda: away.played == 2), ("silence", 3)],
                            [], [["Одна ждёт. ", "Открыть её?"]])
    await loop.run()
    assert p["brain"].asked == ["что с сессиями"] and p["speaker"].sentences == ["Одна ждёт.", "Открыть её?"]
    assert p["player"].played == 0 and p["player"].beeps == []
    assert states(events)[-1] == "IDLE" and "FOLLOW_UP" not in states(events)  # nobody is at home to answer aloud
    assert [text for kind, text in events if kind == "said"] == ["Одна ждёт.", "Открыть её?"]


async def test_a_phone_that_wants_no_voice_gets_the_answer_as_text_only():
    away = Away(voice=False)
    loop, p, events = build([("do", lambda: loop.submit("привет", away)),
                             ("wait", lambda: ("said", "На связи.") in events), ("silence", 3)], [], [["На связи."]])
    await loop.run()
    assert p["speaker"].sentences == [] and away.played == 0 and p["player"].played == 0
    assert loop.state is State.IDLE


async def test_a_question_asked_to_the_phone_waits_for_its_button_and_does_not_listen_to_the_house():
    away = Away()
    loop, p, events = build([("do", lambda: loop.submit("запушь", away)),
                             ("wait", lambda: loop.state is State.CONFIRMING),
                             ("speech", 5), ("silence", 20),  # somebody talks at home: not an answer
                             ("do", lambda: loop.answer(True)),
                             ("wait", lambda: ("said", "Сделал.") in events), ("silence", 3)],
                            ["подтверждаю"], [[("confirm", "Отправка на сервер. Скажи «подтверждаю».")]])
    await loop.run()
    assert p["brain"].confirm_results == [True] and p["stt"].calls == 0
    assert loop.state is State.IDLE and p["player"].played == 0


async def test_after_the_phone_the_house_is_answered_at_home_again():
    away = Away()
    loop, p, events = build([("do", lambda: loop.submit("раз", away)), ("wait", lambda: away.played == 1), ("silence", 3),
                             *SAY, ("wait", lambda: "Дома." in p["speaker"].sentences), ("silence", 3)],
                            ["два"], [["С телефона."], ["Дома."]])
    await loop.run()
    assert away.played == 1 and p["player"].played == 1


async def test_a_request_from_the_phone_does_not_wait_for_a_turn_going_on_at_home():
    """The TV said something like the name and a turn is running at home: the phone's request takes over."""
    away, hang = Away(), asyncio.Event()
    loop, p, events = build([*SAY, ("wait", lambda: loop.state is State.THINKING),
                             ("do", lambda: loop.submit("ты тут?", away)),
                             ("wait", lambda: away.played == 1), ("silence", 3)],
                            ["продолжение следует"], [[("hang", hang)], ["Тут."]])
    await loop.run()
    assert p["brain"].asked == ["продолжение следует", "ты тут?"] and p["brain"].interrupts >= 1
    assert p["speaker"].sentences == ["Тут."] and p["player"].played == 0


async def test_a_name_heard_at_home_does_not_cut_a_turn_asked_from_the_phone():
    away, hang = Away(), asyncio.Event()
    loop, p, events = build([("do", lambda: loop.submit("долгое дело", away)),
                             ("wait", lambda: loop.state is State.THINKING),
                             ("wake",), ("silence", 5),  # the TV says the name
                             ("do", hang.set), ("wait", lambda: away.played == 1), ("silence", 3)],
                            [], [[("hang", hang), "Готово."]])
    await loop.run()
    assert p["brain"].interrupts == 0 and "RECORDING" not in states(events)
    assert away.played == 1


async def test_a_question_asked_outside_a_turn_leaves_the_loop_idle_after_the_answer():
    """10.12 15:58: the session, on its own, asked to confirm a tool; after "подтверждаю" the loop stayed THINKING
    with no turn to end it, so nothing it later had to say was ever said."""
    asked = []

    async def on_its_own():
        asked.append(await loop.confirm("Инструмент SubagentHandback. Можно?", strict=False))
        loop.announce("Помощник закончил.")

    loop, p, events = build(
        [("silence", 2), ("do", lambda: asked.append(asyncio.ensure_future(on_its_own()))),
         ("wait", lambda: loop.state is State.CONFIRMING), ("speech", 5), ("silence", 13),
         ("wait", lambda: "Помощник закончил." in p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE)],
        ["да"], [])
    await loop.run()
    assert asked[1:] == [True]
async def test_an_answer_said_again_sounds_at_home_and_is_not_written_into_the_conversation_a_second_time():
    loop, p, events = build([("do", lambda: loop.repeat("Готово. Что дальше?")),
                             ("wait", lambda: p["player"].played == 2), ("wait", lambda: loop.state is State.IDLE), ("silence", 3)],
                            [], [], cfg=Config(follow_up_always=True))
    await loop.run()
    assert p["speaker"].sentences == ["Готово.", "Что дальше?"] and p["player"].played == 2
    assert [kind for kind, _ in events if kind != "state"] == []  # neither said nor heard: it is there already
    assert states(events) == ["SPEAKING", "IDLE"]  # a question said again is not asked again: no window for a reply
    assert p["player"].beeps == [] and p["brain"].asked == []


async def test_an_answer_is_said_again_only_when_the_turn_that_is_going_on_is_over():
    def release():
        p["player"].hold = False
        p["player"].stop()

    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("do", lambda: loop.repeat("Каталог собран.")),
               ("do", lambda: loop.repeat("Каталог собран.")),  # pressed twice: said once
               ("silence", 3), ("do", lambda: sentences.extend(p["speaker"].sentences)), ("do", release),
               ("wait", lambda: "Каталог собран." in p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE), ("silence", 3)],
        ["сделай"], [["Готово."]], hold=True)
    sentences: list[str] = []
    await loop.run()
    assert sentences == ["Готово."] and loop.idle is True
    assert p["speaker"].sentences == ["Готово.", "Каталог собран."]
    assert [text for kind, text in events if kind == "said"] == ["Готово."]


async def test_the_name_cuts_short_what_is_being_said_again_like_any_other_speech():
    loop, p, events = build([("do", lambda: loop.repeat("Первое. Второе.")), ("wait", lambda: p["player"].played == 1),
                             ("wake",), ("silence", 63), ("silence", 3)], [], [], hold=True)
    await loop.run()
    assert p["speaker"].sentences == ["Первое."] and p["player"].stops == 1
    assert states(events) == ["SPEAKING", "RECORDING", "IDLE"]


async def test_the_stop_button_cuts_short_what_is_being_said_again():
    async def stop():
        await loop.stop()

    loop, p, events = build([("do", lambda: loop.repeat("Первое. Второе.")), ("wait", lambda: p["player"].played == 1),
                             ("do", lambda: asyncio.ensure_future(stop())), ("wait", lambda: loop.state is State.IDLE), ("silence", 5)], [], [], hold=True)
    await loop.run()
    assert p["speaker"].sentences == ["Первое."] and states(events) == ["SPEAKING", "IDLE"]


async def test_an_answer_longer_than_one_turn_may_say_is_said_again_whole():
    loop, p, events = build([("do", lambda: loop.repeat("Первое предложение. Второе предложение.")),
                             ("wait", lambda: p["player"].played == 2), ("silence", 3)], [], [], cfg=Config(max_spoken_chars=20))
    await loop.run()
    assert p["speaker"].sentences == ["Первое предложение.", "Второе предложение."]


def tracked(loop):
    seen: list = []
    loop.on_reading = seen.append
    return seen


async def test_a_tile_is_read_aloud_at_home_and_not_written_into_the_conversation():
    loop, p, events = build([("do", lambda: loop.read_aloud("sales", "Продали триста. Рост десять процентов.")),
                             ("wait", lambda: p["player"].played == 2), ("wait", lambda: loop.state is State.IDLE), ("silence", 3)], [], [])
    seen = tracked(loop)
    await loop.run()
    assert p["speaker"].sentences == ["Продали триста.", "Рост десять процентов."]
    assert [kind for kind, _ in events if kind != "state"] == [] and p["brain"].asked == []
    assert seen == [{"id": "sales", "now": False}, {"id": "sales", "now": True}, None] and loop.reading is None


async def test_a_tile_waits_until_the_assistant_has_finished_speaking_and_does_not_cut_him_short():
    def release():
        p["player"].hold = False
        p["player"].stop()

    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("do", lambda: loop.read_aloud("sales", "Плитка.")),
               ("do", lambda: loop.read_aloud("sales", "Плитка.")),  # pressed twice before its turn: read once
               ("silence", 3), ("do", lambda: before.append((list(p["speaker"].sentences), loop.reading))), ("do", release),
               ("wait", lambda: "Плитка." in p["speaker"].sentences), ("wait", lambda: loop.state is State.IDLE), ("silence", 3)],
        ["сделай"], [["Готово."]], hold=True)
    before: list = []
    await loop.run()
    assert before == [(["Готово."], {"id": "sales", "now": False})]
    assert p["speaker"].sentences == ["Готово.", "Плитка."] and p["player"].stops == 1  # the release, not a cut
    assert [text for kind, text in events if kind == "said"] == ["Готово."]


async def test_a_second_press_stops_the_tile_being_read():
    async def quiet():
        stopped.append(await loop.quiet("sales"))

    loop, p, events = build([("do", lambda: loop.read_aloud("sales", "Первое. Второе.")), ("wait", lambda: p["player"].played == 1),
                             ("do", lambda: asyncio.ensure_future(quiet())), ("wait", lambda: loop.state is State.IDLE), ("silence", 5)], [], [], hold=True)
    stopped: list = []
    seen = tracked(loop)
    await loop.run()
    assert stopped == [True] and p["speaker"].sentences == ["Первое."]
    assert seen[-1] is None and loop.reading is None and loop.reads("sales") is False


async def test_a_second_press_while_the_tile_waits_takes_it_out_of_the_queue_and_leaves_the_answer_alone():
    async def quiet():
        stopped.append(await loop.quiet("sales"))

    def release():
        p["player"].hold = False
        p["player"].stop()

    loop, p, events = build(
        SAY + [("wait", lambda: loop.state is State.SPEAKING), ("do", lambda: loop.read_aloud("sales", "Плитка.")),
               ("do", lambda: asyncio.ensure_future(quiet())), ("silence", 2), ("do", release), ("wait", lambda: loop.state is State.IDLE), ("silence", 5)],
        ["сделай"], [["Готово."]], hold=True)
    stopped: list = []
    await loop.run()
    assert stopped == [True] and p["speaker"].sentences == ["Готово."] and loop.reading is None
    assert p["brain"].interrupts == 0


# ---- questions while the user is away (watson.asks puts them through VoiceLoop.ask) ------------------------------

async def test_a_question_put_to_the_phone_is_not_said_at_home_and_only_its_button_answers():
    got = []

    async def ask():
        got.append(await loop.ask("Удалить build? Скажи «подтверждаю».", True, None, True, 1800))

    loop, p, events = build([("silence", 2), ("do", lambda: got.append(asyncio.ensure_future(ask()))),
                             ("wait", lambda: loop.state is State.CONFIRMING),
                             ("speech", 5), ("silence", 20),  # talk at home: not an answer
                             ("do", lambda: loop.answer(True)), ("wait", lambda: len(got) == 2), ("wait", lambda: loop.state is State.IDLE)],
                            ["подтверждаю"], [])
    await loop.run()
    assert got[1] == "yes"
    assert p["speaker"].sentences == [] and p["player"].played == 0 and p["stt"].calls == 0
    assert ("said", "Удалить build? Скажи «подтверждаю».") in events  # in the conversation, so on the phone too


async def test_a_question_put_to_the_phone_that_nobody_answers_ends_as_unanswered():
    got = []

    async def ask():
        got.append(await loop.ask("Удалить build? Скажи «подтверждаю».", True, None, True, 0.0))

    loop, p, events = build([("silence", 2), ("do", lambda: got.append(asyncio.ensure_future(ask()))),
                             ("wait", lambda: len(got) == 2), ("wait", lambda: loop.state is State.IDLE)], [], [])
    await loop.run()
    assert got[1] == "timeout" and ("heard", "(подтверждение) нет ответа") in events


async def test_silence_at_home_is_an_answer_that_did_not_come_and_a_no_is_a_no():
    for heard, steps, want in (([], [("silence", 250)], "timeout"), (["нет"], [("speech", 5), ("silence", 13)], "no")):
        got = []

        async def ask():
            got.append(await loop.ask("Удалить build? Скажи «подтверждаю».", True))

        loop, p, events = build([("silence", 2), ("do", lambda: got.append(asyncio.ensure_future(ask()))),
                                 ("wait", lambda: loop.state is State.CONFIRMING), *steps,
                                 ("wait", lambda: len(got) == 2), ("wait", lambda: loop.state is State.IDLE)], heard, [])
        await loop.run()
        assert got[1] == want


async def test_a_request_typed_while_a_question_waits_takes_the_question_off_instead_of_waiting_behind_it():
    got = []

    async def ask():
        got.append(await loop.ask("Удалить build? Скажи «подтверждаю».", True, None, True, 1800))

    loop, p, events = build([("silence", 2), ("do", lambda: got.append(asyncio.ensure_future(ask()))),
                             ("wait", lambda: loop.state is State.CONFIRMING),
                             ("do", lambda: loop.submit("а что с почтой")),
                             ("wait", lambda: len(got) == 2), ("wait", lambda: p["brain"].asked == ["а что с почтой"]),
                             ("wait", lambda: loop.state is State.IDLE)], [], [["Пусто."]])
    await loop.run()
    assert got[1] == "dropped" and ("heard", "(подтверждение) вопрос снят") in events


async def test_what_happened_while_the_user_is_away_is_told_into_the_conversation_and_not_aloud_at_home():
    loop, p, events = build([("do", lambda: setattr(loop, "user_away", lambda: True)),
                             ("do", lambda: loop.event("[событие] Сессия lab закончила работу.")),
                             ("wait", lambda: ("said", "Сессия lab закончила.") in events), ("wait", lambda: loop.state is State.IDLE)],
                            [], [["Сессия lab закончила."]])
    await loop.run()
    assert p["brain"].asked == ["[событие] Сессия lab закончила работу."]
    assert p["speaker"].sentences == [] and p["player"].played == 0 and p["player"].beeps == []
