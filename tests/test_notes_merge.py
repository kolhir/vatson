"""The merge of two versions of a note (watson/web/app/notes.js: ntMerge), run in node: no text may be lost."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

NOTES_JS = Path(__file__).parent.parent / "watson" / "web" / "app" / "notes.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="no node here")


def merge(base, mine, theirs):
    script = ("globalThis.window = { addEventListener() {} }; globalThis.el = () => ({});\n" + NOTES_JS.read_text("utf-8")
              + f"\nprocess.stdout.write(JSON.stringify(ntMerge({json.dumps(base)}, {json.dumps(mine)}, {json.dumps(theirs)})));")
    return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_edits_in_different_places_both_land():
    assert merge(["a", "b", "c"], ["a2", "b", "c"], ["a", "b", "c", "d"]) == ["a2", "b", "c", "d"]


def test_the_same_block_changed_in_both_keeps_both():
    assert merge(["a", "b"], ["a", "b-mine"], ["a", "b-theirs"]) == ["a", "b-theirs", "b-mine"]


def test_a_block_deleted_on_one_side_and_kept_on_the_other_stays_deleted():
    assert merge(["a", "b", "c"], ["a", "c"], ["a", "b", "c", "z"]) == ["a", "c", "z"]


def test_identical_changes_are_not_doubled():
    assert merge(["a"], ["a", "x"], ["a", "x"]) == ["a", "x"]
