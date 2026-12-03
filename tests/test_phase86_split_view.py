"""Split view: two notes open side by side.

The owner's own request, verbatim (see the bug note this closes):

    "There should be a right click option for all notes on the notes page.
    There should be open on the left side, and open on the right side. When
    using this view, the only way to close a note should be use the close
    button. Right click in a note should also have the options to open
    left, right, full. (Full would close another note). The right click
    options do not need to exist in mobile."

No server or template changes were needed for this: /ui/notes/{id}/editing
already returns a self-contained `.note-modal-panel` (note_editor_modal.html
is untouched), and the client already fetches that same endpoint for the
ordinary full-open path. Split view is client state only -- a shared
backdrop with two slots, built and torn down entirely in notes.js.

Getting there required de-singleton-izing wireModal, which used to assume
there was ever only one `.note-modal-panel` on screen in three separate
ways:

1. Every element lookup inside it (title, body, tags, colour picker,
   reminder, history/duplicate/template/delete buttons, ...) queried
   `modal.querySelector(...)` -- fine when modal and panel were a 1:1 pair,
   wrong the instant one backdrop could hold two panels, because it would
   always find the FIRST match regardless of which panel was being wired.
   Fixed by pulling all of that into a new `wirePanel(panel, opts)` that
   only ever queries `panel.querySelector(...)`, and having wireModal call
   it once per panel.
2. The page lock (lockPage/unlockPage), the phone-keyboard viewport fit,
   the backdrop click and Escape are genuinely modal-wide -- there is one
   page to lock no matter how many panels are open. Those stayed OUT of
   wirePanel entirely and now live in `attachFullChrome`, called once per
   BACKDROP (by wireModal, and by movePanelToFull when a split panel is
   promoted back to being the only note on screen) rather than once per
   panel.
3. `leave()` used to call `closeModal(modal)` directly -- correct for a
   full modal, wrong for a split panel, which must only ever clear its OWN
   slot and leave its sibling alone. `opts.closePanel()` is that seam: a
   plain object the caller (wireModal, or split's mountSplitPanel/
   movePanelTo) mutates directly, read at call time inside leave()/
   reopen() rather than captured once -- which is also what lets a panel
   move between full and split without ever being re-wired, just
   repointed.

The one thing this file does NOT prove end-to-end -- two real editors
actually rendering side by side, typing into both, autosave surviving a
reload, Escape/backdrop truly doing nothing -- only a real browser can, in
tools/webkit/check_split.mjs.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_CHECK = _ROOT / "tools" / "webkit" / "check_split.mjs"
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_MODAL_HTML = (
    _ROOT / "app" / "templates" / "partials" / "note_editor_modal.html"
).read_text(encoding="utf-8")


def _region(name: str) -> str:
    """The text of one function in notes.js, brace-matched from its opening
    `{` -- same helper as test_phase45/46's own, reused here rather than
    reinvented, so an assertion about one function cannot be satisfied by an
    identical line sitting somewhere else in a 5000-line file."""
    start = _NOTES_JS.index(name)
    depth, i, started = 0, start, False
    while i < len(_NOTES_JS):
        if _NOTES_JS[i] == "{":
            depth += 1
            started = True
        elif _NOTES_JS[i] == "}":
            depth -= 1
            if started and depth == 0:
                return _NOTES_JS[start : i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces after {name}")


# ======================================================== no server changes


def test_the_editor_modal_partial_is_untouched_by_split_view():
    """Split view is client state only: the server keeps answering
    /ui/notes/{id}/editing with exactly the same self-contained panel it
    always has, for both the ordinary open and a split one."""
    assert "note-split" not in _MODAL_HTML
    assert 'data-note-panel' in _MODAL_HTML


# ============================================================ the wall menu


def test_wall_has_a_contextmenu_handler_for_note_tiles():
    assert 'document.addEventListener("contextmenu", function (e) {' in _NOTES_JS
    assert '.closest(".note-tile")' in _NOTES_JS


def test_the_wall_menu_offers_open_left_and_right():
    assert '"Open on left"' in _NOTES_JS
    assert '"Open on right"' in _NOTES_JS
    assert "window.lifedashNotes.openSplit(noteId, \"left\")" in _NOTES_JS
    assert "window.lifedashNotes.openSplit(noteId, \"right\")" in _NOTES_JS


def test_the_wall_menu_is_gated_on_the_phone_breakpoint():
    """Desktop only -- the owner's own spec says the menu "does not need to
    exist in mobile", and split's CSS never applies below the phone
    breakpoint either (see the app.css assertion further down)."""
    assert "if (onPhone()) return;" in _NOTES_JS
    # notes.js's PHONE query, shared rather than a second hard-coded literal.
    assert "window.lifedashNotes.onPhone" in _NOTES_JS
    assert "onPhone: onPhone," in _NOTES_JS


# ===================================================== the in-panel menu


def test_panel_chrome_has_its_own_contextmenu_wired_once_per_panel():
    """Slice 16A (BRIEF item 2) moved this from just the header/foot to the
    whole panel -- the owner's own ask, "anywhere except in the text boxes"."""
    region = _region("function wirePanelContextMenu(panel)")
    assert "onPhone()" in region
    assert '.note-modal-head, .note-modal-foot' not in region
    # The editable body, any input/textarea (title, tags, the Linked panel's
    # own search box) keep their own right-click menus (attachments, tables,
    # links, spell-check, paste); this one explicitly steps aside for them.
    assert 'contenteditable="true"' in region
    assert "input, textarea" in region


def test_the_panel_menu_offers_left_right_and_full():
    region = _region("function openPanelPositionMenu(panel, x, y)")
    assert '"Open on left"' in region
    assert '"Open on right"' in region
    assert '"Open full"' in region
    assert "movePanelTo(panel, api, \"left\")" in region
    assert "movePanelTo(panel, api, \"right\")" in region
    assert "movePanelToFull(panel, api)" in region


def test_wire_panel_wires_the_context_menu_exactly_once_per_panel():
    """Bound inside wirePanel itself, which every panel -- full or split --
    is wired through exactly once (see wireModal and mountSplitPanel); a
    full<->split conversion moves the DOM node rather than re-wiring it, so
    this listener is never attached twice."""
    body = _region("function wirePanel(panel, opts)")
    assert "wirePanelContextMenu(panel);" in body
    assert _NOTES_JS.count("wirePanelContextMenu(panel);") == 1


# ==================================================== the close rule itself


def test_split_backdrop_wires_neither_escape_nor_a_backdrop_click():
    """"The only way to close a note should be the close button": while
    split is active, nothing catches Escape or a click on the backdrop, so
    both simply do nothing. buildSplitBackdrop is the one place a split
    backdrop is ever built, and this asserts it stays that way -- no
    wireBackdropClose call and no document keydown listener anywhere in its
    body."""
    region = _region("function buildSplitBackdrop()")
    assert "wireBackdropClose(" not in region
    assert 'addEventListener("keydown"' not in region
    assert 'data-split-modal' in region


def test_only_a_panels_own_close_button_or_movement_ever_clears_a_split_slot():
    """closeSplitPanel -- the function that actually removes a panel from
    its slot -- is reached from opts.closePanel(), which leave() calls, and
    leave() is only ever run by a panel's OWN Close button (wirePanel), by
    "Open full" closing its sibling on purpose (closeOtherSplitSide), or by
    a wall/panel menu bumping whatever already sat on the target side
    (movePanelTo, openInSplit). None of those is a bare backdrop click or a
    bare Escape -- see the previous test for why neither exists at all
    while split is active."""
    assert "function closeSplitPanel(side)" in _NOTES_JS
    region = _region("function closeSplitPanel(side)")
    assert "splitState[side] = null" in region
    assert "teardownSplitBackdrop()" in region


def test_full_open_keeps_backdrop_and_escape_close_unchanged():
    """The full-open path (plain click, /notes?note= deep link) is
    unaffected -- attachFullChrome still wires exactly what wireModal always
    wired: a backdrop click and an Escape that both close via requestClose()."""
    region = _region("function attachFullChrome(modal, panel, api)")
    assert "wireBackdropClose(modal, function ()" in region
    assert "function onEscape(e)" in region
    assert "api.requestClose();" in region  # which ends in leave()


# ================================================== per-panel, not singleton


def test_wire_panel_never_queries_the_shared_modal():
    """The core de-singleton-ization: every element a note's own chrome
    needs (title, body, tags, colour picker, reminder, the history/
    duplicate/template/delete/close buttons, the file input) is looked up
    on the PANEL now, never on `modal` -- a shared split backdrop holding
    two panels made `modal.querySelector(...)` always find the wrong one's
    element half the time."""
    body = _region("function wirePanel(panel, opts)")
    assert "modal.querySelector" not in body
    assert body.count("panel.querySelector(") >= 10


def test_modal_gone_fires_on_the_panel_not_the_shared_backdrop():
    """Both listeners (collab.js's own session cleanup and notes.js's own
    onRemoteChange teardown) had to move from `modal` to `panel` for the
    same reason: a shared backdrop dispatching "gone" for one panel closing
    must not be mistaken by the SIBLING panel for its own close."""
    assert 'panel.dispatchEvent(new CustomEvent("lifedash:modal-gone"))' in _NOTES_JS
    assert 'panel.addEventListener("lifedash:modal-gone"' in _NOTES_JS
    assert 'modal.addEventListener("lifedash:modal-gone"' not in _NOTES_JS
    assert 'modal.dispatchEvent(new CustomEvent("lifedash:modal-gone"))' not in _NOTES_JS


def test_leave_and_reopen_go_through_the_opts_seam_not_a_hardcoded_modal():
    """opts.closePanel()/opts.onReopen() are what let a panel move between
    full and split without ever being re-wired -- movePanelTo and
    movePanelToFull only ever repoint these two functions on the SAME opts
    object wirePanel was given, which leave()/reopen() read at call time."""
    leave_body = _region("function leave()")
    assert "opts.closePanel()" in leave_body
    reopen_body = _region("function reopen()")
    assert "opts.onReopen(html)" in reopen_body


def test_moving_a_panel_never_refetches_or_rewires_it():
    """movePanelTo and movePanelToFull both take the EXISTING panel element
    and api -- they relocate a DOM node (`.appendChild`/`.remove()`) and
    repoint its opts, never call wirePanel or fetch the note again. Two
    autosave loops (or two collab sessions) fighting over one row is exactly
    what re-wiring an already-wired panel would risk."""
    move_to = _region("function movePanelTo(panel, api, side)")
    assert "wirePanel(" not in move_to
    assert "fetch(" not in move_to

    move_full = _region("function movePanelToFull(panel, api)")
    assert "wirePanel(" not in move_full
    assert "fetch(" not in move_full


def test_the_same_note_cannot_open_on_both_sides_at_once():
    """The owner's spec is silent on this; the module's own per-note state
    (writeSeq/baseUpdated/pendingWall, and collab's own session) is not
    built to be shared by two independent instances -- so both the fetch
    path (openInSplit) and the move path (movePanelTo) refuse and focus the
    existing one instead of opening a second editor onto the same row."""
    open_split = _region("function openInSplit(noteId, side)")
    assert "already open" in open_split
    move_to = _region("function movePanelTo(panel, api, side)")
    assert "already open" in move_to


# ===================================================================== CSS


def test_split_css_only_applies_to_the_split_backdrop_class():
    assert ".note-modal-backdrop.is-split" in _APP_CSS
    assert ".note-split-slot" in _APP_CSS


def test_split_css_gives_each_slot_its_own_scroller():
    """One shared backdrop scroller (its ordinary overflow-y: auto) is right
    for one centred panel and wrong for two -- scrolling one would drag the
    other's position with it, so split turns that off and gives each half
    its own instead."""
    region = _APP_CSS[_APP_CSS.index(".note-modal-backdrop.is-split {") :]
    region = region[: region.index("\n}") + 2]
    assert "overflow: hidden" in region

    slot_region = _APP_CSS[_APP_CSS.index(".note-split-slot {") :]
    slot_region = slot_region[: slot_region.index("\n}") + 2]
    assert "overflow-y: auto" in slot_region


# --------------------------------------------------------------- real WebKit

pytestmark_webkit = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


@pytestmark_webkit
def test_split_view_end_to_end_in_a_real_browser(live_app: str) -> None:  # noqa: F811
    result = subprocess.run(
        ["node", str(_CHECK), live_app],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    assert report["rightClickShowsOpenLeftRight"] is True
    assert report["bothPanelsSideBySide"] is True
    assert report["bothAutosavesPersisted"] is True
    assert report["escapeClosedNothing"] is True
    assert report["backdropClickClosedNothing"] is True
    assert report["closeButtonClosedOnlyItsOwnPanel"] is True
    assert report["panelMenuOffersLeftRightFull"] is True
    assert report["openFullClosedTheOther"] is True
    assert report["noMenuOnPhone"] is True
    assert report["wallReflowsToFreeHalfInBrowseMode"] is True
    assert report["browseTileVisibleInFreeHalf"] is True
    assert report["plainClickInBrowseModeOpenedInFreeSlot"] is True
    assert report["wallHidesWithTwoPanelsOpen"] is True
    # The scroll lock follows the tint: released while browsing (the free
    # half is the live wall and must scroll -- the owner's "notes aren't
    # scrollable when one is open on the left"), re-taken with two panels.
    assert report["bodyNotLockedInBrowseMode"] is True
    assert report["bodyLockedWithTwoPanels"] is True
    assert report["browseModeReturnsWhenOnePanelCloses"] is True
    assert report["wallReturnsToFullWidthWhenLastPanelCloses"] is True


# ===================================================================== browse
#
# Browse mode: exactly one split panel open, the wall reflowed into the free
# half instead of dimmed and half-covered underneath it. Source-level
# assertions here; the real reflow, the click-through, and the geometry are
# tools/webkit/check_split.mjs's job above -- a JS-only feature that resizes
# a live masonry layout is not something a source grep can prove works.


def test_browse_free_side_is_the_side_with_no_panel():
    """The free side (where the wall reflows to) is named opposite the one
    occupied panel -- and null the instant a second panel fills in, or the
    last one closes, so those two states get none of this."""
    region = _region("function browseFreeSide()")
    assert 'return "right"' in region
    assert 'return "left"' in region
    assert "return null" in region


def test_update_browse_mode_drives_both_the_main_column_and_the_backdrop_tint():
    region = _region("function updateBrowseMode()")
    assert "is-notes-browse-left" in region
    assert "is-notes-browse-right" in region
    assert '"is-browse"' in region
    # The masonry pass (further down this file) only recomputes on a window
    # resize or an htmx settle -- a class toggle alone would leave tiles laid
    # out for the stale width, so this has to actually drive that recompute
    # rather than just changing the DOM and hoping something notices.
    assert 'new Event("resize")' in region


def test_every_split_state_transition_updates_browse_mode():
    """Every place splitState can change shape -- a panel mounted fresh, an
    existing one moved in, one closed, or one promoted back to full -- calls
    updateBrowseMode(), or a stale is-notes-browse-* class (or a stale dim)
    could survive a transition it no longer describes."""
    assert "updateBrowseMode();" in _region("function mountSplitPanel(backdrop, side, panelEl, noteId)")
    assert "updateBrowseMode();" in _region("function placePanelInSplit(backdrop, side, panel, api, noteId)")
    assert "updateBrowseMode();" in _region("function closeSplitPanel(side)")
    assert "updateBrowseMode();" in _region("function movePanelToFull(panel, api)")


def test_plain_click_opens_in_the_free_slot_during_browse_mode():
    """The owner's whole ask: browsing while one note is open is for picking
    a SECOND one, so a plain click on a tile has to land beside the open
    note, not replace the screen -- checked BEFORE the fallback that opens
    full, and only when a free side actually exists."""
    region = _region("Open a note by clicking it, not by finding the pencil.")
    assert "browseFreeSide" in region
    free_side_at = region.index("browseFreeSide")
    open_split_at = region.index("openSplit(noteId, freeSide)")
    full_open_at = region.index('.querySelector(\'[hx-post$="/editing"]\')')
    assert free_side_at < open_split_at < full_open_at


def test_wall_menu_open_closes_any_live_split_first():
    """"Open" (full) from the wall's own context menu used to call
    edit.click() unconditionally, which would blow away a live split
    backdrop's panel(s) via a raw htmx innerHTML swap -- never running
    leave() (no autosave flush, no collab handoff, no lifedash:modal-gone).
    closeAllSplitPanels() runs first now, so any open split closes properly
    before the full note replaces it."""
    assert "function closeAllSplitPanels()" in _NOTES_JS
    close_all = _region("function closeAllSplitPanels()")
    assert "entry.api.leave();" in close_all

    open_item = _NOTES_JS[_NOTES_JS.index('addItem(m, "Open", function () {') :]
    open_item = open_item[: open_item.index("});") + 3]
    assert "closeAllSplitPanels" in open_item
    assert "edit.click();" in open_item
    assert open_item.index("closeAllSplitPanels") < open_item.index("edit.click();")


def test_browse_mode_css_only_turns_off_the_dim_never_the_split_rules():
    """The dim (app.css's own .note-modal-backdrop background) is what used
    to read as "disabled" over the free half -- is-browse turns it off, but
    only ever alongside .is-split, never instead of it, so the two-panel
    scroller/stretch rules (test_split_css_gives_each_slot_its_own_scroller
    above) are completely unaffected."""
    assert ".note-modal-backdrop.is-split.is-browse" in _APP_CSS
    region = _APP_CSS[_APP_CSS.index(".note-modal-backdrop.is-split.is-browse") :]
    region = region[: region.index("}") + 1]
    assert "background: none" in region


def test_browse_mode_css_narrows_main_not_just_the_wall():
    """The chosen top-controls answer: `.main` (the page-header search/
    Templates/Archive row AND #notes-wall) narrows as one column, rather
    than #notes-wall alone -- so the controls stay reachable, just in a
    narrower column, and flex-grow is killed so `.main`'s own flex:1 (it is
    the sole flex child of .shell once the sidebar leaves the flow) cannot
    silently stretch the override back out to full width."""
    # is-notes-browse-left: the free half is LEFT (panel on the right) --
    # still yields the fixed sidebar's own strip, unlike the free right half
    # below, which starts at the viewport edge with nothing to avoid.
    left = _APP_CSS[_APP_CSS.index(".main.is-notes-browse-left") :]
    left = left[: left.index("}") + 1]
    assert "flex: 0 0 auto" in left
    assert "var(--nav-w)" in left

    # is-notes-browse-right: the free half is RIGHT (panel on the left) --
    # the full 50vw, no sidebar to avoid.
    right = _APP_CSS[_APP_CSS.index(".main.is-notes-browse-right") :]
    right = right[: right.index("}") + 1]
    assert "flex: 0 0 auto" in right
    assert "width: 50vw" in right
