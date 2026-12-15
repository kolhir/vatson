import datetime as dt

import pytest

from watson.uploads import MARK, UploadError, Uploads, clean_name, with_files


@pytest.mark.parametrize("given, clean", [
    ("photo.jpg", "photo.jpg"),
    ("../../etc/passwd", "passwd"),
    ("C:\\Users\\me\\скрин 1.png", "скрин 1.png"),
    (".bashrc", "bashrc"),
    ("a;rm -rf $(x).txt", "a_rm -rf _(x).txt"),
    ("", "file"),
    ("...", "file"),
    ("x" * 300 + ".pdf", "x" * 96 + ".pdf"),
])
def test_a_file_name_is_only_a_name(given, clean):
    assert clean_name(given) == clean


def test_a_file_is_kept_by_day_and_found_again_by_its_day_and_name(tmp_path):
    up = Uploads(tmp_path / "uploads")
    day = dt.date(2026, 12, 11)
    got = up.save("Скриншот.png", b"\x89PNG data", today=day)
    again = up.save("Скриншот.png", b"other", today=day)
    assert got["name"] == "Скриншот.png" and again["name"] == "Скриншот-2.png"  # nothing is written over
    assert got["url"] == "/api/uploads/2026-12-11/Скриншот.png" and got["image"] is True and got["size"] == 9
    assert up.find("2026-12-11", "Скриншот.png").read_bytes() == b"\x89PNG data"
    assert up.owns(got["path"]) is not None


def test_nothing_outside_the_folder_is_ever_found(tmp_path):
    up = Uploads(tmp_path / "uploads")
    up.save("a.txt", b"a", today=dt.date(2026, 12, 11))
    (tmp_path / "secret.txt").write_text("no")
    assert up.find("..", "secret.txt") is None
    assert up.find("2026-12-11", "../../secret.txt") is None
    assert up.find("2026-12-11", "missing.txt") is None
    assert up.owns(str(tmp_path / "secret.txt")) is None
    assert up.owns(str(tmp_path / "uploads" / "2026-12-11" / ".." / ".." / "secret.txt")) is None


def test_too_big_or_empty_is_refused(tmp_path):
    up = Uploads(tmp_path / "uploads", max_bytes=10)
    with pytest.raises(UploadError, match="МБ"):
        up.save("big.bin", b"x" * 11)
    with pytest.raises(UploadError):
        up.save("empty.bin", b"")


def test_days_older_than_a_month_go_away(tmp_path):
    up = Uploads(tmp_path / "uploads")
    up.save("old.txt", b"1", today=dt.date(2026, 11, 1))
    up.save("recent.txt", b"1", today=dt.date(2026, 11, 20))
    (tmp_path / "uploads" / "notes").mkdir()  # not a day: not touched
    up.save("new.txt", b"1", today=dt.date(2026, 12, 11))
    assert sorted(p.name for p in (tmp_path / "uploads").iterdir()) == ["2026-11-20", "2026-12-11", "notes"]


def test_the_request_names_the_attached_files_under_the_words(tmp_path):
    f = tmp_path / "a.png"
    assert with_files("что тут?", [f]) == f"что тут?\n{MARK}{f}"
    assert with_files("", [f]) == f"{MARK}{f}"
    assert with_files("просто", []) == "просто"


def test_an_iphone_photo_is_shown_and_given_as_a_jpeg_made_from_it(tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")
    from PIL import Image

    sent = tmp_path / "sent.heic"
    pillow_heif.from_pillow(Image.new("RGB", (4000, 3000), (200, 40, 40))).save(sent)
    up = Uploads(tmp_path / "uploads")
    got = up.save("IMG_0001.HEIC", sent.read_bytes(), today=dt.date(2026, 12, 11))
    assert got["name"] == "IMG_0001.HEIC" and got["image"] is True
    assert got["url"] == "/api/uploads/2026-12-11/IMG_0001.HEIC.jpg"
    assert got["original"] == "/api/uploads/2026-12-11/IMG_0001.HEIC"
    assert got["path"].endswith("IMG_0001.HEIC.jpg") and up.owns(got["path"]) is not None  # the assistant opens the JPEG
    with Image.open(got["path"]) as jpeg:
        assert jpeg.format == "JPEG" and max(jpeg.size) == 2560


def test_a_photo_that_is_not_one_stays_a_plain_file(tmp_path):
    up = Uploads(tmp_path / "uploads")
    got = up.save("fake.heic", b"not a picture", today=dt.date(2026, 12, 11))
    assert got["image"] is False and "original" not in got and got["url"].endswith("/fake.heic")
    assert not (tmp_path / "uploads" / "2026-12-11" / "fake.heic.jpg").exists()
