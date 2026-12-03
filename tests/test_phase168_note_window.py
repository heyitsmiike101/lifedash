"""Slice 16A (BRIEF_16A_note_window.md): five things the owner said, in his own
words, about the note window's chrome.

1. Side-by-side was "messed up... overlaps the note and itself" with a long
   note and its Linked panel open, and "it actually looks like scrolling
   doesn't work". Root cause: `.note-split-slot` (app.css) is a flex
   container with no `align-items` of its own, which defaults to `stretch`
   -- forcing `.note-modal-panel`'s reported height to the SLOT's own
   height (the viewport's) instead of its real content height, unlike the
   single-note `.note-modal-backdrop` rule this was always meant to mirror
   (that one already says `align-items: flex-start`). Two things read that
   wrong number: collab.js's own cursor-bar clamp (`panelBox.height`, see
   its updated comment there) piled every collaborator's cursor below the
   fold onto the same spot -- overlapping each other AND whatever the
   note's own flow put there, the Linked panel most visibly -- and, in at
   least one real engine, the mismatch between a stretched ancestor box and
   its own overflowing content left mouse-wheel scrolling over that engine's
   own non-fast-scroll region resolving to nothing. `align-items:
   flex-start` on the slot is the fix; real-browser proof is
   tools/webkit/check_note_window.mjs (section 1), covered here by the
   "1 & 2, real browser" tests below.
2. The in-panel context menu (Open on left/right/full) used to fire only
   over the header or the foot (notes.js's own wirePanelContextMenu); moved
   to the whole panel, excluding any contenteditable/input/textarea --
   covered here (real-browser, check_note_window.mjs section 2) and in
   notes.js's own updated comment. Fixing this also surfaced a second,
   pre-existing bug of the same shape CLAUDE.md already documents (a keydown
   handler that consumes a key must run in capture phase AND call
   stopPropagation): the menu's own Escape handler closed the menu but never
   stopped the keypress, which the note modal's own bubble-phase Escape
   listener then used to close the WHOLE note right behind it. Both are one
   fix in notes.js.
3. The backdrop's own top-right x (slice 12G) is gone at the owner's own
   request -- "There is a close button and clicking outside the note closes
   it. That is enough ways to close." Template/CSS/JS assertions below.
4. The full-screen button is gone -- "doesn't really do much... the default
   full screen is fine." Template/CSS/JS assertions below.
5. The toolbar hint line ("type / for blocks - drop files or folders
   anywhere") is gone from the note editor; both tricks it named are
   already in the help drawer (templates/help/_using_notes.html's own
   "Slash menu" and "Attachments" entries). The macro that draws it
   (note_fields.html's `toolbar()`) is SHARED with the post composer, so it
   grew a `hint` parameter (default true, unaffected callers) rather than
   forking the toolbar in two -- only note_editor_modal.html now passes
   `hint=False`.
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
_TEMPLATES = _ROOT / "app" / "templates"
_NOTE_MODAL = (_TEMPLATES / "partials" / "note_editor_modal.html").read_text(encoding="utf-8")
_NOTE_FIELDS = (_TEMPLATES / "partials" / "note_fields.html").read_text(encoding="utf-8")
_USING_NOTES = (_TEMPLATES / "help" / "_using_notes.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_APP_JS = (_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_bytes().decode("utf-8")
_COLLAB_JS = (_ROOT / "app" / "static" / "collab.js").read_text(encoding="utf-8")


def _strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def _strip_js_line_comments(text: str) -> str:
    """Good enough for this file's own purpose: this repo's `//` comments
    never share a line with code that itself contains `//` (a URL, say) in
    the specific functions these tests inspect. Not a general JS parser."""
    return "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("//")
    )


_CSS_NO_COMMENTS = _strip_css_comments(_CSS)
_APP_JS_NO_COMMENTS = _strip_js_line_comments(_APP_JS)
_NOTES_JS_NO_COMMENTS = _strip_js_line_comments(_NOTES_JS)


# ================================================================ 3. the x


def test_the_backdrop_close_button_template_is_gone():
    assert "data-note-modal-backdrop-close" not in _NOTE_MODAL


def test_the_backdrop_close_button_css_is_gone():
    assert "note-modal-backdrop-close" not in _CSS_NO_COMMENTS


def test_the_backdrop_close_button_js_is_gone():
    # Comments (this test module's own, and app.js's remaining "here's what
    # used to live here" note) are allowed to still NAME the removed
    # attribute -- only real code referencing it would be a regression.
    assert "data-note-modal-backdrop-close" not in _APP_JS_NO_COMMENTS


def test_the_other_three_ways_out_remain():
    """Escape, the toolbar Close and a backdrop click are untouched -- only
    the redundant fourth way (the x) was asked to go."""
    assert "data-note-modal-close" in _NOTE_MODAL
    assert "note-toolbar-close" in _NOTE_FIELDS
    assert "note-modal-backdrop" in _NOTE_MODAL


# ======================================================= 4. full screen


def test_the_fullscreen_button_template_is_gone():
    assert "note-modal-expand" not in _NOTE_MODAL
    assert "Toggle full screen" not in _NOTE_MODAL


def test_the_fullscreen_button_css_is_gone():
    # A historical comment (app.css, the auto-margin-on-status story) is
    # still allowed to NAME the old selector; no live rule may use it.
    assert "note-modal-expand" not in _CSS_NO_COMMENTS
    assert "is-fullscreen" not in _CSS_NO_COMMENTS


def test_the_fullscreen_button_js_is_gone():
    assert "note-modal-expand" not in _NOTES_JS
    assert "lifedash_note_fullscreen" not in _NOTES_JS
    # collab.js's own "also here" label used to anchor itself before the
    # expand button, falling back to Close only when expand was hidden (a
    # phone). With expand gone entirely, it anchors on Close alone.
    assert "note-modal-expand" not in _COLLAB_JS


def test_fullscreen_is_not_mentioned_in_help_either():
    assert "full screen" not in _USING_NOTES.lower()
    assert "fullscreen" not in _USING_NOTES.lower()


# ============================================================ 5. the hint


def test_the_editor_no_longer_renders_the_hint(client, session):
    from app.services import notes as notes_svc

    note = notes_svc.create_note(session, body="x", title="Hint line check")
    session.commit()
    try:
        html = client.post(f"/ui/notes/{note.id}/editing", headers={"HX-Request": "true"}).text
        assert "note-toolbar-hint" not in html
        assert "for blocks" not in html
        assert "drop files or folders anywhere" not in html
    finally:
        notes_svc.delete_note(session, note.id)
        session.commit()


def test_the_hint_span_still_exists_as_shared_markup_gated_by_a_parameter():
    """The macro itself keeps the hint (default on) -- the post composer,
    the other caller, must see no behaviour change. Only note_editor_modal's
    own call opts out."""
    assert 'macro toolbar(close=true, hint=true)' in _NOTE_FIELDS
    assert "note-toolbar-hint" in _NOTE_FIELDS
    assert "fields.toolbar(hint=False)" in _NOTE_MODAL


def test_help_documents_both_tricks_the_hint_used_to_name():
    lower = _USING_NOTES.lower()
    assert "slash menu" in lower or "<kbd>/</kbd>" in _USING_NOTES
    assert "drop" in lower and ("attachment" in lower or "folder" in lower)


# ===================================================== 1 & 2, real browser
#
# TestClient cannot lay out CSS or fire a real wheel/right-click; both need
# an actual engine. check_note_window.mjs does both in one script (see its
# own top comment for the full story); this module owns the assertions.

_CHECK = _ROOT / "tools" / "webkit" / "check_note_window.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def report(live_app: str):  # noqa: F811
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_each_split_pane_scrolls_independently_in_a_real_browser(report):
    assert report["rightPaneScrolledOnItsOwnWheel"] is True, report
    assert report["leftPaneUnaffectedByRightScroll"] is True, report
    assert report["rightPaneUnaffectedByLeftScroll"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_the_linked_panel_never_overlaps_the_other_pane_or_its_own_body(report):
    assert report["linkedPanelNeverOverlapsOtherPane"] is True, report
    assert report["linkedPanelNeverOverlapsOwnBody"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_a_long_note_panel_grows_past_the_viewport_instead_of_being_clamped(report):
    """The mechanical proof of the fix: before it, `.note-modal-panel`'s own
    height was stretched to the SLOT's (the viewport's), no matter how long
    the note actually was."""
    assert report["longNotePanelIsTallerThanViewport"] is True, report


@pytest.mark.skipif(not _webkit_available, reason="webkit harness not installed")
def test_right_click_opens_the_panel_menu_everywhere_except_a_text_box(report):
    assert report["rightClickTitleAreaOpensMenu"] is True, report
    assert report["rightClickFooterOpensMenu"] is True, report
    assert report["rightClickTagStripOpensMenu"] is True, report
    assert report["rightClickLinkedHeaderOpensMenu"] is True, report
    assert report["rightClickTitleInputDoesNotOpenMenu"] is True, report
    assert report["rightClickBodyTextDoesNotOpenMenu"] is True, report
    assert report["rightClickLinkedSearchBoxDoesNotOpenMenu"] is True, report
