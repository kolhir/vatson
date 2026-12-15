import asyncio
import json
import os

from watson.reload import Reloader, imports_ok


def project(tmp_path):
    (tmp_path / "watson" / "web" / "app").mkdir(parents=True)
    (tmp_path / "watson" / "web" / "vendor").mkdir()
    for name, text in {"watson/loop.py": "x = 1\n", "watson/voice_prompt.md": "Ты Ватсон.", "watson/web/index.html": "<html>",
                       "watson/web/app/app.js": "let a;", "watson/web/vendor/big.js": "", "config.toml": ""}.items():
        (tmp_path / name).write_text(text)
    return tmp_path


class Seen:
    def __init__(self, root, **kw):
        self.builds, self.prompts, self.restarts, self.said, self.idle, self.broken = [], 0, 0, [], True, ""
        self.reloader = Reloader(root, self.builds.append, lambda: self.idle, self.on_prompt, self.on_restart,
                                 lambda kind, text: self.said.append((kind, text)), self.check, **kw)

    async def on_prompt(self):
        self.prompts += 1

    def on_restart(self):
        self.restarts += 1

    async def check(self, root):
        return self.broken

    def ticks(self, *times):
        async def go():
            return [await self.reloader.tick(t) for t in times]
        return asyncio.run(go())


_later = [0]


def touch(path, text):
    """An edit made a moment after the previous one, whatever the resolution of the clock."""
    path.write_text(text)
    _later[0] += 1
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + _later[0] * 1_000_000_000))


def test_a_changed_page_file_gives_the_page_a_new_build_and_nothing_restarts(tmp_path):
    root = project(tmp_path)
    s = Seen(root)
    s.ticks(0)
    assert len(s.builds) == 1  # the page learns the build it was loaded with
    touch(root / "watson/web/app/app.js", "let b;")
    touch(root / "watson/web/vendor/big.js", "x")  # vendored files do not change while the assistant runs
    s.ticks(1, 2, 30)
    assert len(s.builds) == 2 and s.builds[0] != s.builds[1] and s.restarts == 0 and s.prompts == 0


def test_changed_code_restarts_the_assistant_once_the_edits_and_the_talk_have_settled(tmp_path):
    root = project(tmp_path)
    s = Seen(root, quiet_s=6, idle_s=3)
    s.ticks(0)
    touch(root / "watson/loop.py", "x = 2\n")
    assert s.ticks(1, 4) == [False, False] and s.restarts == 0  # still being edited
    s.idle = False
    assert s.ticks(8, 9) == [False, False]  # he is talking: not now
    s.idle = True
    assert s.ticks(10, 11) == [False, False]  # only just fell silent
    assert s.ticks(13.5) == [True] and s.restarts == 1


def test_code_that_does_not_load_is_reported_once_and_not_restarted_into(tmp_path):
    root = project(tmp_path)
    s = Seen(root, quiet_s=1, idle_s=0)
    s.ticks(0)
    touch(root / "watson/loop.py", "x = (\n")
    s.broken = "SyntaxError: '(' was never closed (loop.py, line 1)"
    assert s.ticks(2, 3, 4) == [False, False, False] and s.restarts == 0
    assert [kind for kind, _ in s.said] == ["error"] and "SyntaxError" in s.said[0][1]
    touch(root / "watson/loop.py", "x = 3\n")
    s.broken = ""
    assert s.ticks(5, 7) == [False, True] and s.restarts == 1


def test_a_changed_prompt_is_taken_up_without_a_restart(tmp_path):
    root = project(tmp_path)
    s = Seen(root, quiet_s=1, idle_s=2)
    s.ticks(0)
    touch(root / "watson/voice_prompt.md", "Ты Ватсон. Говори короче.")
    s.idle = False
    s.ticks(1, 2)
    assert s.prompts == 0
    s.idle = True
    s.ticks(3, 6, 7)
    assert s.prompts == 1 and s.restarts == 0


def test_the_real_check_tells_code_that_loads_from_code_that_does_not(tmp_path):
    pkg = tmp_path / "watson"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("raise SystemExit('must not be run by the check')\n")
    (pkg / "a.py").write_text("x = 1\n")
    assert asyncio.run(imports_ok(tmp_path)) == ""
    (pkg / "b.py").write_text("import nothing_like_this\n")
    assert "nothing_like_this" in asyncio.run(imports_ok(tmp_path))


def test_what_one_run_leaves_is_taken_by_the_next_only_while_fresh(tmp_path, monkeypatch):
    import json
    import time

    from watson import cli

    monkeypatch.setattr(cli, "RESTART", tmp_path / "restart.json")
    assert cli._handover() == {}
    cli.RESTART.write_text(json.dumps({"at": time.time(), "session": "abc", "watched": {"crm": 5}}))
    assert cli._handover()["session"] == "abc" and not cli.RESTART.exists()  # taken once
    cli.RESTART.write_text(json.dumps({"at": time.time() - 3600, "session": "old"}))
    assert cli._handover() == {}  # a restart by hand an hour later starts a fresh conversation
    cli.RESTART.write_text("{broken")
    assert cli._handover() == {}


def test_watched_sessions_are_handed_over():
    from watson.sessions import SessionWatcher

    a = SessionWatcher(lambda text, short: None)
    a._known, a._followed = {"101": ["done", 5]}, {"101"}
    b = SessionWatcher(lambda text, short: None)
    b.restore(json.loads(json.dumps(a.watched())))
    b.restore("мусор")
    assert b.watched() == a.watched()
