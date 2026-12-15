"""Which project a folder belongs to, as the desks are named: every session, its terminal and what the assistant shows
for a project live on that project's desk. Known folders have their own names; any other folder under the projects
root is a project named after its top folder; the home folder and what lies outside the root belong to none."""
from __future__ import annotations

from pathlib import Path, PurePosixPath

# (how a folder of the path is recognised, the desk's title)
# Filled from `projects` in config.toml at start (see watson/cli.py).
KNOWN: list[tuple[str, str]] = []


def _known(part: str) -> str | None:
    for mark, title in KNOWN:
        if part == mark or (mark.endswith("*") and part.startswith(mark[:-1])):
            return title
    return None


def project_of(cwd: str, root: Path | None = None) -> str:
    """The project of a folder: its desk's title, or '' when it belongs to none."""
    if not cwd:
        return ""
    path = PurePosixPath(cwd)
    base = PurePosixPath(str(root if root is not None else Path.home() / "developing"))
    for part in path.parts:
        title = _known(part)
        if title:
            return title
    try:
        rest = path.relative_to(base).parts
    except ValueError:
        return ""
    return rest[0] if rest else ""


def project_named(said: str) -> str:
    """A project as the assistant names it (a desk's title or a folder): the title of its desk."""
    said = " ".join(str(said or "").split())
    return _known(said) or said
