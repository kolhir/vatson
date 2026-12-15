import asyncio

from starlette.testclient import TestClient

from watson.devices import Devices
from watson.ui import UiHub
from watson.usage import Usage, parse
from watson.web import build_app

SAMPLE = """You are currently using your subscription to power your Claude Code usage

Current session: 99% used · resets Dec 10, 3pm (Europe/Berlin)
Current week (all models): 43% used · resets Dec 14, 6pm (Europe/Berlin)
Current week (Fable): 73% used · resets Dec 14, 6pm (Europe/Berlin)

What is eating your limit: 12 sessions in watson: 40% of the week
"""

AWAY = {"x-forwarded-for": "100.64.1.7", "host": "my-pc.example.ts.net"}


def test_the_limits_are_read_from_what_claude_answers():
    assert parse(SAMPLE) == [
        {"label": "5 часов", "used": 99, "resets": "Dec 10, 3pm"},
        {"label": "Неделя, все модели", "used": 43, "resets": "Dec 14, 6pm"},
        {"label": "Неделя, Fable", "used": 73, "resets": "Dec 14, 6pm"},
    ]


def test_an_answer_without_the_week_gives_only_the_five_hours():
    assert parse("Current session: 5% used · resets Dec 10, 3pm (Europe/Berlin)\n") == [
        {"label": "5 часов", "used": 5, "resets": "Dec 10, 3pm"}]


def test_a_limit_not_known_yet_is_shown_under_its_own_name():
    assert parse("Extra usage: 10% used · resets Jan 1 (UTC)") == [{"label": "Extra usage", "used": 10, "resets": "Jan 1"}]


def test_junk_gives_no_limits():
    assert parse("") == [] and parse("Error: not logged in\nRun claude login") == [] and parse(None) == []


class _Run:
    def __init__(self, *answers) -> None:
        self.answers, self.calls = list(answers), 0

    async def __call__(self) -> str:
        self.calls += 1
        await asyncio.sleep(0.01)
        got = self.answers.pop(0)
        if isinstance(got, Exception):
            raise got
        return got


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


async def test_the_limits_are_asked_once_in_five_minutes():
    run, clock = _Run(SAMPLE, SAMPLE), _Clock()
    usage = Usage(run, clock=clock, now=lambda: 1_700_000_000.0)
    first = await usage.get()
    clock.t += 299
    second = await usage.get()
    assert run.calls == 1 and first == second and first["ok"] and first["at"] == 1_700_000_000.0 and len(first["items"]) == 3
    clock.t += 1
    await usage.get()
    assert run.calls == 2


async def test_two_who_ask_at_once_share_one_run():
    run = _Run(SAMPLE)
    usage = Usage(run)
    one, two = await asyncio.gather(usage.get(), usage.get())
    assert run.calls == 1 and one == two and one["ok"]


async def test_a_failed_run_gives_the_last_good_limits_with_the_error():
    run, clock = _Run(SAMPLE, RuntimeError("claude не ответил вовремя"), "nonsense"), _Clock()
    usage = Usage(run, clock=clock, now=lambda: 1_700_000_000.0)
    good = await usage.get()
    clock.t += 300
    bad = await usage.get()
    assert bad == {**good, "ok": False, "error": "claude не ответил вовремя"}
    clock.t += 300
    junk = await usage.get()
    assert junk["items"] == good["items"] and not junk["ok"] and junk["error"]


async def test_refresh_asks_again_but_not_more_often_than_every_half_minute():
    run, clock = _Run(SAMPLE, SAMPLE, SAMPLE), _Clock()
    usage = Usage(run, clock=clock)
    await usage.get()
    clock.t += 10
    await usage.get(fresh=True)
    assert run.calls == 1
    clock.t += 20
    await usage.get(fresh=True)
    assert run.calls == 2


def test_the_limits_are_given_at_home_and_to_a_paired_device_only(tmp_path):
    run = _Run(SAMPLE, SAMPLE)
    hub, devices = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p"), Devices(tmp_path / "devices.json")
    app = build_app(hub, object(), hosts={"127.0.0.1:8765", "my-pc.example.ts.net"}, local_hosts={"127.0.0.1:8765"},
                    devices=devices, usage=Usage(run, fresh_every=0))
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    got = c.get("/api/usage")
    assert got.status_code == 200 and got.headers["cache-control"] == "no-store"
    assert got.json()["ok"] and [x["used"] for x in got.json()["items"]] == [99, 43, 73]
    assert c.get("/api/usage", headers=AWAY).status_code == 401
    assert run.calls == 1
    origin = {**AWAY, "origin": "https://my-pc.example.ts.net"}
    cookie = c.post("/api/pair", json={"code": devices.new_code()}, headers=origin).headers["set-cookie"].split(";")[0]
    assert c.get("/api/usage", headers={**AWAY, "cookie": cookie}).json()["items"][0]["label"] == "5 часов"
    assert run.calls == 1  # kept: not asked again
    assert c.get("/api/usage?fresh=1", headers={**AWAY, "cookie": cookie}).json()["ok"] and run.calls == 2


def test_without_a_source_of_limits_the_route_says_so(tmp_path):
    hub = UiHub(sessions_dir=tmp_path / "s", projects_dir=tmp_path / "p")
    got = TestClient(build_app(hub, object())).get("/api/usage")
    assert got.status_code == 404 and got.json()["error"]
