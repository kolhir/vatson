import os
import time

import pytest

from watson.terminals import TerminalError, Terminals


@pytest.fixture
def terms(tmp_path):
    (tmp_path / "home" / "work").mkdir(parents=True)
    (tmp_path / "ssh_config").write_text("Host prod staging\n  HostName 10.0.0.1\nHost *\n  User me\nhost Lab-1 !skip w?ld\n")
    t = Terminals(tmp_path / "terminals.json", socket=f"watson-test-{os.getpid()}", home=tmp_path / "home",
                  ssh_config=tmp_path / "ssh_config")
    yield t
    t.shutdown()


def wait(check, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def screen(t, id):
    return t._tmux("capture-pane", "-p", "-t", id).stdout


def test_a_terminal_starts_in_the_folder_and_is_listed(terms, tmp_path):
    id = terms.create(cwd=str(tmp_path / "home" / "work"))
    assert terms.exists(id) and terms.listing() == [{"id": id, "title": "work", "host": "", "cwd": str(tmp_path / "home" / "work"), "runs": ""}]
    terms._tmux("send-keys", "-t", id, "pwd", "Enter")
    assert wait(lambda: str(tmp_path / "home" / "work") in screen(terms, id))


def test_without_a_folder_it_starts_at_home_and_ids_do_not_repeat(terms, tmp_path):
    a, b = terms.create(), terms.create(title="Сборка")
    assert a != b and [t["title"] for t in terms.listing()] == ["~", "Сборка"]
    assert terms.kill(a) is True and terms.kill(a) is False
    assert terms.create() not in (a, b)


@pytest.mark.parametrize("cwd", ["/nonexistent/x", "relative/path"])
def test_a_folder_that_is_not_there_is_refused(terms, cwd):
    with pytest.raises(TerminalError):
        terms.create(cwd=cwd)


@pytest.mark.parametrize("host", ["-oProxyCommand=touch /tmp/x", "a b", "host;rm", "$(id)", "user@", "@host", "a" * 300, "хост"])
def test_a_host_that_could_be_more_than_a_name_is_refused(terms, host):
    with pytest.raises(TerminalError):
        terms.create(host=host)
    assert terms.listing() == []


def test_an_ssh_terminal_runs_ssh_to_that_host_and_stays_to_show_how_it_ended(terms, tmp_path):
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "ssh"
    fake.write_text("#!/bin/sh\necho \"FAKE-SSH $*\"\nexit 7\n")
    fake.chmod(0o755)
    terms.ssh = str(fake)
    id = terms.create(host="deploy@prod.example.com")
    assert terms.listing()[0]["title"] == "deploy@prod.example.com" and terms.listing()[0]["host"] == "deploy@prod.example.com"
    assert wait(lambda: "FAKE-SSH -- deploy@prod.example.com" in screen(terms, id) and "код 7" in screen(terms, id))
    assert terms.exists(id)  # the window stays until the user has read it


def test_hosts_come_from_the_ssh_config_and_from_what_was_used(terms, tmp_path):
    assert terms.hosts() == ["Lab-1", "prod", "staging"]
    terms.ssh = "true"
    terms.create(host="me@box")
    assert terms.hosts() == ["me@box", "Lab-1", "prod", "staging"]
    again = Terminals(tmp_path / "terminals.json", socket=f"watson-test-{os.getpid()}", home=tmp_path / "home", ssh_config=tmp_path / "nope")
    assert again.hosts() == ["me@box"]


def test_a_terminal_that_ended_leaves_the_list_and_tells_about_it(terms):
    seen = []
    terms.on_change = lambda: seen.append(1)
    id = terms.create()
    assert seen == [1] and terms.refresh() is False
    terms._tmux("send-keys", "-t", id, "exit", "Enter")
    assert wait(lambda: terms.refresh()) and terms.listing() == [] and not terms.exists(id) and len(seen) == 2


def test_terminals_survive_a_restart_of_the_assistant(terms, tmp_path):
    id = terms.create(title="Долгая сборка")
    again = Terminals(tmp_path / "terminals.json", socket=f"watson-test-{os.getpid()}", home=tmp_path / "home")
    assert [t["title"] for t in again.listing()] == ["Долгая сборка"] and again.exists(id)
    assert again.attach(id)[-3:] == ["attach-session", "-t", id]


def test_the_shell_does_not_inherit_the_assistants_virtualenv(terms, monkeypatch, tmp_path):
    monkeypatch.setenv("VIRTUAL_ENV", "/x/.venv")
    monkeypatch.setenv("PATH", "/x/.venv/bin:" + os.environ["PATH"])
    id = terms.create()
    terms._tmux("send-keys", "-t", id, "echo V=[$VIRTUAL_ENV] P=$PATH", "Enter")
    assert wait(lambda: "V=[]" in screen(terms, id)) and "/x/.venv/bin" not in screen(terms, id).replace("\n", "")


def test_a_terminal_can_run_a_program_instead_of_a_shell_and_knows_its_processes(terms):
    id = terms.create(title="Сборка", command=["sh", "-c", "sleep 30; true"], runs="claude")
    assert terms.listing()[0]["runs"] == "claude"
    terms.refresh()
    pane = int(terms._tmux("list-panes", "-t", id, "-F", "#{pane_pid}").stdout)
    assert wait(lambda: open(f"/proc/{pane}/task/{pane}/children").read().split())
    child = int(open(f"/proc/{pane}/task/{pane}/children").read().split()[0])
    assert terms.owner(pane) == id and terms.owner(child) == id
    assert terms.owner(os.getpid()) is None and terms.owner(0) is None


def test_a_session_in_the_users_own_tmux_is_shown_as_it_is_without_being_owned(terms, tmp_path):
    import subprocess

    own = f"watson-own-{os.getpid()}"
    terms._own = ["tmux", "-L", own, "-f", "/dev/null"]
    subprocess.run([*terms._own, "new-session", "-d", "-s", "acme-meeting", "-x", "80", "-y", "24", "sleep", "30"], check=True)
    try:
        terms.refresh()
        id = terms.foreign("acme-meeting:@0.%0")
        assert id == "u.acme-meeting" and terms.exists(id)
        assert terms.attach(id) == [*terms._own, "attach-session", "-t", "=acme-meeting"]
        assert terms.listing() == [] and terms.kill(id) is False  # it is the user's: not listed as ours, never ended by us
        assert terms.foreign("gone:@1.%1") is None and terms.foreign("") is None and terms.foreign("a b;c:@0.%0") is None
        subprocess.run([*terms._own, "kill-server"])
        terms.refresh()
        assert not terms.exists(id) and terms.foreign("acme-meeting:@0.%0") is None
    finally:
        subprocess.run([*terms._own, "kill-server"], capture_output=True)
