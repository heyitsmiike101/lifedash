"""Four things that moved when they should have held still.

All four are behaviours of a pointer against a live DOM -- a header reflowing
mid-keystroke, a caret jumping to a box further down the panel, a wheel that
kept going past the end of a note. No test here can press a key. What each one
pins is the rule or the branch that made the movement possible, so a later edit
cannot quietly put it back.
"""

from __future__ import annotations

import re
from pathlib import Path

CSS = Path("app/static/app.css").read_text()
# The comments in app.css explain which rules were removed and why, so a test
# that greps the raw file would find the very thing it is checking is gone.
CSS_RULES = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
JS = Path("app/static/notes.js").read_text(encoding="utf-8")
JS_CODE = re.sub(r"^\s*//.*$", "", JS, flags=re.M)
NOTES_BODY = Path("app/templates/partials/notes_body.html").read_text()
# The column picker moved up into the page header beside the search (owner
# request, 2026-08-24) -- it is a per-device viewing preference, not wall
# content, so it left the fragment every write re-renders. The picker
# assertions below read the header's template now.
SECTION_NOTES = Path("app/templates/section_notes.html").read_text()


# ------------------------------------------- the header holds the dots still


def test_the_save_status_no_longer_needs_a_fixed_slot():
    """"Editing…", "Saving…", "Saved" used to be three widths in one span, in
    a header laid out with two auto margins, so every change was split
    between them and slid the colour dots sideways under the pointer.

    Slice 17A removed that header entirely -- the status line is now the
    first, read-only line of the note's own "..." menu (a vertical list),
    with nothing beside it left to shove. The fixed-width reservation this
    used to require is gone along with the layout problem it worked around."""
    rule = re.search(r"\.note-modal-status\s*\{([^}]*)\}", CSS_RULES)
    assert rule, ".note-modal-status has no rule of its own"
    body = rule.group(1)
    assert "min-width" not in body


def test_the_status_line_names_the_note_and_says_when_it_last_saved():
    """Slice 17A's own wording, set via notes.js's setStatus()/paintEdited()
    rather than a bare status.textContent literal -- "#47 · edited ..." while
    idle, "#47 · saving…" while a save is pending (collapsing what used to be
    two separate words, "Editing…" and "Saving…", into the one the brief
    actually asked for)."""
    assert 'function setStatus(text) {' in JS
    assert '"#" + noteId + " · " + text' in JS
    assert 'setStatus("saving…")' in JS
    assert "function paintEdited(iso)" in JS
    assert 'setStatus("edited " + formatAgo(iso))' in JS


# ---------------------------------------------- removing a tag stays put


def test_removing_a_tag_does_not_move_the_caret():
    """The chip handler used to focus the entry box below it, which scrolls it
    into view -- so taking two tags off in a row meant chasing the chips back up
    the panel between clicks."""
    handler = re.search(
        r'chip\.addEventListener\("click",\s*function\s*\(\)\s*\{(.*?)\}\);',
        JS_CODE,
        flags=re.S,
    )
    assert handler, "the tag chip click handler moved -- re-point this test"
    assert "focus" not in handler.group(1)


def test_adding_a_tag_from_a_suggestion_no_longer_focuses():
    """Reversed in phase 65: focusing entry right after the click is what
    popped the browser's datalist dropdown open over the chip you just
    clicked. See the comment on the box click handler in notes.js."""
    assert JS_CODE.count("entry.focus();") == 0


# ------------------------------------------------------------- columns


def test_the_picker_offers_one_two_and_four():
    cols = re.findall(r'data-note-cols="(\d)"', SECTION_NOTES)
    assert cols == ["1", "2", "4"]
    # ...and the wall fragment no longer carries a second copy.
    assert 'data-note-cols' not in NOTES_BODY


def test_there_is_no_auto_and_no_three():
    """Auto was the default AND a button, so the picker had two ways to say the
    same thing and no way to tell which one you were on."""
    assert 'data-note-cols="0"' not in SECTION_NOTES
    assert 'data-note-cols="3"' not in SECTION_NOTES
    assert ">Auto<" not in NOTES_BODY


def test_four_is_the_default():
    assert "var DEFAULT_COLS = 4;" in JS_CODE
    assert "var CHOICES = [1, 2, 4];" in JS_CODE


def test_a_stale_cookie_reads_as_the_default():
    """A device left on "Auto" (0) or on a 3 from an older build would otherwise
    stay on a setting the picker can no longer show or change."""
    fn = re.search(
        r"function preferredColumns\(\)\s*\{(.*?)\n  \}", JS_CODE, flags=re.S
    )
    assert fn
    assert "DEFAULT_COLS" in fn.group(1)
    assert "CHOICES.indexOf" in fn.group(1)


def test_the_width_still_wins_over_the_choice():
    """Four columns on a phone is four slivers. The preference is a ceiling."""
    fn = re.search(r"function columnCount\(width\)\s*\{(.*?)\n  \}", JS_CODE, flags=re.S)
    assert fn
    assert "Math.min(preferredColumns(), fits)" in fn.group(1)


# --------------------------------------------- the page underneath holds still


def test_scrolling_stops_at_the_backdrop():
    rule = re.search(r"\.note-modal-backdrop\s*\{([^}]*)\}", CSS_RULES)
    assert rule
    assert "overscroll-behavior: contain" in rule.group(1)


def test_the_body_is_not_contained():
    """Containing the writing surface too would strand the tag field and Delete
    below it, for anyone scrolling with the pointer over the note."""
    rule = re.search(r"\n\.note-modal-body\s*\{([^}]*)\}", CSS_RULES)
    assert rule
    assert "overscroll-behavior" not in rule.group(1)


def test_the_page_is_frozen_at_every_width():
    """The lock used to be phone-only. A desktop note is a box over a page, but
    the page underneath is still a page."""
    fn = re.search(r"function lockPage\(\)\s*\{(.*?)\n  \}", JS_CODE, flags=re.S)
    assert fn
    assert "onPhone" not in fn.group(1)
    assert 'document.body.style.position = "fixed"' in fn.group(1)


def test_the_scrollbar_width_is_handed_back():
    """Fixing the body takes the document scrollbar with it, and the page
    spreads into the width it was using -- the note jumps sideways as it
    opens."""
    fn = re.search(r"function lockPage\(\)\s*\{(.*?)\n  \}", JS_CODE, flags=re.S)
    assert fn
    assert "clientWidth" in fn.group(1)
    assert "paddingRight" in fn.group(1)

    out = re.search(r"function unlockPage\(\)\s*\{(.*?)\n  \}", JS_CODE, flags=re.S)
    assert out
    assert 'paddingRight = ""' in out.group(1)
