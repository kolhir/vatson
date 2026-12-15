from watson.devices import Devices


def test_a_device_is_paired_with_a_code_shown_at_home_and_known_from_then_on(tmp_path):
    d = Devices(tmp_path / "devices.json")
    code = d.new_code(now=100)
    assert len(code) == 6 and code.isdigit()
    token = d.pair(code, "iPhone, Safari", now=130)
    assert token and d.known(token, now=140)
    assert d.pair(code, "другой", now=150) is None  # a code works once
    assert not d.known("не тот", now=150) and not d.known("", now=150)
    again = Devices(tmp_path / "devices.json")  # survives a restart; the file never holds the token itself
    assert again.known(token, now=200) and token not in (tmp_path / "devices.json").read_text()
    assert [(x["label"], x["seen"]) for x in again.listing()] == [("iPhone, Safari", 200)]


def test_a_code_expires_and_guessing_it_burns_it(tmp_path):
    d = Devices(tmp_path / "devices.json")
    code = d.new_code(now=0)
    assert d.pair(code, "поздно", now=301) is None
    code = d.new_code(now=1000)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert d.pair(wrong, "чужой", now=1001) is None
    assert d.pair(code, "хозяин", now=1002) is None  # five wrong guesses: this code is gone
    assert d.pair("", "пусто", now=1003) is None


def test_a_forgotten_device_is_no_longer_let_in(tmp_path):
    d = Devices(tmp_path / "devices.json")
    a, b = d.pair(d.new_code(now=0), "телефон", now=1), d.pair(d.new_code(now=2), "планшет", now=3)
    first = next(x["id"] for x in d.listing() if x["label"] == "телефон")
    assert d.forget(first) and not d.forget(first)
    assert not d.known(a, now=5) and d.known(b, now=5)
    assert d.forget_token(b) and not d.known(b, now=6) and d.listing() == []
