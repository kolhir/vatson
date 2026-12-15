import asyncio

from watson.dossier import (Notes, Summaries, digest, parse_addresses, parse_containers, parse_listening, task_and_steps,
                            waiting_for)
from watson.sessions import SessionStatus


def _rows(*rows):
    return [{"type": kind, "message": {"content": content}} for kind, content in rows]


def test_a_session_waiting_for_permission_names_the_action_it_asks_about():
    rows = _rows(("user", "почини"),
                 ("assistant", [{"type": "tool_use", "id": "a", "name": "Read", "input": {"file_path": "/w/api.py"}}]),
                 ("user", [{"type": "tool_result", "tool_use_id": "a", "content": "ok"}]),
                 ("assistant", [{"type": "text", "text": "Запускаю миграцию."},
                                {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "alembic upgrade head", "description": "Накатить"}}]))
    assert waiting_for(rows, SessionStatus.WAITING_PERMISSION) == "Bash: alembic upgrade head"


def test_a_session_waiting_for_an_answer_shows_its_question():
    asked = {"questions": [{"question": "Какую базу брать?", "options": [{"label": "Postgres"}, {"label": "SQLite"}]}]}
    rows = _rows(("user", "сделай"), ("assistant", [{"type": "tool_use", "id": "q", "name": "AskUserQuestion", "input": asked}]))
    assert waiting_for(rows, SessionStatus.WAITING_ANSWER) == "Какую базу брать? Варианты: Postgres, SQLite"
    plain = _rows(("user", "сделай"), ("assistant", [{"type": "text", "text": "Катить сейчас или после бэкапа?"}]))
    assert waiting_for(plain, SessionStatus.WAITING_ANSWER) == "Катить сейчас или после бэкапа?"


def test_a_session_that_works_or_has_finished_waits_for_nothing():
    rows = _rows(("assistant", [{"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "ls"}}]))
    assert waiting_for(rows, SessionStatus.WORKING) == "" and waiting_for(rows, SessionStatus.DONE) == ""
    assert waiting_for([], SessionStatus.WAITING_ANSWER) == ""


def test_the_task_is_the_last_request_and_the_steps_are_what_followed_it():
    items = [{"role": "user", "text": "старое", "at": "10:00"}, {"role": "tool", "text": "Bash: ls", "at": "10:00"},
             {"role": "user", "text": "добавь экспорт в csv", "at": "10:05"}, {"role": "assistant", "text": "Смотрю.", "at": "10:05"},
             *[{"role": "tool", "text": f"Edit: f{i}.py", "at": "10:06"} for i in range(8)]]
    task, steps = task_and_steps(items)
    assert task == "добавь экспорт в csv"
    assert [s["text"] for s in steps] == [f"Edit: f{i}.py" for i in range(2, 8)]
    assert task_and_steps([]) == ("", [])


SS = """\
LISTEN 0      511          0.0.0.0:5173       0.0.0.0:*    users:(("node",pid=11,fd=22))
LISTEN 0      511             [::]:5173          [::]:*    users:(("node",pid=11,fd=23))
LISTEN 0      128        127.0.0.1:8000       0.0.0.0:*    users:(("uvicorn",pid=12,fd=6))
LISTEN 0      128        127.0.0.1:9999       0.0.0.0:*    users:(("python",pid=13,fd=6))
LISTEN 0      4096       127.0.0.1:631        0.0.0.0:*
"""


def test_listening_ports_are_those_of_processes_started_in_the_project():
    where = {11: "/w/crm/front", 12: "/w/crm", 13: "/w/crm-old"}
    assert parse_listening(SS, where.get, "/w/crm") == [
        {"port": 5173, "proc": "node", "open": True}, {"port": 8000, "proc": "uvicorn", "open": False}]
    assert parse_listening(SS, where.get, "/w", home="/w") == []  # the home folder is not a project
    assert parse_listening("", where.get, "/w/crm") == []


def test_containers_are_those_of_the_projects_compose_file():
    out = ("crm-db-1\t0.0.0.0:5432->5432/tcp, [::]:5432->5432/tcp\t/w/crm\tUp 2 hours\n"
           "crm-redis-1\t6379/tcp\t/w/crm/deploy\tUp 2 hours\n"
           "other-web-1\t127.0.0.1:8080->80/tcp\t/w/other\tUp 1 minute\n"
           "loose\t0.0.0.0:9000->9000/tcp\t\tUp\n")
    assert parse_containers(out, "/w/crm") == [
        {"name": "crm-db-1", "ports": [{"port": 5432, "open": True}], "status": "Up 2 hours"},
        {"name": "crm-redis-1", "ports": [], "status": "Up 2 hours"}]


def test_addresses_are_the_network_and_tailscale_ones():
    out = ("1: lo    inet 127.0.0.1/8 scope host lo\n2: wlp0s20f3    inet 192.168.1.50/24 brd 192.168.1.255 scope global\n"
           "3: docker0    inet 172.17.0.1/16 scope global docker0\n5: br-1a2b    inet 172.18.0.1/16 scope global\n"
           "7: tailscale0    inet 100.64.1.2/32 scope global tailscale0\n")
    assert parse_addresses(out) == {"lan": "192.168.1.50", "tailscale": "100.64.1.2"}
    assert parse_addresses("") == {"lan": "", "tailscale": ""}


def test_notes_belong_to_a_project_and_remember_their_session(tmp_path):
    notes = Notes(tmp_path / "notes.json")
    first = notes.add("/w/crm", "id-old", "Прод-база на db2, не на db1.", by="assistant")
    notes.add("/w/crm", "id-new", "  Сначала бэкап.  ")
    notes.add("/w/lab", "id-lab", "чужое")
    assert notes.add("/w/crm", "id-new", "   ") is None
    got = Notes(tmp_path / "notes.json").of("/w/crm", "id-new")  # survives a restart, newest first
    assert [(n["text"], n["by"], n["same"]) for n in got] == [("Сначала бэкап.", "user", True), ("Прод-база на db2, не на db1.", "assistant", False)]
    assert notes.remove(first["id"]) and not notes.remove(first["id"])
    assert [n["text"] for n in notes.of("/w/crm", "id-new")] == ["Сначала бэкап."]


def test_the_digest_keeps_the_end_of_a_long_conversation():
    items = [{"role": "user", "text": "начало " + "я" * 3000, "at": ""}, {"role": "tool", "text": "Bash: pytest", "at": ""},
             {"role": "assistant", "text": "Тесты прошли.", "at": ""}]
    text = digest(items, budget=400)
    assert text.endswith("СЕССИЯ: Тесты прошли.") and "действие: Bash: pytest" in text and "начало" not in text
    assert "ПОЛЬЗОВАТЕЛЬ: начало" in digest(items)


def test_a_summary_is_made_once_per_state_of_the_conversation_and_kept(tmp_path):
    asked = []

    async def ask(prompt):
        asked.append(prompt)
        return "- сделали экспорт\n- осталась выгрузка"

    async def scenario():
        s = Summaries(tmp_path / "d", ask)
        assert s.state("id-a", ("p", 10, 1)) == "none"
        await s.make("id-a", ("p", 10, 1), "ПОЛЬЗОВАТЕЛЬ: сделай экспорт")
        assert s.state("id-a", ("p", 10, 1)) == "ready" and s.state("id-a", ("p", 20, 2)) == "stale"
        await s.make("id-a", ("p", 20, 2), "ПОЛЬЗОВАТЕЛЬ: и выгрузку")
        return Summaries(tmp_path / "d", ask)

    again = asyncio.run(scenario())
    assert again.get("id-a")["text"] == "- сделали экспорт\n- осталась выгрузка" and again.state("id-a", ("p", 20, 2)) == "ready"
    assert "сделай экспорт" in asked[0] and "- сделали экспорт" in asked[1] and "и выгрузку" in asked[1]


def test_a_summary_that_failed_is_not_retried_for_the_same_conversation(tmp_path):
    async def ask(prompt):
        raise RuntimeError("нет связи")

    async def scenario():
        s = Summaries(tmp_path / "d", ask)
        await s.make("id-a", ("p", 10, 1), "x")
        return s.state("id-a", ("p", 10, 1)), s.state("id-a", ("p", 11, 2)), s.error("id-a")

    assert asyncio.run(scenario()) == ("error", "none", "нет связи")
