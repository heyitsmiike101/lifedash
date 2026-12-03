"""Adding a tag to an open note saves it.

Reported as "it does not save the tag consistently", and the word doing the
work there was *consistently*. The modal's autosave listened to exactly two
things, the title and the body. The tag widget is decoration over a hidden
input that script writes to, and writing to a hidden input fires nothing -- so
adding a tag changed neither of the things being watched and nothing was
scheduled. The Close button only flushes when a save is already pending, so it
threw the tag away; Escape and the backdrop call flush() unconditionally, so
they saved it. Same note, same tag, different way out, different answer.

Running this against the unfixed build returns the bug verbatim:

    typedThenClosed: []            <- the tag, gone
    removedThenClosed: [keepme, removeme]
    escaped: [charlie]             <- and this one worked, which is the tell

None of which a source assertion can see. It needs a real widget, a real
click, a real Close, and then the server's opinion of what it stored.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_tags.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")

pytestmark = pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


def test_a_tag_survives_every_way_out_of_a_note(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Type it, press Enter, close. The commonest way to tag a note, and the
    # one that lost the tag outright.
    assert report["typedThenClosed"] == ["alpha"]

    # Type it and close without pressing Enter. Blur commits a half-typed tag,
    # but the Close click raced that commit; now the way out asks for it.
    assert report["uncommittedThenClosed"] == ["bravo"]

    # Taking one off has to stick as hard as putting one on.
    assert report["removedThenClosed"] == ["keepme"]

    # This one always worked, which is exactly why the bug read as random.
    assert report["escaped"] == ["charlie"]

    # And it has to reach the tile, not just the database.
    assert report["onTheTile"] is True

    # The debounce exists so that a glance is not a POST. Opening a note and
    # closing it untouched must still write nothing.
    assert report["untouchedWroteNothing"] is True
    assert report["untouchedTags"] == ["original"]


# --------------------------------------------------------------- the wiring
#
# These run everywhere, including where the browser harness is not installed,
# so the wiring cannot quietly come undone in an environment with no WebKit.


def _region(name: str) -> str:
    """The text of one function in notes.js, so an assertion about it cannot
    be satisfied by an identical line somewhere else in a 2900-line file."""
    start = _NOTES_JS.index(name)
    depth, i, started = 0, start, False
    while i < len(_NOTES_JS):
        if _NOTES_JS[i] == "{":
            depth += 1
            started = True
        elif _NOTES_JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return _NOTES_JS[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


def test_writing_a_tag_announces_it():
    body = _region("function write(list)")
    assert "dispatchEvent" in body
    assert "bubbles: true" in body


def test_the_modal_listens_for_it():
    # Phase 86 pulled the autosaved fields (title/body/tags) out of
    # wireModal into wirePanel, so a note can be wired once and moved
    # between a full modal and a split slot without re-wiring -- see
    # wirePanel's own docstring comment.
    body = _region("function wirePanel(panel, opts)")
    assert re.search(r"tagsHidden\.addEventListener\(\s*[\"']input[\"']", body)


def test_every_way_out_commits_a_half_typed_tag():
    # The Close button (in wirePanel, which owns every note's own chrome)
    # plus the backdrop and Escape (in attachFullChrome, which wireModal and
    # split's own movePanelToFull both use to wire a full-note backdrop).
    # Three call sites total, same as before phase 86 split them across two
    # functions instead of leaving them all inlined in one.
    panel_body = _region("function wirePanel(panel, opts)")
    chrome_body = _region("function attachFullChrome(modal, panel, api)")
    calls = (
        panel_body.count("commitTags()") - panel_body.count("function commitTags()")
        + chrome_body.count("commitTags()")
    )
    # Close, backdrop and Escape now share requestClose(), which commits once;
    # the chrome's two paths go through api.requestClose() rather than each
    # calling commitTags() themselves.
    assert calls == 1
    assert chrome_body.count("api.requestClose()") == 2


def test_the_tag_box_can_be_asked_to_commit():
    assert 'hidden.addEventListener("lifedash:commit-tags", commit)' in _NOTES_JS
