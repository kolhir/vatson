"""One answer per question: whatever else is in the session's stream must not be taken for the next answer."""
import asyncio

import pytest
from claude_agent_sdk import ResultMessage, StreamEvent, UserMessage

from watson.brain import Brain, BrainError


def text(words: str) -> StreamEvent:
    return StreamEvent(uuid="u", session_id="s", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": words}})


def result(error: str = "") -> ResultMessage:
    return ResultMessage(subtype="error" if error else "success", duration_ms=1, duration_api_ms=1, is_error=bool(error),
                         num_turns=1, session_id="s", result=error or None)


class FakeClient:
    """Like the real session: one stream for every turn, and each question echoed with the uuid it came with
    (replay-user-messages)."""

    def __init__(self) -> None:
        self.stream: asyncio.Queue = asyncio.Queue()
        self.asked: list[str] = []
        self.replies: dict[str, list] = {}

    async def query(self, messages) -> None:
        async for sent in messages:
            words = sent["message"]["content"]
            self.asked.append(words)
            self.stream.put_nowait(UserMessage(content=words, uuid=sent["uuid"]))
            for message in self.replies.get(words, []):
                self.stream.put_nowait(message)

    async def receive_messages(self):
        while True:
            yield await self.stream.get()

    async def interrupt(self) -> None:
        self.stream.put_nowait(result("[ede_diagnostic] interrupted"))  # the cut turn still ends with a result


def brain_with(client: FakeClient) -> Brain:
    async def confirm(spoken: str, strict: bool) -> bool:
        return True

    brain = Brain(cwd="/tmp", confirm=confirm, on_tool=lambda name, given: None)
    brain._client = client
    return brain


async def heard(brain: Brain, words: str) -> str:
    return "".join([piece async for piece in brain.ask(words)])


async def test_after_a_turn_is_cut_short_the_next_question_gets_its_own_answer():
    client = FakeClient()
    client.replies = {"первый": [text("начал отвечать")], "второй": [text("ответ на второй"), result()],
                      "третий": [text("ответ на третий"), result()]}
    brain = brain_with(client)
    first = brain.ask("первый")
    assert await anext(first) == "начал отвечать"
    await brain.interrupt()  # the user spoke over it
    await first.aclose()
    assert await heard(brain, "второй") == "ответ на второй"  # neither "no connection" nor the first one's leftovers
    assert await heard(brain, "третий") == "ответ на третий"


async def test_a_turn_the_session_ran_on_its_own_is_not_taken_for_the_answer():
    """A background task finished: the CLI answered it by itself, with nobody reading, and a denied tool
    ended that turn in an error. The next question must hear its own answer, not that."""
    client = FakeClient()
    client.replies = {"вопрос": [text("свой ответ"), result()]}
    client.stream.put_nowait(text("Помощник закончил работу"))
    client.stream.put_nowait(result("[ede_diagnostic] result_type=user stop_reason=tool_use"))
    brain = brain_with(client)
    assert await heard(brain, "вопрос") == "свой ответ"


async def test_an_error_of_the_turn_itself_is_still_told():
    client = FakeClient()
    client.replies = {"вопрос": [result("лимит исчерпан")], "ещё": [text("ок"), result()]}
    brain = brain_with(client)
    with pytest.raises(BrainError, match="лимит"):
        await heard(brain, "вопрос")
    assert await heard(brain, "ещё") == "ок"


def status(state: str | None):
    from claude_agent_sdk import SystemMessage
    return SystemMessage(subtype="status", data={"status": state})


def boundary(pre: int):
    from claude_agent_sdk import SystemMessage
    return SystemMessage(subtype="compact_boundary", data={"compact_metadata": {"trigger": "auto", "pre_tokens": pre}})


def started(context: int) -> StreamEvent:
    return StreamEvent(uuid="u", session_id="s", event={"type": "message_start", "message": {"usage": {
        "input_tokens": 10, "cache_read_input_tokens": context - 10, "cache_creation_input_tokens": 0}}})


async def test_the_context_size_and_a_compaction_in_a_pause_are_told():
    told = []
    client = FakeClient()
    brain = brain_with(client)
    brain._on_memory = told.append
    client.stream.put_nowait(status("compacting"))  # the CLI compacted while nobody was asking
    client.stream.put_nowait(boundary(230_000))
    client.stream.put_nowait(status(None))
    client.replies = {"вопрос": [started(25_000), text("ответ"), result()]}
    assert await heard(brain, "вопрос") == "ответ"  # a compaction already over is not announced
    assert {"tokens": None, "compacting": False, "compacted": 230_000} in told
    assert told[-1] == {"tokens": 25_000, "compacting": False, "compacted": None}
    assert brain.tokens == 25_000


async def test_a_question_that_waits_for_a_compaction_says_so_and_then_answers(monkeypatch):
    import watson.brain as brain_module
    monkeypatch.setattr(brain_module, "_COMPACTING_SAY_AFTER_S", 0.05)
    client = FakeClient()
    brain = brain_with(client)
    client.stream.put_nowait(status("compacting"))
    client.replies = {"вопрос": [text("ответ"), result()]}
    echo = client.query
    held = []

    async def busy(messages):  # the CLI is compacting: the question waits in its queue, no echo yet
        held.extend([sent async for sent in messages])
    client.query = busy
    task = asyncio.ensure_future(heard(brain, "вопрос"))
    await asyncio.sleep(0.2)
    client.stream.put_nowait(boundary(230_000))

    async def queued():
        for sent in held:
            yield sent
    await echo(queued())  # compacted: now the question is taken
    assert await task == "Секунду, разбираю память.\nответ"


async def test_the_session_gets_the_compaction_thresholds():
    brain = Brain(cwd="/tmp", confirm=None, on_tool=None, compact_window=300_000, idle_compact_tokens=120_000)
    assert brain._compaction_env() == {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "300000",
                                       "CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS": "120000"}
    assert Brain(cwd="/tmp", confirm=None, on_tool=None)._compaction_env() == {}


async def test_with_no_turn_running_an_interrupt_is_not_sent():
    """The CLI's interrupt also kills the session's background agents: a stop while the answer is only spoken
    must leave them alone."""
    client = FakeClient()
    sent = []
    plain = client.interrupt

    async def interrupt() -> None:
        sent.append(1)
        await plain()

    client.interrupt = interrupt
    client.replies = {"вопрос": [text("ответ"), result()]}
    brain = brain_with(client)
    assert await heard(brain, "вопрос") == "ответ"
    await brain.interrupt()
    assert sent == []


async def test_a_running_turn_is_interrupted():
    client = FakeClient()
    sent = []
    plain = client.interrupt

    async def interrupt() -> None:
        sent.append(1)
        await plain()

    client.interrupt = interrupt
    client.replies = {"долгий": [text("начал")]}
    brain = brain_with(client)
    answer = brain.ask("долгий")
    assert await anext(answer) == "начал"
    await brain.interrupt()
    assert sent == [1]
    await answer.aclose()


# ---- between turns: nobody asks, yet the session goes on (a background agent finished) ------------------------

class BufferedSession(FakeClient):
    """Like the SDK's reader: the CLI's output is taken in order, messages wait in a buffer of 100 and the reader
    stops while it is full, so a hook request behind them is not even seen until somebody reads the messages."""

    def __init__(self) -> None:
        super().__init__()
        self.stream = asyncio.Queue(maxsize=100)

    async def cli(self, output: list, hook) -> list[asyncio.Future]:
        answers = []
        for item in output:
            if isinstance(item, tuple):  # ("hook", hook_input): the SDK answers it in a task of its own
                answers.append(asyncio.ensure_future(hook(item[1], f"toolu_{len(answers)}", None)))
            else:
                await self.stream.put(item)
        return answers


async def told_by(brain: Brain) -> list[str]:
    told: list[str] = []
    brain._on_unasked = told.append
    return told


async def until(condition, seconds: float = 2.0) -> None:
    async def poll():
        while not condition():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), seconds)


async def test_a_turn_the_session_runs_on_its_own_does_not_stall_tool_permissions():
    """10.12 15:58: a background agent handed its work back, the session answered it on its own with nobody
    reading, the SDK's buffer filled up, and the next PreToolUse hook (mcp__screen__show) was never seen:
    "PreToolUse hook did not respond before its timeout" after 180 s, for the session and for its agents."""
    session = BufferedSession()
    brain = brain_with(session)
    brain.listen()
    output = [text("слово ") for _ in range(150)] + [("hook", {"tool_name": "mcp__screen__show",
                                                               "tool_input": {"title": "Итог"}})]
    hooks = await asyncio.wait_for(session.cli(output, brain._pre_tool_hook), 2)
    answer = await asyncio.wait_for(hooks[0], 2)
    assert answer["hookSpecificOutput"]["permissionDecision"] == "allow"


async def test_the_answer_of_a_turn_the_session_ran_on_its_own_is_told():
    client = FakeClient()
    brain = brain_with(client)
    told = await told_by(brain)
    brain.listen()
    for message in (text("Помощник "), text("закончил."), result()):
        client.stream.put_nowait(message)
    await until(lambda: told)
    assert told == ["Помощник закончил."]


async def test_a_turn_on_its_own_that_ended_in_an_error_is_not_told():
    client = FakeClient()
    brain = brain_with(client)
    told = await told_by(brain)
    brain.listen()
    for message in (text("Пытаюсь"), result("[ede_diagnostic] result_type=user stop_reason=tool_use"),
                    text("Готово."), result()):
        client.stream.put_nowait(message)
    await until(lambda: told)
    assert told == ["Готово."]


async def test_the_rest_of_a_turn_cut_short_is_not_told_later():
    client = FakeClient()
    client.replies = {"первый": [text("начал отвечать")], "второй": [text("ответ на второй"), result()]}
    brain = brain_with(client)
    told = await told_by(brain)

    async def interrupt() -> None:  # the CLI ends the cut turn later, after its question is no longer read
        pass
    client.interrupt = interrupt
    first = brain.ask("первый")
    assert await anext(first) == "начал отвечать"
    await brain.interrupt()  # the user spoke over it
    await first.aclose()
    client.stream.put_nowait(text("и дальше по тексту"))
    client.stream.put_nowait(result())  # the end of the cut turn
    client.stream.put_nowait(text("Агент закончил."))
    client.stream.put_nowait(result())
    await until(lambda: told)
    assert told == ["Агент закончил."]
    assert await heard(brain, "второй") == "ответ на второй"
