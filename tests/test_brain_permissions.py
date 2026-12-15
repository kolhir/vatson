from watson.brain import Brain

modes: list[bool] = []


def make(answer=True, raises=False):
    asked, tools = [], []
    modes.clear()

    async def confirm(spoken: str, strict: bool) -> bool:
        asked.append(spoken)
        modes.append(strict)
        if raises:
            raise RuntimeError("microphone died")
        return answer

    brain = Brain(cwd="/tmp", confirm=confirm, on_tool=lambda name, inp: tools.append((name, inp)))
    return brain, asked, tools


async def test_safe_tool_allowed_without_asking():
    brain, asked, _ = make()
    assert await brain.permission_handler("Read", {"file_path": "/tmp/a"}) is True
    assert asked == []


async def test_dangerous_tool_allowed_after_spoken_yes():
    brain, asked, _ = make(answer=True)
    assert await brain.permission_handler("Bash", {"command": "git push"}) is True
    assert len(asked) == 1 and "git push" in asked[0]
    assert modes == [True]


async def test_dangerous_tool_denied_after_spoken_no():
    brain, asked, _ = make(answer=False)
    assert await brain.permission_handler("Bash", {"command": "git push"}) is False
    assert len(asked) == 1


async def test_failure_while_asking_means_denied():
    brain, _, _ = make(raises=True)
    assert await brain.permission_handler("Bash", {"command": "git push"}) is False


async def test_on_tool_sees_only_calls_that_will_run():
    brain, _, tools = make(answer=False)
    await brain.permission_handler("Read", {"file_path": "/tmp/a"})
    await brain.permission_handler("Bash", {"command": "git push"})
    assert tools == [("Read", {"file_path": "/tmp/a"})]


async def test_pre_tool_hook_denies_without_confirmation():
    brain, _, _ = make(answer=False)
    out = await brain._pre_tool_hook({"tool_name": "Bash", "tool_input": {"command": "rm a"}, "tool_use_id": "t1"}, "t1", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"


async def test_pre_tool_hook_allows_safe_call():
    brain, _, _ = make()
    out = await brain._pre_tool_hook({"tool_name": "Grep", "tool_input": {"pattern": "x"}, "tool_use_id": "t2"}, "t2", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"


async def test_same_tool_use_is_asked_once_across_hook_and_callback():
    brain, asked, _ = make(answer=True)
    await brain._pre_tool_hook({"tool_name": "Bash", "tool_input": {"command": "git push"}, "tool_use_id": "t3"}, "t3", None)
    assert await brain.permission_handler("Bash", {"command": "git push"}, tool_use_id="t3") is True
    assert len(asked) == 1


def test_voice_prompt_addresses_the_assistant_by_its_configured_name():
    from watson.brain import voice_prompt

    prompt = voice_prompt("ватсон")
    assert "Ты — Ватсон" in prompt
    assert "{name}" not in prompt and "Джарвис" not in prompt


async def test_unsure_calls_are_confirmed_leniently():
    brain, asked, _ = make(answer=True)
    assert await brain.permission_handler("Bash", {"command": "kill 123"}) is True
    assert modes == [False]


async def test_reason_for_a_question_is_reported_for_the_log():
    asked_about = []

    async def confirm(spoken: str, strict: bool) -> bool:
        return True

    brain = Brain("/tmp", confirm, lambda name, tool_input: None, on_ask=lambda *a: asked_about.append(a))
    await brain.permission_handler("Bash", {"command": "frobnicate --all"})
    await brain.permission_handler("Read", {"file_path": "a"})
    assert asked_about == [("Bash", {"command": "frobnicate --all"}, "неизвестная команда: frobnicate")]


async def test_a_question_back_is_explained_from_the_command_itself():
    prompts, explanations = [], []

    async def confirm(spoken: str, strict: bool, explain) -> bool:
        explanations.append(await explain("что ты удаляешь?"))
        return True

    async def explainer(prompt: str) -> str:
        prompts.append(prompt)
        return "Удаляю папку сборки."

    brain = Brain("/tmp", confirm, lambda name, tool_input: None, explainer=explainer)
    assert await brain.permission_handler("Bash", {"command": "rm -rf build", "description": "Чищу сборку"}) is True
    assert explanations == ["Удаляю папку сборки."]
    assert "что ты удаляешь?" in prompts[0] and "rm -rf build" in prompts[0] and "Удаление файлов" in prompts[0]


async def test_the_session_is_told_why_an_action_was_not_done():
    from watson.asks import UNANSWERED, Answer

    async def confirm(spoken: str, strict: bool):
        return Answer("timeout")

    brain = Brain(cwd="/tmp", confirm=confirm, on_tool=lambda name, inp: None)
    out = await brain._pre_tool_hook({"tool_name": "Bash", "tool_input": {"command": "git push"}}, "t9", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert out["hookSpecificOutput"]["permissionDecisionReason"] == UNANSWERED
