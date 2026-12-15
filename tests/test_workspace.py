import os

from watson.workspace import Desk


def desk(tmp_path, runs=None):
    home = tmp_path / "home"
    for p in ["developing/crm/.git", "developing/catalog", "developing/group/inner/.git", "developing/group/plain", "developing/file.txt"]:
        (home / p).parent.mkdir(parents=True, exist_ok=True)
        (home / p).mkdir() if not p.endswith(".txt") else (home / p).write_text("x")
    used = tmp_path / "projects" / str(home / "developing" / "catalog").replace("/", "-")
    used.mkdir(parents=True)
    os.utime(used, (2_000_000_000, 2_000_000_000))
    return Desk(home, home / "developing", tmp_path / "projects", run=(runs.append if runs is not None else None)), home


def test_projects_are_folders_recently_used_first(tmp_path):
    d, home = desk(tmp_path)
    names = [p["name"] for p in d.find("")]
    assert names[0] == "catalog" and set(names) == {"catalog", "crm", "group", "group/inner", "~"}
    assert [p["name"] for p in d.find("INN")] == ["group/inner"]
    assert d.find("crm")[0]["path"] == str(home / "developing" / "crm")


def test_a_new_session_opens_in_a_terminal_in_that_folder(tmp_path):
    runs = []
    d, home = desk(tmp_path, runs)
    assert d.open(str(home / "developing" / "crm"), "прогони; rm -rf /") is True
    cmd = runs[0]
    assert f"--working-directory={home / 'developing' / 'crm'}" in cmd and cmd[-1] == "прогони; rm -rf /"
    assert d.open(str(home / "developing" / "crm"), "") is True and "прогони" not in " ".join(runs[1])


def test_only_real_folders_inside_home_are_opened(tmp_path):
    runs = []
    d, home = desk(tmp_path, runs)
    assert d.open("/etc", "") is False
    assert d.open(str(home / "developing" / "missing"), "") is False
    assert d.open(str(home / "developing" / "crm" / ".." / ".." / ".." / ".."), "") is False
    assert runs == []
