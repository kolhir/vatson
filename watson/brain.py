"""The brain: one long-lived Claude Code session driven through the Claude Agent SDK.

Every tool call the session wants to make goes through `policy.classify`. Risky ones are spoken to the
user and run only after a spoken "подтверждаю"; nobody is at the keyboard to click a permission prompt.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from watson.policy import Verdict, classify

ConfirmFn = Callable[..., Awaitable[bool]]  # (spoken question, strict[, explain]) -> allowed
ToolFn = Callable[[str, dict], None]

_VOICE_PROMPT = Path(__file__).with_name("voice_prompt.md")
# Must outlast the question's whole stay in the line of questions: put to the phone it waits half an hour, and
# others may stand before it. The line ends every question itself; this is only a backstop.
_HOOK_TIMEOUT_S = 6 * 3600.0
_COMPACTING_SAID = "Секунду, разбираю память.\n"  # said when a question waits for the session to compact itself
_COMPACTING_SAY_AFTER_S = 1.5  # a compaction already over shows up as start+end in a burst: only a real wait is told
MemoryFn = Callable[[dict], None]  # {"tokens": context size | None, "compacting": bool, "compacted": tokens before | None}
_ENDED = object()  # put in the inbox when the session's stream is over
_DENY_REASON = "Пользователь не подтвердил это действие голосом. Не повторяй попытку, скажи, что отменил."


_EXPLAIN = """Голосовой ассистент собирается выполнить действие и спросил у пользователя подтверждение. \
Пользователь вместо ответа сказал: «{question}»

Почему понадобилось подтверждение: {reason}
Инструмент: {tool}
Параметры: {given}

Ответь пользователю одной-двумя короткими фразами по-русски, их произнесёт синтезатор речи. Скажи конкретно, \
что будет сделано и с чем: какие файлы, куда уйдёт, что изменится, и если это безобидно (временный файл, \
который ассистент сам создал) — так и скажи. Без кода, путей, markdown и английских команд: файлы и папки \
называй словами. Не проси подтверждения и не задавай вопросов: это добавят за тебя."""


async def quick_answer(prompt: str, model: str = "haiku") -> str:
    """One short answer from a fast model in a fresh session with no tools: the main session is busy waiting."""
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query

    options = ClaudeAgentOptions(model=model, tools=[], setting_sources=[],
                                 system_prompt="Ты отвечаешь коротко и по делу, по-русски.")
    text = ""
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, AssistantMessage):
            text += "".join(block.text for block in message.content if isinstance(block, TextBlock))
    return text.strip()


def voice_prompt(name: str) -> str:
    return _VOICE_PROMPT.read_text("utf-8").replace("{name}", name.capitalize())


class BrainError(Exception):
    """Claude is unreachable or the session failed: network, auth, SDK crash."""


class Brain:
    def __init__(
        self,
        cwd: str,
        confirm: ConfirmFn,
        on_tool: ToolFn,
        model: str | None = None,
        effort: str | None = None,
        name: str = "ватсон",
        on_ask: Callable[[str, dict, str], None] | None = None,
        mcp_servers: dict[str, Any] | None = None,
        explainer: Callable[[str], Awaitable[str]] | None = None,
        resume: str | None = None,
        compact_window: int = 0,
        idle_compact_tokens: int = 0,
        on_memory: MemoryFn | None = None,
        on_unasked: Callable[[str], None] | None = None,
    ) -> None:
        self._cwd = cwd
        self._confirm = confirm
        self._on_tool = on_tool
        self._model = model
        self._effort = effort
        self._name = name
        self._mcp_servers = mcp_servers or {}
        self._explainer = explainer  # (prompt) -> a short spoken answer, from a quick model outside this session
        self._on_ask = on_ask  # (tool, input, reason): told every time a confirmation is about to be asked
        self._client: Any = None
        self._resume = resume  # the conversation to go on with (after the assistant restarted itself)
        self.session_id: str | None = resume  # the conversation as the last answer named it
        self._compact_window = compact_window  # the context is compacted before it grows past this (0: the CLI's own)
        self._idle_compact_tokens = idle_compact_tokens  # compacted while idle from this size up (0: the CLI's own)
        self._on_memory = on_memory
        self.tokens: int | None = None  # the size of the context as the last request to the model had it
        self.compacting = False
        self._busy = False  # a question is sent and its answer has not ended yet
        self._decided: dict[str, bool] = {}  # tool_use_id -> verdict, so hook + callback ask once
        self._why: dict[str | None, str] = {}  # tool_use_id -> why it was refused, as the session is told
        # The session's stream is read all the time, not only while a question waits for its answer: the SDK keeps
        # 100 unread messages at most and then stops reading the CLI altogether, hook requests included, so a turn
        # the CLI runs on its own (a background agent finished) would leave every tool call hanging until the hook's
        # timeout. What comes during a question goes to the inbox; what comes between questions is a turn the
        # session took on its own, and its answer is handed to on_unasked.
        self._pump: asyncio.Task | None = None
        self._inbox: asyncio.Queue = asyncio.Queue()
        self._on_unasked = on_unasked
        self._unasked: list[str] = []  # the text so far of a turn the session runs on its own
        self._cut = False  # a running turn was interrupted: its end, whenever it comes, is not said

    async def permission_handler(self, tool_name: str, tool_input: dict, tool_use_id: str | None = None) -> bool:
        if tool_use_id is not None and tool_use_id in self._decided:
            return self._decided[tool_use_id]
        decision = classify(tool_name, tool_input)
        allowed = True
        if decision.verdict is Verdict.CONFIRM:
            if self._on_ask is not None:
                self._on_ask(tool_name, tool_input, decision.reason)
            try:
                if self._explainer is None:
                    got = await self._confirm(decision.spoken, decision.strict)
                else:
                    async def explain(question: str) -> str:
                        return await self._explainer(_EXPLAIN.format(
                            question=question, reason=decision.reason, tool=tool_name,
                            given=json.dumps(tool_input, ensure_ascii=False, default=str)[:4000]))

                    got = await self._confirm(decision.spoken, decision.strict, explain)
                allowed = bool(got)
                if not allowed:  # an Answer from the line of questions says why: refused, unanswered, taken off
                    self._why[tool_use_id] = getattr(got, "reason", None) or _DENY_REASON
            except Exception:
                allowed = False
        if tool_use_id is not None:
            self._decided[tool_use_id] = allowed
        if allowed:
            self._on_tool(tool_name, tool_input)
        return allowed

    async def _pre_tool_hook(self, hook_input: Any, tool_use_id: str | None, context: Any) -> dict:
        """Runs before every tool call, including ones the user's settings already allow."""
        allowed = await self.permission_handler(
            hook_input.get("tool_name", ""), hook_input.get("tool_input") or {}, tool_use_id
        )
        output = {"hookEventName": "PreToolUse", "permissionDecision": "allow" if allowed else "deny"}
        if not allowed:
            output["permissionDecisionReason"] = self._why.get(tool_use_id, _DENY_REASON)
        return {"hookSpecificOutput": output}

    async def _can_use_tool(self, tool_name: str, tool_input: dict, context: Any) -> Any:
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if await self.permission_handler(tool_name, tool_input, getattr(context, "tool_use_id", None)):
            return PermissionResultAllow()
        return PermissionResultDeny(message=self._why.get(getattr(context, "tool_use_id", None), _DENY_REASON))

    async def __aenter__(self) -> "Brain":
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, HookMatcher

        options = ClaudeAgentOptions(
            cwd=self._cwd,
            setting_sources=["user", "project", "local"],
            system_prompt={"type": "preset", "preset": "claude_code", "append": voice_prompt(self._name)},
            can_use_tool=self._can_use_tool,
            hooks={"PreToolUse": [HookMatcher(hooks=[self._pre_tool_hook], timeout=_HOOK_TIMEOUT_S, on_failure="block")]},
            disallowed_tools=["AskUserQuestion"],
            mcp_servers=self._mcp_servers,
            include_partial_messages=True,
            # The CLI echoes every question with the uuid it was sent with: `ask` reads only what follows its own.
            extra_args={"replay-user-messages": None},
            model=self._model,
            effort=self._effort,
            resume=self._resume,
            env=self._compaction_env(),
        )
        try:
            self._client = ClaudeSDKClient(options=options)
            await self._client.connect()
        except Exception as e:
            raise BrainError(f"cannot start Claude session: {e}") from e
        await self._measure()
        self.listen()
        return self

    def listen(self) -> None:
        """Start reading the session's stream (again, if it stopped)."""
        if self._pump is None or self._pump.done():
            self._pump = asyncio.ensure_future(self._read_all())

    async def _read_all(self) -> None:
        try:
            async for message in self._client.receive_messages():
                self._route(message)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._inbox.put_nowait(e)
        self._inbox.put_nowait(_ENDED)

    def _route(self, message: Any) -> None:
        from claude_agent_sdk import ResultMessage, StreamEvent

        self._watch_memory(message)
        cut = False
        if isinstance(message, ResultMessage):
            self.session_id = message.session_id or self.session_id
            cut, self._cut = self._cut, False  # the first end after an interrupt is the cut turn's
        if self._busy:
            self._inbox.put_nowait(message)
        elif isinstance(message, ResultMessage):
            said, self._unasked = "".join(self._unasked).strip(), []
            if said and not cut and not message.is_error and self._on_unasked is not None:
                try:
                    self._on_unasked(said)
                except Exception:
                    pass
        elif isinstance(message, StreamEvent) and message.parent_tool_use_id is None:
            event = message.event
            if event.get("type") == "content_block_delta" and event["delta"].get("type") == "text_delta":
                self._unasked.append(event["delta"]["text"])
            elif event.get("type") == "content_block_stop":
                self._unasked.append("\n")

    def _compaction_env(self) -> dict[str, str]:
        """The CLI compacts by itself: while idle, before the hour-long prompt cache runs out, and at the edge of
        the window. Both thresholds are only set lower, so a voice turn never carries a huge context."""
        env = {}
        if self._compact_window:
            env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(self._compact_window)
        if self._idle_compact_tokens:
            env["CLAUDE_CODE_IDLE_COMPACT_MIN_TOKENS"] = str(self._idle_compact_tokens)
        return env

    async def _measure(self) -> None:
        """The size of a resumed conversation, before its first question shows it."""
        try:
            usage = await asyncio.wait_for(self._client.get_context_usage(), timeout=10)
            self.tokens = int(usage["totalTokens"])
        except Exception:
            return
        self._tell()

    def _tell(self, compacted: int | None = None) -> None:
        if self._on_memory is not None:
            try:
                self._on_memory({"tokens": self.tokens, "compacting": self.compacting, "compacted": compacted})
            except Exception:
                pass

    def _watch_memory(self, message: Any) -> None:
        """Compaction and the context size, from whatever passes in the stream, this turn's or not."""
        from claude_agent_sdk import StreamEvent, SystemMessage

        if isinstance(message, SystemMessage):
            if message.subtype == "status":
                compacting = message.data.get("status") == "compacting"
                if compacting != self.compacting:
                    self.compacting = compacting
                    self._tell()
            elif message.subtype == "compact_boundary":
                meta = message.data.get("compact_metadata") or {}
                self.compacting = False
                self.tokens = None  # unknown until the next request: the summary is far shorter
                self._tell(compacted=meta.get("pre_tokens") or 0)
        elif isinstance(message, StreamEvent) and message.parent_tool_use_id is None:
            if message.event.get("type") == "message_start":
                usage = (message.event.get("message") or {}).get("usage") or {}
                self.tokens = sum(int(usage.get(k) or 0) for k in
                                  ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                self._tell()

    async def __aexit__(self, *exc) -> None:
        pump, self._pump = self._pump, None
        if pump is not None:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        self._inbox = asyncio.Queue()
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

    async def ask(self, text: str) -> AsyncIterator[str]:
        """Send one user turn; yield the answer's text as it streams. A newline separates text blocks.

        The stream is shared by every turn of the session: the ending of a turn that was cut short, a turn the CLI
        started on its own (a background task finished), the deny of a question nobody answered. Everything before
        the echo of this question belongs to some other turn and is read away, so no answer comes one question late."""
        from claude_agent_sdk import ResultMessage, StreamEvent, UserMessage

        if self._client is None:
            raise BrainError("brain is not connected")
        self._decided.clear()
        self._why.clear()
        mark = str(uuid.uuid4())
        self.listen()

        async def question():
            yield {"type": "user", "uuid": mark, "message": {"role": "user", "content": text},
                   "parent_tool_use_id": None, "session_id": "default"}

        pending: asyncio.Future | None = None
        self._unasked = []  # a turn of its own cut short by this question: its rest comes before the echo
        self._busy = True
        try:
            await self._client.query(question())
            ours = told = False
            while True:
                pending = pending or asyncio.ensure_future(self._inbox.get())
                if self.compacting and not told:
                    await asyncio.wait({pending}, timeout=_COMPACTING_SAY_AFTER_S)
                    if not pending.done():
                        told = True
                        yield _COMPACTING_SAID
                        continue
                try:
                    message = await pending
                finally:
                    pending = None
                if message is _ENDED:
                    break
                if isinstance(message, Exception):
                    raise BrainError(str(message) or type(message).__name__) from message
                if isinstance(message, ResultMessage):
                    if not ours:
                        continue  # the end of an earlier turn
                    if message.is_error:
                        raise BrainError(message.result or "; ".join(message.errors or []) or message.subtype)
                    return
                if not ours:
                    ours = isinstance(message, UserMessage) and message.uuid == mark
                    continue
                if isinstance(message, StreamEvent) and message.parent_tool_use_id is None:
                    event = message.event
                    if event.get("type") == "content_block_delta" and event["delta"].get("type") == "text_delta":
                        yield event["delta"]["text"]
                    elif event.get("type") == "content_block_stop":
                        yield "\n"
            raise BrainError("the session ended")
        except BrainError:
            raise
        except Exception as e:
            raise BrainError(str(e) or type(e).__name__) from e
        finally:
            self._busy = False
            if pending is not None:
                pending.cancel()

    async def reconnect(self) -> None:
        """Start the session anew with the prompt as it is on disk now, going on with the same conversation."""
        await self.__aexit__(None, None, None)
        self._resume = self.session_id
        try:
            await self.__aenter__()
        except BrainError:
            if self._resume is None:
                raise
            self._resume = self.session_id = None  # the conversation could not be continued: a fresh one beats none
            await self.__aenter__()

    async def interrupt(self) -> None:
        """Cut the turn that is running. With no turn running nothing is sent: the CLI's interrupt also stops the
        session's background agents, and those must outlive a stop pressed while an answer is only being spoken."""
        if self._client is not None and self._busy:
            self._cut = True
            try:
                await self._client.interrupt()
            except Exception:
                pass
