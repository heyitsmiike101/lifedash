"""Eight things wrong with writing a note, from the wall itself.

Most of them are behaviours of a contenteditable, which no test here can press
a key against. What each of these pins is the thing that made the behaviour
wrong -- the branch that threw a title away, the attribute that put sixteen
buttons between the title and the note, the rule that kept a placeholder under
the caret -- so a later edit cannot quietly restore it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import notes as notes_svc

CSS = Path("app/static/app.css").read_text()
# Comments here explain which selectors were REMOVED and why, so a test that
# greps the raw file finds the very rule it is checking is gone.
import re as _re

CSS_RULES = _re.sub(r"/\*.*?\*/", "", CSS, flags=_re.S)
JS = Path("app/static/notes.js").read_text()
FIELDS = Path("app/templates/partials/note_fields.html").read_text()


# ------------------------------------------------------- a title is a note


def test_a_title_on_its_own_saves(client, session):
    """Typing a title and pressing Enter used to hand back an empty composer:
    Enter submits the form, and the route dropped anything with no body. A
    title is a note whose body has not been written yet."""
    r = client.post("/ui/notes", data={"title": "Groceries", "body": ""})
    assert r.status_code == 200

    notes = client.get("/api/v1/notes?q=Groceries").json()
    assert len(notes) == 1
    assert notes[0]["title"] == "Groceries"
    assert notes[0]["body"] == ""


def test_a_title_only_note_shows_its_title_on_the_wall(client, session):
    """It would otherwise save as a blank tile -- present in the database and
    invisible on the page, which reads exactly like the bug being fixed."""
    client.post("/ui/notes", data={"title": "Call the plumber", "body": ""})
    assert "Call the plumber" in client.get("/notes").text


def test_a_completely_empty_composer_still_saves_nothing(client, session):
    """The original rule was right, just too broad. Hitting save on an empty
    composer is a slip."""
    before = len(client.get("/api/v1/notes").json())
    client.post("/ui/notes", data={"title": "", "body": "   "})
    assert len(client.get("/api/v1/notes").json()) == before


def test_a_title_of_only_spaces_is_not_a_note(client, session):
    before = len(client.get("/api/v1/notes").json())
    client.post("/ui/notes", data={"title": "   ", "body": ""})
    assert len(client.get("/api/v1/notes").json()) == before


# ------------------------------------------------------------- tab order


def test_no_toolbar_button_is_a_tab_stop():
    """Tab out of the title walked all sixteen formatting buttons before
    reaching the note. Every one of them is reachable by mouse, by "/" and --
    for bold and italic -- by its own shortcut, so none needs to be in the tab
    order between the title and the thing being written."""
    import re

    buttons = re.findall(r"<button\b[^>]*>", FIELDS, re.S)
    assert len(buttons) >= 15
    missing = [b for b in buttons if 'tabindex="-1"' not in b]
    assert missing == [], missing


def test_the_writing_surface_is_an_explicit_tab_stop(client, session):
    """Taking the toolbar out of the tab order only helps if Tab then lands in
    the note. A contenteditable reports tabIndex -1 and browsers have never
    agreed on whether it belongs in sequential navigation, so it says so.

    Checked against the modal only -- the composer this used to also check
    on the bare wall is gone as of phase 85, and the modal is now the one
    place this surface exists at all."""
    note = notes_svc.create_note(session, body="x")
    session.commit()
    modal = client.post(f"/ui/notes/{note.id}/editing").text
    surface = modal[modal.index("note-modal-body") :][:400]
    assert 'tabindex="0"' in surface


def test_the_block_menu_is_still_advertised():
    """It is what keeps every block command reachable from the keyboard once
    the buttons leave the tab order."""
    assert "for blocks" in FIELDS


# --------------------------------------------------------------- the caret


def test_typing_is_pushed_past_the_checkbox():
    assert "keepCaretPastCheckbox" in JS


def test_the_caret_guard_only_fires_in_front_of_the_box():
    """Moving the caret on any other keystroke would yank it to the start of
    the line mid-sentence. It only acts when the selection is a child position
    of the <li> at or before the checkbox's own index."""
    guard = JS[JS.index("function keepCaretPastCheckbox") :]
    guard = guard[: guard.index("\n  }")]
    assert "range.startContainer !== li" in guard
    assert "range.startOffset > boxIndex" in guard


# ------------------------------------------------------ enter on a phone


def test_enter_is_handled_as_an_intent_not_a_keycode():
    """iOS Safari reports software-keyboard presses as keyCode 229 with key
    "Unidentified", so `e.key === "Enter"` is never true there and a checklist
    stopped having checkboxes after the first line. beforeinput describes what
    is about to happen instead of which key said so."""
    assert 'e.inputType === "insertParagraph"' in JS


def test_enter_is_not_also_still_handled_on_keydown():
    """Both would run and one Enter would make two checkboxes."""
    keydown = JS[JS.index('el.addEventListener("keydown"') :]
    keydown = keydown[: keydown.index("\n    });")]
    assert "continueTask" not in keydown


# ------------------------------------------------------- the mobile jump


def test_an_autosave_does_not_rebuild_the_wall():
    """Replacing every tile underneath an open note is what threw the screen
    back to the top on a phone each time typing paused."""
    flush = JS[JS.index("    function flush()") :]
    flush = flush[: flush.index("\n    function schedule()")]
    assert "pendingWall = html" in flush
    assert "wall.outerHTML" not in flush


def test_the_wall_is_refreshed_when_the_note_closes():
    """Held, not dropped -- the tile still has to show the edit that was just
    made, and it has to wait for the last write to land first.

    Phase 86 (split view) is why leave() no longer calls closeModal(modal)
    directly: a split panel closes into its OWN slot, not the whole shared
    backdrop, so "how this panel actually goes away" became opts.closePanel()
    -- a callback the caller (wireModal, or split's mountSplitPanel) supplies.
    wireModal's own callback still is closeModal, just one level removed;
    see attachFullChrome."""
    assert "function applyPendingWall" in JS
    leave = JS[JS.index("    function leave()") :]
    leave = leave[: leave.index("\n    }")]
    assert "opts.closePanel()" in leave
    assert "Promise.resolve(inFlight)" in leave
    assert "closeModal(modal, panel)" in JS, "wireModal's/movePanelToFull's shared chrome still uses it"


def test_every_exit_refreshes_the_wall():
    """Four ways out now -- the close button, the backdrop, Escape, and the
    note's own delete. Any one of them forgetting the refresh leaves a stale
    tile behind, so the invariant is asserted rather than the count: exactly
    one place closes the modal, and it is inside leave()."""
    # The trailing semicolon is what makes this the CALL rather than the
    # declaration a line above it. Exactly one place still calls closeModal
    # for a full-note backdrop (attachFullChrome, shared by wireModal and
    # split's own movePanelToFull) -- split panels never call it at all,
    # they only ever clear their own slot (see closeSplitPanel).
    assert JS.count("closeModal(modal, panel);") == 1
    leave = JS[JS.index("    function leave()") :]
    assert "opts.closePanel();" in leave[: leave.index("\n    }")]
    assert JS.count("leave();") >= 4


# ------------------------------------------------- mobile indent controls


def test_indent_and_outdent_are_available_as_buttons():
    """A phone keyboard has no Tab key, which made a sub-bullet unreachable on
    the device most notes are written on."""
    assert 'data-md="indent"' in FIELDS
    assert 'data-md="outdent"' in FIELDS
    assert "indent: function (ed) { indentBlock(ed.el); }" in JS
    assert "outdent: function (ed) { outdentBlock(ed.el); }" in JS


def test_the_indent_buttons_are_mobile_only():
    """On a desktop they are two redundant buttons -- Tab already does it."""
    assert ".note-toolbar-mobile { display: none; }" in CSS
    mobile = CSS[CSS.index("@media (max-width: 640px)") :]
    assert "button.note-toolbar-mobile" in mobile


# --------------------------------------------------------------- the door


def test_the_way_out_is_called_close_and_is_last_in_the_header(client, session):
    note = notes_svc.create_note(session, body="a note")
    session.commit()
    html = client.post(f"/ui/notes/{note.id}/editing").text

    assert ">Close</button>" in html
    # Slice 17A: the standalone header is gone -- Close now lives on the
    # title row (.note-modal-titlebar) beside the "..." menu that holds
    # History. Close is still the last way out on that row.
    row = html[html.index('class="note-modal-titlebar"'): html.index("data-note-modal-body")]
    assert row.rindex("note-modal-close") > row.rindex("note-modal-history")


def test_the_close_button_is_pushed_right_without_help_from_its_neighbour():
    """It used to claim the right edge with its own auto margin, cancelled by
    `.note-modal-expand + .note-modal-close`. On a phone the expand control is
    display:none -- but a hidden element is still a sibling, so that rule kept
    matching and Close was stranded mid-header, at the one width where it is
    the only way out. Measured at 375px: left 62, right 138, in a 375 panel.

    Slice 17A removed the header (and its two-auto-margin balancing act)
    entirely: Close now sits at the end of .note-modal-titlebar's plain flex
    row, pushed there because the title input ahead of it is the one item
    built to grow (flex: 1 1 auto) -- nothing about Close being reachable
    depends on what else in the row is or isn't rendered."""
    assert ".note-modal-expand + .note-modal-close" not in CSS_RULES
    titlebar = CSS_RULES[CSS_RULES.index(".note-modal-titlebar {") :][:200]
    assert "display: flex" in titlebar
    title_rule = CSS_RULES[CSS_RULES.index("\n.note-modal-title {") :][:200]
    assert "flex: 1 1 auto" in title_rule
    assert "margin-left: auto" not in CSS_RULES[CSS_RULES.index(".note-modal-close {") :][:80]


# ------------------------------------------------ the context menu artifact


def test_the_context_menu_actually_disappears():
    """`display: flex` on .ctx-menu beats the UA stylesheet's [hidden], so
    closing it emptied the menu and left the box -- a 170px bordered rectangle
    with a shadow, floating where the menu had been. Same collision as the
    stray line across the bottom of the file list."""
    assert ".ctx-menu[hidden] { display: none; }" in CSS_RULES


def test_right_clicking_a_folders_empty_space_offers_making_something():
    files_js = Path("app/static/files.js").read_text()
    assert "openFolderMenu" in files_js
    assert '"New folder…"' in files_js
    assert '"New text file…"' in files_js


def test_the_folder_menu_acts_on_the_column_that_was_clicked():
    """Three columns are on screen at once, and the one right-clicked is often
    not the active one -- creating in the active folder instead would put the
    new thing somewhere the click never pointed at."""
    files_js = Path("app/static/files.js").read_text()
    assert "column.dataset.columnPath" in files_js
