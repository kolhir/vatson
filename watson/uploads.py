"""Files sent from a phone: a photo, a screenshot, a document attached to a request.

Each is kept under ui/uploads/<day>/<clean name> and handed to the assistant as a line "📎 <path>" under the
request: he opens it himself (pictures he sees). A day's folder goes away after keep_days. Only what lies inside
the folder is ever given back, by its day and name.

An iPhone photo comes as HEIC, which neither a browser nor the assistant can look at: a JPEG made from it is kept
beside it (<name>.heic.jpg) and stands for it everywhere; the original stays to be downloaded. Without pillow-heif
there is no JPEG, and the photo is a plain file."""
from __future__ import annotations

import datetime as dt
import re
import shutil
import unicodedata
from pathlib import Path

MAX_BYTES = 25 * 1024 * 1024
KEEP_DAYS = 30
MARK = "📎 "  # a line under a request that names an attached file
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}  # what a browser shows and the assistant sees as it is
HEIC = {".heic", ".heif"}
PREVIEW_PX = 2560
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_UNSAFE = re.compile(r"[^\w.\- ()]+")


class UploadError(ValueError):
    """The file is not taken; the message says why, in words for the phone."""


def clean_name(name: str) -> str:
    """A file name that is only a name: no folders, no control or shell characters, no leading dots, not too long."""
    name = unicodedata.normalize("NFC", str(name or "")).replace("\\", "/").rsplit("/", 1)[-1]
    name = _UNSAFE.sub("_", name).strip(" ._")
    name = re.sub(r"_{2,}", "_", name)
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    ext = ext[:12]
    stem = stem[: 99 - len(ext)].strip(" ._") or "file"
    return f"{stem}.{ext}" if ext else stem


class Uploads:
    def __init__(self, root: Path, max_bytes: int = MAX_BYTES, keep_days: int = KEEP_DAYS) -> None:
        self.root = root
        self.max_bytes, self.keep_days = max_bytes, keep_days

    def save(self, name: str, data: bytes, today: dt.date | None = None) -> dict:
        if not data:
            raise UploadError("Файл пустой.")
        if len(data) > self.max_bytes:
            raise UploadError(f"Файл больше {self.max_bytes // (1024 * 1024)} МБ: не принял.")
        day = (today or dt.date.today()).isoformat()
        folder = self.root / day
        folder.mkdir(parents=True, exist_ok=True)
        base = clean_name(name)
        stem, dot, ext = base.rpartition(".")
        if not dot:
            stem, ext = base, ""
        target = folder / base
        for n in range(2, 1000):
            if not target.exists():
                break
            target = folder / (f"{stem}-{n}.{ext}" if ext else f"{stem}-{n}")
        target.write_bytes(data)
        if target.suffix.lower() in HEIC:
            heic_preview(target)
        self.sweep(today)
        return self.describe(target)

    def describe(self, file: Path) -> dict:
        """-> {path: what the assistant opens, url: what the page shows, name, size, image, original: the url of the
        file as sent, when what is shown is a JPEG made from it}."""
        url = lambda f: f"/api/uploads/{f.parent.name}/{f.name}"
        preview = _preview_of(file)
        shown = preview if preview.is_file() else file
        got = {"path": str(shown.resolve()), "url": url(shown), "name": file.name, "size": file.stat().st_size,
               "image": shown.suffix.lower() in IMAGES}
        if shown != file:
            got["original"] = url(file)
        return got

    def find(self, day: str, name: str) -> Path | None:
        """The file sent on that day under that name; None for anything else, a path out of the folder above all."""
        if not _DAY.fullmatch(day) or name != clean_name(name):
            return None
        file = (self.root / day / name).resolve()
        if file.parent != (self.root / day).resolve() or not file.is_file():
            return None
        return file

    def owns(self, path: str) -> Path | None:
        """The file behind an absolute path a phone names, if it is one of the files sent from it."""
        try:
            file = Path(path).resolve()
        except (OSError, ValueError, TypeError):
            return None
        return self.find(file.parent.name, file.name) if file.parent.parent == self.root.resolve() else None

    def sweep(self, today: dt.date | None = None) -> int:
        """Drop the days older than keep_days; -> how many."""
        edge = (today or dt.date.today()) - dt.timedelta(days=self.keep_days)
        gone = 0
        if not self.root.is_dir():
            return 0
        for folder in self.root.iterdir():
            try:
                old = folder.is_dir() and _DAY.fullmatch(folder.name) and dt.date.fromisoformat(folder.name) < edge
            except ValueError:  # 2026-13-40: not a day, not ours to remove
                old = False
            if old:
                shutil.rmtree(folder, ignore_errors=True)
                gone += 1
        return gone


def _preview_of(file: Path) -> Path:
    return file.with_name(file.name + ".jpg")


def heic_preview(file: Path) -> Path | None:
    """A JPEG of a HEIC photo, turned the way it was taken and at most PREVIEW_PX on a side; None when it cannot be
    made (no pillow-heif here, or the file is not a picture after all)."""
    try:
        import pillow_heif
        from PIL import Image, ImageOps
    except ImportError:
        return None
    pillow_heif.register_heif_opener()
    target = _preview_of(file)
    try:
        with Image.open(file) as picture:
            picture = ImageOps.exif_transpose(picture)
            picture.thumbnail((PREVIEW_PX, PREVIEW_PX))
            picture.convert("RGB").save(target, "JPEG", quality=85)
    except Exception:  # a broken or a fake photo: it stays a plain file
        target.unlink(missing_ok=True)
        return None
    return target


def with_files(text: str, files: list[Path]) -> str:
    """The request as the assistant gets it: the words, then a line for every attached file."""
    lines = [MARK + str(f) for f in files]
    return "\n".join([text.strip(), *lines] if text.strip() else lines)
