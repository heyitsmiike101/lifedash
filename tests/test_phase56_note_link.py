"""The note-number chip copies the note's link; "/" jumps to search.

Two small reflexes, landing together because they share the same nerve: the
wall is full of controls that must NOT accidentally open or navigate a note,
and the editor's own slash-command menu is exactly why the search shortcut
has to be careful about where it fires.

#47 was always the note's id, shown and nothing more. It is a `<button>` as
of this phase because an id nobody can act on is trivia -- "/notes?note=47"
is a real deep link back to this exact note, and clicking the number now
copies it, with a `.is-copied` flash for feedback that does not depend on a
clipboard permission prompt nobody will see on a plain-HTTP LAN dashboard.
See test_phase52_note_id.py for the assertions this evolution updated, with
comments on what changed and why.

"/" is the same reflex GitHub, Slack, and most other search-first apps give
you; this dashboard picks it up the same way, guarded off everywhere "/" is
a character being typed rather than a shortcut being invoked.

Most of the shape here is a source assertion -- the DOM and the wiring can be
read straight out of the files -- but "does the chip actually leave the note
closed", "does the clipboard call actually fire", and "does '/' actually
leave the editor's own slash menu alone" are questions only a real browser
answers, hence check_search.mjs and the WebKit wrapper at the bottom.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_search.mjs"
_TILE = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text()
_MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text()
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_APP_JS = (_ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text()

# Everything below the flash helper is this phase's IIFE, and it is the last
# thing in the file -- so slicing from here to EOF scopes every assertion to
# code this phase actually added, the same way _region() in
# test_phase45_tags.py scopes a brace-matched function. A plain slice is
# enough here because there is nothing after it to accidentally include.
_LINK_JS = _NOTES_JS[_NOTES_JS.index("var timers = new WeakMap();"):]

# Same idea in app.js: this phase's IIFE is the last thing in the file.
_SLASH_JS = _APP_JS[_APP_JS.index('if (e.key !== "/") return;'):]


# ------------------------------------------------------------- the templates


def test_the_tile_chip_is_a_copy_button():
    assert '<button type="button" class="note-id" data-note-link="{{ note.id }}"' in _TILE
    assert 'aria-label="Copy a link to note {{ note.id }}"' in _TILE


def test_the_modal_chip_is_a_copy_button():
    # Slice 17A: also a menuitem now, living in the note's own "..." menu
    # rather than standing alone in a header -- notes-menu-item/role/tabindex
    # are new, and so is the visible label (see the two tests below).
    assert 'class="note-id note-modal-id notes-menu-item"' in _MODAL
    assert 'data-note-link="{{ note.id }}" role="menuitem" tabindex="-1"' in _MODAL
    assert 'aria-label="Copy a link to note {{ note.id }}"' in _MODAL


def test_the_tile_chip_still_carries_no_visible_label():
    """No visible label survives the tile's own button, same as the span it
    replaced -- the aria-label speaks for it, and the number is the only
    text a sighted reader sees."""
    start = _TILE.index("data-note-link")
    open_end = _TILE.index(">", start) + 1
    close = _TILE.index("</button>", open_end)
    assert _TILE[open_end:close] == "#{{ note.id }}"


def test_the_modal_chip_reads_copy_link_not_a_bare_number():
    """Slice 17A: the note's own number already has a line to itself just
    above this button (the menu's read-only "#N * edited ..." header), so a
    second bare "#47" right under it read as a duplicate of that rather than
    as a control -- the owner's own screenshot review caught it. "Copy link"
    names the action instead; flash()'s own revert (notes.js) was taught to
    restore whichever label a chip actually had rather than a hardcoded
    "#N", so this keeps saying "Copy link" after the "copied" flash too."""
    start = _MODAL.index("data-note-link")
    open_end = _MODAL.index(">", start) + 1
    close = _MODAL.index("</button>", open_end)
    assert _MODAL[open_end:close] == "Copy link"


def test_the_shared_flash_handler_restores_the_original_label_not_a_bare_number():
    """The tile's chip and the note menu's Copy link item share one
    [data-note-link] click handler (notes.js) -- it used to hardcode the
    revert as "#" + the id, which was correct for the tile (and the old
    header) but would have clobbered "Copy link" back into "#47" after
    every copy. It now captures each chip's own original text before
    flashing "copied" and restores THAT."""
    start = _NOTES_JS.index("var timers = new WeakMap();")
    region = _NOTES_JS[start : _NOTES_JS.index('document.addEventListener("click"', start)]
    assert "originals.set(chip, chip.textContent)" in region
    assert 'originals.get(chip) || ("#" + chip.dataset.noteLink)' in region


# ------------------------------------------------------------------ notes.js


def test_it_stops_the_click_before_copying():
    """preventDefault and stopPropagation have to happen before the copy
    attempt, not after -- a copy that fails (clipboard missing) must not
    leave the click free to fall through to whatever else is listening."""
    prevent = _LINK_JS.index("e.preventDefault();")
    stop = _LINK_JS.index("e.stopPropagation();")
    clipboard = _LINK_JS.index("navigator.clipboard.writeText")
    assert prevent < stop < clipboard


def test_it_copies_on_plain_http_without_a_dialog():
    """The ladder from bookmarks.js, and the middle rung is the load-bearing
    one: the async clipboard API needs a secure context, this dashboard is
    plain HTTP forever, so execCommand("copy") through an off-screen textarea
    is the path that actually runs in production. The first build of this
    skipped that rung and fell straight to window.prompt -- which the webkit
    check could not catch, because 127.0.0.1 IS a secure context and the
    stubbed clipboard path ran there; on the LAN address every click would
    have thrown a blocking dialog. notes.js also has a standing rule against
    prompt (test_the_link_button_asks_in_the_page_not_a_popup), which is what
    actually caught it."""
    # Comments stripped before the ban is checked: the comment explaining why
    # there is no prompt necessarily contains the word, and a test failing on
    # its own documentation is a trap this suite has stepped in before (see
    # tests/test_phase49_paste.py::_uncommented, which this borrows).
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _LINK_JS, flags=re.S)
    assert "navigator.clipboard && window.isSecureContext" in code
    assert 'document.execCommand("copy")' in code
    assert "window.prompt" not in code
    # Total failure surfaces in the app's own toast, not a browser dialog.
    assert "lifedash.toast" in code


def test_it_clears_its_own_flash_timer():
    """One timer per chip (a WeakMap, not a shared variable), and the
    previous one is cleared before a new flash starts -- otherwise a second
    click before the first flash reverts could stack two timeouts that race
    to decide what text the chip is left showing."""
    assert "new WeakMap()" in _LINK_JS
    assert "window.clearTimeout(prev)" in _LINK_JS
    # Slice 17A: captured from the chip's OWN text now (a second WeakMap,
    # "originals" -- see test_the_shared_flash_handler_restores_the_
    # original_label_not_a_bare_number above), because that text is no
    # longer always "#N" -- the note menu's own Copy link item reads
    # something else entirely. "#" + the id survives only as the fallback
    # for a chip flash() has never captured an original for.
    assert '"#" + chip.dataset.noteLink' in _LINK_JS


# -------------------------------------------------------------------- app.js


def test_slash_guards_every_place_its_a_character():
    assert 'tag === "INPUT"' in _SLASH_JS
    assert 'tag === "TEXTAREA"' in _SLASH_JS
    assert 'tag === "SELECT"' in _SLASH_JS
    assert "target.isContentEditable" in _SLASH_JS
    assert "e.ctrlKey" in _SLASH_JS and "e.metaKey" in _SLASH_JS and "e.altKey" in _SLASH_JS


def test_slash_backs_off_while_a_note_is_open():
    """Same firstElementChild check notes_sync.js's busy() uses to know a
    note is open -- #note-modal is only ever filled while one is."""
    assert 'getElementById("note-modal")' in _SLASH_JS
    assert "modal.firstElementChild" in _SLASH_JS


def test_slash_prefers_the_home_search_box():
    home = _SLASH_JS.index(".home-search input")
    named = _SLASH_JS.index('input[name="q"]')
    assert home < named


# ------------------------------------------------------------------- app.css


def test_the_chip_looks_clickable_and_flashes():
    rule = re.search(r"\.note-id\s*\{([^}]*)\}", _CSS)
    assert rule and "cursor: pointer" in rule.group(1)
    flash = re.search(r"\.note-id\.is-copied\s*\{([^}]*)\}", _CSS)
    assert flash and "var(--deal)" in flash.group(1)


# ---------------------------------------------------------------- real WebKit


@pytest.mark.skipif(
    not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)
def test_the_chip_copies_without_opening_and_slash_finds_search(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # Clicking the tile's chip: a flash, a copied link, and the note stays
    # closed.
    assert report["chipFlashedToCopied"] is True
    assert report["chipDidNotOpenModal"] is True
    assert report["copiedLink1"].endswith(f"/notes?note={report['noteId']}")

    # Clicking the modal header's chip: the note it belongs to stays open,
    # and the same link is copied again.
    assert report["chipFlashedToCopiedInModal"] is True
    assert report["modalStaysOpenAfterChipClick"] is True
    assert report["copiedLink2"].endswith(f"/notes?note={report['noteId']}")

    # The homepage: "/" focuses .home-search, and the slash itself never
    # lands in the box once focus gets there.
    assert report["homeSlashFocusesSearch"] is True
    assert report["homeSearchValueAfterTyping"] == "zzz"

    # Notes: "/" focuses the page's own search box ...
    assert report["notesSlashFocusesSearch"] is True
    # ... but typed inside an open note's editor, it stays there -- that
    # keystroke is the editor's own slash-command menu's to answer, not this
    # shortcut's. (Checked against the composer until phase 85 removed it;
    # the modal is the only editing surface left to check this against.)
    assert report["editorSlashKeepsFocus"] is True

    # Phase 83: typing in the search box filters the wall on its own, no
    # Enter needed, and the box survives the swap with focus and its typed
    # value intact -- proof the box lives outside #notes-wall rather than
    # being replaced along with it.
    assert report["liveSearchFilteredWithoutEnter"] is True
    assert report["searchBoxKeptFocusAfterSwap"] is True
    assert report["searchBoxKeptTypedValue"] == "zzzwebkitneedle"
