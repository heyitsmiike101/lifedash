"""Three bugs the owner reported about the note editor, all fixed in one pass:

1. "Links Are unclickable when in the editor." A plain click on a link
   inside the editable body did nothing -- the browser's own rule for a
   contenteditable region is "a click just places the caret", link or no
   link. Now a click opens it in a new tab, Notion-style; the trade-off
   accepted along with that is that editing a link's TEXT means clicking
   beside it or arrowing onto it instead.

2. "When clicking and holding (such as selecting a lot of text), if you let
   go of the mouse outside of the note, it closes the note." Every overlay
   in this file (the note modal, the file viewer, the history viewer, the
   lightbox) closed on any click whose TARGET was its own backdrop, which is
   exactly what the mouseup half of a text-selection drag looks like once
   the drag has left the panel. Fixed by rekeying every one of them on where
   the gesture STARTED (wireBackdropClose), not just where it ended.

3. "Deleting a subbullet list item just pushes the second bullet to be on
   the same line as the primary bullet and doesn't delete." The backspace
   ladder's last rung used to be exec("outdent"), and WebKit's own outdent,
   run on an item with a following sibling, did not remove the item -- it
   left a stray (sometimes invalidly-nested) empty <li> behind. The fossil
   evidence in the owner's own note was a saved body reading "- " (an empty item)
   followed by "  - child" (the sibling, untouched, just orphaned next to a
   bullet that lost its own text). Replaced with a hand-rolled DOM edit
   (removeEmptyListItem) that never runs the browser's own outdent.

Most of what only a real browser can answer -- does a click actually open a
new tab without touching the editor's own DOM, does a drag off the panel
leave the note open, does a sub-bullet actually disappear rather than
corrupt its neighbors -- is proven in the webkit harness: bug 1's legs live
in check_links.mjs (test_phase59_links.py owns those assertions), bug 3's
live in check_enter.mjs (test_phase38_webkit_enter.py owns those), and the
lightbox's share of bug 2 lives in check_lightbox.mjs
(test_phase76_lightbox_duplicate.py). This file owns the one overlay that
had nowhere else to live -- the note modal's own backdrop-drag check,
check_modal_drag.mjs -- plus the source-level assertions common to all
three fixes.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_modal_drag.mjs"
JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")


def _function(name: str) -> str:
    """The whole text of one function, by matching its braces."""
    start = JS.index(name)
    depth, i, started = 0, start, False
    while i < len(JS):
        if JS[i] == "{":
            depth += 1
            started = True
        elif JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return JS[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


# =========================================================== bug 1: links


def test_link_clicks_are_wired_into_makeeditor():
    assert "wireLinkClicks(ed)" in JS
    assert "function wireLinkClicks" in JS


def test_a_link_in_the_editor_can_still_be_opened_gated_to_http_s():
    """Slice 14A moved the OPEN off the plain click (a plain click in an
    editor places the caret -- see wireLinkClicks' own block comment and note
    #47 round 12) and onto Ctrl/Cmd-click, a middle click, and the link bar's
    own button. This phase's own answer -- "a link in a note is reachable at
    all, and only over http(s)" -- is still true; only the gesture moved."""
    body = _function("function wireLinkClicks") + _function("function openLinkBar")
    assert body.count('window.open(link.href, "_blank", "noopener,noreferrer")') == 3
    gate = _function("function linkUnder")
    assert re.search(r"https\?:\$", gate), "the http(s) gate should be a real regex, not a substring check"
    assert "e.preventDefault()" in body


def test_attachment_chips_are_excluded_before_anything_else():
    gate = _function("function linkUnder")
    assert 'target.closest("a.note-attachment")' in gate
    # The attachment check has to come before the generic <a> lookup, or a
    # click on the chip's body could still be reinterpreted as a plain link.
    assert gate.index("note-attachment") < gate.index('target.closest("a")')


def test_note_refs_are_left_alone_same_tab():
    """note-ref is contenteditable=false and already navigates in the SAME
    tab (see markdown.py's own contenteditable="false" on that one class)
    -- linkUnder, the one gate both the click and auxclick paths ask, must
    not hand it back."""
    assert 'classList.contains("note-ref")' in _function("function linkUnder")


def test_plain_inline_tags_get_no_such_exemption():
    """Unlike note-ref, markdown.py never gives a bare #tag anchor
    contenteditable=false (see its own comment on why), so it is exactly as
    editable as any other link and is treated as one -- nothing in the gate
    singles out .note-inline-tag for exclusion."""
    assert "note-inline-tag" not in _function("function linkUnder")


# ======================================================= bug 2: backdrops


def test_a_shared_backdrop_close_helper_exists():
    assert "function wireBackdropClose" in JS
    body = _function("function wireBackdropClose")
    assert "pointerdown" in body
    assert "downOnBackdrop" in body
    # Both ends of the gesture have to match the backdrop, not just one.
    assert "wasDown && e.target === backdrop" in body


def test_every_overlay_backdrop_uses_the_shared_helper():
    """The four overlays that used to each hand-roll their own
    `if (e.target === backdrop) close()` (or `!== modal` for the note modal)
    all go through one helper now, so a future overlay can't reintroduce the
    bug by copying the old pattern.

    Five call sites, not four, as of the templates library (phase 84):
    buildTemplatesLibrary is a fifth overlay built the same way as the other
    three, and it reuses this helper rather than re-deriving the fix -- the
    count only ever goes up as a new overlay is added correctly, never down.
    """
    # The file viewer moved into the SHARED static/fileview.js in phase 92
    # (the Files page needed the same overlay and does not load notes.js),
    # and its wireBackdropClose call -- plus a copy of the helper, since the
    # two files share no module system -- moved with it. Counted per file so
    # a future overlay in either file still has to go through a helper.
    fileview = (Path(__file__).resolve().parent.parent
                / "app" / "static" / "fileview.js").read_text(encoding="utf-8")
    assert JS.count("wireBackdropClose(") == 5  # 1 definition + 4 call sites
    assert fileview.count("wireBackdropClose(") == 2  # 1 definition + 1 call
    assert "wireBackdropClose(backdrop, closeFileViewer)" in fileview
    assert "wireBackdropClose(backdrop, closeHistoryViewer)" in JS
    assert "wireBackdropClose(backdrop, closeLightbox)" in JS
    assert "wireBackdropClose(backdrop, closeTemplatesLibrary)" in JS
    assert "wireBackdropClose(modal, function ()" in JS


def test_no_overlay_still_closes_on_a_bare_click_target_check():
    """The bug's own shape: `if (e.target === backdrop) close()` (or the
    modal's `!== modal` inversion) wired straight to a "click" listener,
    with nothing tracking where the gesture started."""
    assert "if (e.target === backdrop) close" not in JS
    assert "if (e.target !== modal) return" not in JS


# ===================================================== bug 3: sub-bullets


def test_outdent_item_on_backspace_no_longer_runs_the_browsers_own_outdent():
    # Slice A1: the Backspace ladder is backspaceKey, plain DOM operations all
    # the way down -- no execCommand("outdent") anywhere in the engine.
    body = _function("function backspaceKey")
    assert 'exec("outdent")' not in body
    assert 'exec("outdent")' not in _function("function outdentLi")
    assert "block.remove()" in body     # an empty item is removed, not outdented


def test_remove_empty_list_item_exists_and_handles_both_nesting_shapes():
    body = _function("function isNestedItem")
    # Shape A: render()'s own -- the sublist is a CHILD of the <li>.
    assert 'host.tagName === "LI"' in body
    # Shape B: execCommand's -- the sublist is a SIBLING of the <li>, directly
    # inside the outer list (the normalizer repairs it, but a command that
    # runs first must still read it right).
    assert 'host.tagName === "UL"' in body
    assert 'after = host.tagName === "LI" ? host : list' in _function("function outdentLi")


def test_deleting_an_item_promotes_what_was_nested_under_it():
    """What was nested INSIDE an item that goes away steps up to take its
    place -- an item with a sublist is never silently removed; it is turned
    into a paragraph and its children carry on as a list."""
    body = _function("function liToParagraph")
    assert "rest.push(sub.removeChild(sub.firstChild))" in body
    assert "!ownEndRef(block)" in _function("function backspaceKey")


def test_an_emptied_list_left_by_the_deletion_does_not_linger():
    """A nested sublist orphaned empty in place is not a shape render() or
    the serializer ever produce; a top-level list becomes an empty
    paragraph, the same shape a spent checklist is left in."""
    body = _function("function backspaceKey")
    assert "list.remove()" in body
    assert 'createElement("p")' in _function("function liToParagraph")
    assert "list.remove()" in _function("function liToParagraph")


SERIALIZER = (_ROOT / "app" / "static" / "notes_serialize.js").read_text(encoding="utf-8")


def test_the_serializer_still_needs_no_change_for_this_fix():
    """The Backspace ladder (backspaceKey) only ever produces the two nesting shapes
    serializeList already understood before this phase -- confirming that
    comment is still accurate, not asserting anything new about the
    serializer itself."""
    assert "Two shapes of nesting have to survive" in SERIALIZER


# --------------------------------------------------------------- webkit


pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_a_text_selection_drag_off_the_note_modal_does_not_close_it(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["selectionMadeByDrag"] is True
    assert report["modalStaysOpenAfterDragToBackdrop"] is True
    assert report["modalClosesOnRealBackdropClick"] is True
