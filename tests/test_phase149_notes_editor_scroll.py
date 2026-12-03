"""Phase 149: three things the owner hit on http://lifedash.example.lan with a note open
(BRIEF_12A_notes_editor_scroll.md, note #47 tagged feedback note).

1. "When I pull up or down and there's nowhere else to go, the scroll goes
   the opposite way. It should just bounce back." Every scrolling box the
   notes experience can reach now says `overscroll-behavior: contain` on the
   axis it actually scrolls -- contain, never `none`, because the bounce
   itself is the part he wants kept. The one that was genuinely missing it
   was the phone toolbar's own sideways strip; the editor's three popovers
   (slash menu, @/# autocomplete, "Link to…" results), a code block and a
   wide table are the rest of the audit.

2. "on desktop, When I scroll a note, the top bar shows over everything.
   this case should have the entire top scroll as one." It was two scrollers
   and a sticky bar: .note-modal-body carried `max-height: 70vh; overflow-y:
   auto` so the writing scrolled inside its own box, while .note-modal-head
   was `position: sticky` and floated above it. Now the body scrolls nothing
   and the head is static, so the panel is one block and the backdrop (the
   outermost scroller, contained since v1.22) moves all of it together. The
   phone keeps exactly the shape it has had since v1.27 -- .note-modal-scroll
   is the single scroller there.

3. "I am unable to edit a text url on my desktop if it's at the bottom of a
   note." Measured, not guessed (see the WebKit leg below): nothing overlays
   the last line and the caret lands exactly where the click asks it to --
   wireLinkClicks simply opened the URL in a new tab on every click, which in
   a real browser takes the focus with it, and in the LAST block of a note
   there is nothing beside the link left to click instead. A drag across the
   text, and a modifier-click, now mean "I am editing this" and do not open
   anything; a plain click still opens the link, which is phase 82's own
   answer to "links are unclickable in the editor" and is not being undone.

CSS and JS are asserted here as source (fast, always runs). Everything that
only a laid-out browser can answer -- does the header actually leave the
screen with the writing, is the body actually not a scroller, can a caret
actually be placed inside a URL in the last block and the note's SAVED
markdown actually change -- lives in tools/webkit/check_note_scroll.mjs and
is skipped wherever that harness isn't installed (the Docker image included,
same as every other real-browser module in this repo).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text(encoding="utf-8")


def _rules(selector: str) -> str:
    """Every rule whose selector is exactly `selector`, concatenated.

    Several of these selectors are written more than once in app.css on
    purpose (".note-rich pre" has a `position: relative` rule of its own so
    the language badge can be pinned to it), so "the first one" would be an
    arbitrary pick. Deliberately literal otherwise -- these are hand-written
    rules in a hand-written file, and matching them by text is what every
    other CSS assertion in this suite does.

    Selectors are matched at the start of a line, so ".note-rich pre" never
    picks up ".note-tile-body pre, .note-rich pre".
    """
    found = []
    for m in re.finditer(r"^" + re.escape(selector) + r" \{", CSS, re.M):
        found.append(CSS[m.end() : CSS.index("}", m.end())])
    assert found, f"no rule for {selector}"
    return "\n".join(found)


def _phone_block() -> str:
    """The note modal's own phone media query -- the one that opens
    `@media (max-width: 640px), (max-height: 480px)`."""
    at = CSS.index("@media (max-width: 640px), (max-height: 480px) {")
    return CSS[at : CSS.index("\n}\n", at)]


# ============================================================ 1: overscroll
#
# The rule for each of these says WHY in its own comment; what this module
# owns is that none of them can quietly lose it again.


@pytest.mark.parametrize(
    "selector,axis",
    [
        # The outermost scroller of an open note (since v1.22).
        (".note-modal-backdrop", "overscroll-behavior: contain"),
        # Each half of a split view scrolls independently.
        (".note-split-slot", "overscroll-behavior: contain"),
        # The editor's three popovers, each a scrolling box floating over a
        # note that is itself inside a scroller.
        (".note-slash", "overscroll-behavior: contain"),
        (".note-autocomplete", "overscroll-behavior: contain"),
        (".note-link-picker-results", "overscroll-behavior: contain"),
        # Sideways scrollers: a code block, on the wall and in the editor.
        (".note-rich pre", "overscroll-behavior-x: contain"),
        (".note-tile-body pre", "overscroll-behavior-x: contain"),
    ],
)
def test_every_notes_scroll_container_contains_its_own_overscroll(selector, axis):
    assert axis in _rules(selector), f"{selector} scrolls without containing the gesture"


def test_a_wide_table_contains_its_sideways_scroll():
    """One rule, two surfaces (the wall tile's own copy is display: table and
    never scrolls -- see .note-tile .note-table)."""
    assert "overscroll-behavior-x: contain" in _rules(".note-body .note-table, .note-modal-body .note-table")


def test_the_phone_toolbar_strip_contains_its_sideways_fling():
    """The one that was actually missing: `overflow-x: auto` with no
    containment, so a fling that ran out of buttons carried on into the page
    behind the open note."""
    block = _phone_block()
    at = block.index(".note-modal-scroll .note-toolbar-scroll {")
    rule = block[at : block.index("}", at)]
    assert "overflow-x: auto" in rule
    assert "overscroll-behavior-x: contain" in rule


def test_the_phone_scroller_still_contains_both_axes():
    block = _phone_block()
    at = block.index(".note-modal-scroll {")
    rule = block[at : block.index("}", at)]
    assert "overflow-y: auto" in rule
    assert "overscroll-behavior: contain" in rule


def test_no_notes_scroller_uses_overscroll_none():
    """`none` kills the rubber-band bounce, which is the thing the owner asked
    FOR ("it should just bounce back"). Containment is the whole ask."""
    assert "overscroll-behavior: none" not in CSS
    assert "overscroll-behavior-x: none" not in CSS
    assert "overscroll-behavior-y: none" not in CSS


# ====================================================== 2: one desktop block


def test_the_desktop_body_is_not_a_scroller_of_its_own():
    rule = _rules(".note-modal-body")
    assert "max-height" not in rule, "the 70vh cap is what made the body its own box"
    assert "overflow: visible" in rule
    assert "overflow-y: auto" not in rule


def test_the_desktop_head_is_not_sticky():
    """Slice 17A folded the standalone header into the title row itself
    (.note-modal-titlebar) -- same invariant this always checked, renamed."""
    rule = _rules(".note-modal-titlebar")
    assert "position: sticky" not in rule
    assert "z-index" not in rule


def test_the_backdrop_is_the_one_desktop_scroller():
    """Unchanged by this slice and load-bearing because of it: with the body
    no longer capped, this is the only thing left that scrolls a long note on
    a desktop -- and it moves the whole panel, which is the point."""
    rule = _rules(".note-modal-backdrop")
    assert "position: fixed" in rule
    assert "overflow-y: auto" in rule
    assert _rules(".note-modal-scroll").strip() == "display: contents;"


def test_the_header_title_toolbar_and_body_are_one_column_in_the_dom():
    """"the entire top scroll as one" is only possible because all four are
    siblings inside the same wrapper -- see note_editor_modal.html."""
    scroll_at = MODAL.index('<div class="note-modal-scroll"')
    for marker in ('class="note-modal-titlebar"', "note-modal-title", "fields.toolbar(hint=False)",
                   "data-note-modal-body"):
        assert MODAL.index(marker) > scroll_at, marker


def test_the_phone_media_query_still_owns_its_own_scroller():
    """Nothing about this slice may reach a 375px screen: there the panel is
    the window, .note-modal-scroll is the single scrolling box and the body
    re-states that it is not a second one."""
    block = _phone_block()
    assert ".note-modal-scroll {" in block
    assert "overflow-y: auto" in block[block.index(".note-modal-scroll {"):]
    assert ".note-modal-body { max-height: none; overflow: visible; }" in block
    # Slice 17A removed the header entirely, along with the phone override
    # that used to re-state `position: static` for it -- .note-modal-titlebar
    # never claims position: sticky anywhere (see
    # test_the_desktop_head_is_not_sticky above), so there is nothing left
    # for a phone block to override.
    assert "position: sticky" not in _rules(".note-modal-titlebar")


def test_the_collab_overlay_still_covers_the_panel_it_measures_against():
    """collab.js's paintCursors positions every bar against
    panel.getBoundingClientRect(), and .collab-cursors covers the panel with
    inset: 0. Making the PANEL a scroller would have broken both (the content
    would move under an overlay that didn't); the backdrop scrolling the
    whole panel instead is what keeps them aligned for free."""
    assert "position: absolute; inset: 0" in _rules(".collab-cursors")
    assert "position: relative" in _rules(".note-modal-panel")


# ================================================ 3: editing a URL in a note


def _wire_link_clicks() -> str:
    start = JS.index("function wireLinkClicks")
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
    raise AssertionError("unbalanced braces in wireLinkClicks")


def _link_under() -> str:
    start = JS.index("function linkUnder")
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
    raise AssertionError("unbalanced braces in linkUnder")


def test_a_plain_click_places_the_caret_rather_than_opening_a_tab():
    """Slice 14A: this slice's own rule -- "a plain click on a link edits, a
    modifier click opens" -- was necessary and not sufficient. The owner kept
    hitting it on multiple devices, and note 89 says why: a note whose whole
    body is one bare URL has no plain click LEFT that isn't on the link, so
    while a plain click navigated there was no way at all to get a caret into
    it. The plain click now belongs to the caret, and opening lives on
    Ctrl/Cmd-click, a middle click, and the link bar's own button."""
    body = _wire_link_clicks()
    assert "openLinkBar(ed, link)" in body
    # The open, when it happens, is still gated the way phase 82 gated it.
    assert 'window.open(link.href, "_blank", "noopener,noreferrer")' in body
    assert re.search(r"https\?:\$", _link_under())


def test_a_drag_across_a_link_selects_it_instead_of_opening_it():
    body = _wire_link_clicks()
    assert "pointerdown" in body and "downAt" in body
    assert "isCollapsed" in body
    assert "if (dragged || selecting) { closeLinkBar(ed); return; }" in body


def test_ctrl_or_cmd_click_is_the_gesture_that_opens():
    body = _wire_link_clicks()
    assert "e.ctrlKey || e.metaKey" in body
    assert body.index("e.ctrlKey || e.metaKey") < body.index("openLinkBar(ed, link)")


def test_a_middle_click_opens_a_new_tab_too():
    """auxclick is the only event that reports a middle button, and "middle
    click opens in a new tab" is what it means everywhere else."""
    body = _wire_link_clicks()
    assert "auxclick" in body
    assert "e.button !== 1" in body


def test_a_link_in_the_editor_never_navigates_this_tab():
    """preventDefault runs on every path that reached a real link, opening or
    not: an <a> inside the editable body must not take the note's own tab
    anywhere, and Alt+click must not start a download either."""
    body = _wire_link_clicks()
    click = body[body.index('addEventListener("click"'):]
    assert click.index("e.preventDefault()") < click.index("e.ctrlKey || e.metaKey")


def test_the_attachment_chip_is_still_excluded_before_anything_else():
    gate = _link_under()
    assert gate.index("note-attachment") < gate.index('target.closest("a")')


def test_a_click_on_a_link_card_puts_the_caret_beside_it():
    """The other half of note #47 round 12, and the half the owner actually hit: a
    body that is only a URL renders as markdown.py's link card, which is
    contenteditable="false" on purpose. That stays -- what changes is that a
    click on one lands the caret in an editable block next to it instead of
    nowhere at all."""
    body = _wire_link_clicks()
    assert "uneditableBlock(ed, e.target)" in body
    assert "placeCaretAtEndOfBlock(editableAfter(ed, card))" in body


def test_the_editor_always_keeps_somewhere_to_type():
    """A note whose last block is a card had no editable position anywhere,
    so the first key pressed dropped a bare text node on the editor root -- a
    shape none of the three vocabulary files know, which the next autosave
    loses. Re-asserted after the card swaps itself for its fetched preview,
    because that swap is what decides whether the last block is a card."""
    assert "function ensureEditableTail" in JS
    tail = JS[JS.index("function ensureEditableTail"):]
    tail = tail[:tail.index("\n  }")]
    assert "lastElementChild" in tail and "UNEDITABLE" in tail
    assert 'el.addEventListener("htmx:afterSettle", function () { ensureEditableTail(ed); });' in JS


def test_the_link_bar_lives_outside_the_editing_host():
    """The bar is appended to ed.root -- the PANEL -- and never to ed.el: an
    element inside the editing host is a shape notes_serialize.js does not
    recognise, which is content that disappears on the next autosave."""
    bar = JS[JS.index("function openLinkBar"):JS.index("// ------------------------------------------------------------ link cards")]
    assert "placeAttachPopover(ed.root," in bar
    assert "ed.el.appendChild" not in bar
    # The URL came out of the note; it is written as text, never as markup.
    assert ".textContent = link.href" in bar


# ================================================================= real webkit
#
# Same shape as every other *_webkit_* module in this repo: a real server on a
# scratch DB, a real WebKit, and this module owning the assertions over the
# JSON the check prints.

_CHECK = _ROOT / "tools" / "webkit" / "check_note_scroll.mjs"

_webkit_available = (
    shutil.which("node") is not None
    and (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir()
)


@pytest.fixture(scope="module")
def live_app(tmp_path_factory):
    if not _webkit_available:
        pytest.skip("webkit harness not installed (cd tools/webkit && npm install)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    env = dict(os.environ)
    env["LIFEDASH_DB_PATH"] = str(tmp_path_factory.mktemp("webkit-note-scroll") / "check.db")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
        cwd=_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/api/v1/notes", timeout=2)
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("uvicorn died before serving")
                time.sleep(0.1)
        else:
            raise RuntimeError("uvicorn never came up")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def report(live_app, tmp_path_factory):
    """One browser run, several questions -- the setup (a note long enough to
    scroll, opened at 1280) is the expensive part and every leg shares it.
    Screenshots land in a pytest tmp_path here; the ones for review
    (after_12a_*.png) come from running the same script by hand with the
    scratchpad's own shots/ directory as the second argument."""
    out = tmp_path_factory.mktemp("note-scroll-shots")
    result = subprocess.run(
        ["node", str(_CHECK), live_app, str(out)],
        capture_output=True, text=True, timeout=300,
        encoding="utf-8", errors="replace",
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_whole_panel_scrolls_as_one_at_desktop_width(report):
    """A wheel over the writing moves the PANEL, and the header goes with it
    -- off the top of the window, at the same distance from the panel's own
    top edge it started at. A sticky header stays put while that happens;
    this is the measurement that tells the two apart."""
    d = report["desktop"]
    assert d["panelScrolled"] > 100, d
    assert d["headScrolledOffScreen"] is True, d
    assert d["headTravelledWithPanel"] is True, d
    assert d["headPosition"] == "static", d


def test_the_body_is_not_a_second_scroller_at_desktop_width(report):
    d = report["desktop"]
    assert d["bodyIsScroller"] is False, d
    assert d["bodyOverflowY"] == "visible", d
    assert d["bodyMaxHeight"] == "none", d


def test_a_phone_still_scrolls_inside_the_panel(report):
    p = report["phone"]
    assert p["scrollOverflowY"] == "auto", p
    assert p["scrollIsScroller"] is True, p
    assert p["bodyOverflowY"] == "visible", p


def test_a_plain_click_on_a_url_places_the_caret_and_opens_nothing(report):
    """v1.40 (slice 14A) reversed phase 82's rule: a plain click is how you
    put the caret inside link text, not how you follow the link -- that is
    the link bar or a modifier-click. This test asserted the OLD rule and
    stayed red on the host for a release, invisible from Docker."""
    click = report["plainClick"]
    assert click["openedPopup"] is False, click
    assert click["caretInsideAnchor"] is True, click


def test_a_url_in_the_last_block_can_be_selected_by_dragging(report):
    assert report["anchorInLastBlock"]["inLastBlock"] is True
    drag = report["dragSelect"]
    assert drag["openedPopup"] is False, drag
    assert drag["selection"]["insideAnchor"] is True, drag
    assert drag["selection"]["collapsed"] is False, drag


def test_a_caret_can_be_placed_anywhere_inside_that_url(report):
    alt = report["altClick"]
    assert alt["openedPopup"] is False, alt
    assert alt["caret"]["insideAnchor"] is True, alt
    assert alt["caret"]["interior"] is True, alt


def test_editing_that_url_reaches_the_saved_note(report):
    """The DOM changing proves nothing -- this reads the note back over the
    API after data-save-state says the write landed, and checks the typed
    text is inside the LINK's own text with its href untouched."""
    edit = report["edit"]
    assert edit["changed"] is True, edit
    assert edit["editedInsideTheUrl"] is True, edit


def test_the_same_holds_for_a_url_linkified_while_typing(report):
    """linkifyTyped's own anchor, not render()'s -- the other road into the
    same DOM shape, and the one the owner would have travelled."""
    assert report["linkifiedByTyping"] is True
    typed = report["typedEdit"]
    assert typed["openedPopup"] is False, typed
    assert typed["editedInsideTheUrl"] is True, typed


def test_the_screenshots_were_written(report):
    for key in ("screenshot1280", "screenshot375"):
        assert Path(report[key]).is_file(), key
