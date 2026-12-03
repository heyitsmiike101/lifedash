"""Round nine: five owner-reported editor/mobile bugs, filed as @claude
mentions in the bug note.

1. Two Close buttons on mobile -- the toolbar's own (perfect) and the
   header's (redundant there). Fixed with CSS: the header's
   [data-note-modal-close] is display: none inside the SAME media gate
   (`@media (max-width: 640px), (max-height: 480px)`) that turns the
   toolbar's own Close ON, flipped. The behavioral half (the header close is
   actually gone, the toolbar close is still the phone's only reachable
   exit) lives in test_phase87_visual_fixes.py's own webkit leg
   (check_mobile.mjs's overflowCheck, extended with headerCloseHidden).
   This file pins the static CSS shape a plain `pytest -q` catches without
   the optional webkit harness.

2. "@claude" doesn't format until the note closes and reopens. Fixed with
   new LIVE-decoration machinery in notes.js (decorateMentions and its
   callers in the "input" and "selectionchange" handlers) -- there was no
   existing live-styling machinery to reuse (#tags get none either; see
   decorateMentions's own comment). Design decision: never wrap a match the
   caret is still touching (inside it, or at its trailing edge) -- only once
   it has demonstrably left, which in ordinary typing means "the instant you
   type the space after claude" or "the instant the caret moves away by any
   other route" (a click, an arrow key, an Enter). Same DOM shape
   markdown.py's render() already produces
   (span.ai-mention[.is-answered][contenteditable=false]) and nothing
   softer -- CLAUDE.md's closed editor vocabulary stays three files agreeing
   on ONE set of shapes. The webkit legs (typed live, decorated on Enter,
   caret intact, byte-identical save) live in test_phase89_ai_mentions.py.

3. Deleting a primary bullet below a subbullet, then Enter + Tab to make a
   new subbullet, flattens the EXISTING subbullets to primaries. Root cause,
   confirmed live in both WebKit and Chromium: removeEmptyListItem
   (notes.js) correctly lands the caret at the boundary between an item's
   own text and a sublist NESTED inside it -- exactly where a caret belongs
   when that item has one -- but Enter at that exact boundary was not
   already owned by this editor (unlike the checklist/table/code-block/
   slash-menu cases beside it), so it fell through to the browser's own
   paragraph split, which hands the WHOLE nested sublist to the brand-new
   item instead of leaving it where it was. Tab's indent, run on an item
   that already contains a whole sublist of its own, then folds the two
   together instead of nesting one level deeper. Fixed by owning Enter at
   that boundary outright (atOwnContentEnd/splitAtOwnContentEnd in
   notes.js): it always produces a genuinely empty new sibling item now,
   never hands the sublist away. Both engines pinned below via
   check_subbullet_flatten.mjs.

4. Slash commands only opened the menu at the very start of an empty line.
   Fixed: "/" now opens the menu when the character right before it is a
   space, or there is no character before it (the line's own start) --
   Notion-style, still guarded against "3/4" and a URL's own slashes. The
   menu now anchors AT THE CARET (placeAttachPopover, the same helper the
   Link-to picker uses) instead of "under the box". A BLOCK command chosen
   mid-line converts the current block, reusing runFormatCommand -- the same
   dispatch a toolbar click already goes through. Webkit legs (both the
   mid-line trigger and the position) live in test_phase38_webkit_enter.py's
   test_the_slash_menu_is_usable_on_an_iphone.

5. "The editing line with the colours floats above the notes sometimes." --
   the collab remote-cursor overlay. Root cause, confirmed by instrumenting
   and then stash-verifying red: .collab-cursors deliberately covers the
   whole PANEL (not just the editable body -- a name label near the top of a
   long note has to draw above the body's own scroll clip) and nothing
   clips it, on purpose, for that same reason. paintCursors computed
   top/left from plain rect subtraction with no floor or ceiling, so a
   remote cursor pointing at a paragraph currently scrolled out of view
   rendered outside the panel entirely -- over the backdrop, or the wall
   behind it. Fixed with a clamp in collab.js's paintCursors: the bar (and
   the label, which shares its top/left before its own translateY) is now
   held inside [0, panel height] x [0, panel width]. Pinned live in
   test_phase61_collab_client.py's own webkit leg (check_collab.mjs,
   extended with overlayBounds/overlayBoundsUnderScroll/
   overlayGoneAfterClose) -- stash-verified red by temporarily removing the
   two clamp lines and re-running that exact script (see this file's own
   note below for how to repeat that verification).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_phase38_webkit_enter import live_app  # noqa: F401  (fixture)

_ROOT = Path(__file__).resolve().parent.parent
_APP_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_COLLAB_JS = (_ROOT / "app" / "static" / "collab.js").read_text(encoding="utf-8")
_CHECK_FLATTEN = _ROOT / "tools" / "webkit" / "check_subbullet_flatten.mjs"

_webkit_gate = pytest.mark.skipif(
    shutil.which("node") is None
    or not (_ROOT / "tools" / "webkit" / "node_modules" / "playwright").is_dir(),
    reason="webkit harness not installed (cd tools/webkit && npm install)",
)


# ============================================================== item 1: close


def test_the_header_close_is_hidden_in_the_same_gate_the_toolbar_close_uses():
    """`.note-modal-close { display: none; }` must live inside the EXACT
    media query that turns `.note-toolbar-close` on
    (`@media (max-width: 640px), (max-height: 480px)`) -- the same gate,
    flipped, is what makes "one Close per width" a single source of truth
    rather than two rules that could drift apart."""
    media_at = _APP_CSS.index("@media (max-width: 640px), (max-height: 480px)")
    depth = 0
    end = None
    for i, ch in enumerate(_APP_CSS[media_at:], start=media_at):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    assert end is not None
    block = _APP_CSS[media_at:end]
    assert ".note-modal-close { display: none; }" in block
    assert ".note-toolbar-close" in block


def test_desktop_keeps_the_header_close_visible():
    """Outside the phone gate, .note-modal-close's only other rules touch
    padding/margin/flex -- never display -- so nothing hides it on desktop."""
    # The unconditional rule (line ~2844) and the narrower phone-only rule
    # (max-width: 640px alone) both exist; neither sets display at all.
    unconditional_at = _APP_CSS.index(".note-modal-close { flex: none; }")
    assert "display" not in _APP_CSS[unconditional_at : unconditional_at + 60]


# ============================================================ item 2: mentions


def test_decorate_mentions_exists_and_is_wired_into_input_and_selectionchange():
    """New machinery (there is no existing live-tag styling to reuse -- see
    the function's own comment on why), wired into both the places a mention
    can get "closed": the keystroke that finishes it (a trailing space) and
    the caret leaving it any other way (selectionchange)."""
    assert "function decorateMentions(ed, scope)" in _NOTES_JS
    input_at = _NOTES_JS.index('el.addEventListener("input", function ()')
    input_body = _NOTES_JS[input_at : input_at + 700]
    assert "decorateMentions(ed, currentBlock(ed.el) || ed.el);" in input_body

    sel_at = _NOTES_JS.index("function onSelectionChange()")
    sel_body = _NOTES_JS[sel_at : sel_at + 900]
    assert "decorateMentions(ed, blockOfNode(ed.el, leftFrom.startContainer) || ed.el);" in sel_body


def test_decorate_mentions_never_wraps_the_shape_render_does_not_already_use():
    """Same span, same class, same contenteditable=false render() builds --
    no second, softer shape for "still typing". Anything else would be a
    fourth thing for notes_serialize.js's closed vocabulary to recognise."""
    at = _NOTES_JS.index("function decorateMentions(ed, scope)")
    body = _NOTES_JS[at : at + 3200]
    assert 'span.className = "ai-mention"' in body
    assert 'span.setAttribute("contenteditable", "false");' in body


def test_decorate_mentions_skips_a_match_the_caret_is_still_touching():
    """The constraint that shapes the whole feature: never wrap text the
    caret is inside OR sitting at the trailing edge of -- that is exactly
    where a contenteditable=false island materializing would fight it."""
    at = _NOTES_JS.index("matches.reverse().forEach(function (m) {")
    body = _NOTES_JS[at : at + 300]
    assert "caretOffset >= m.start && caretOffset <= m.end" in body


# =============================================================== item 3: lists


def test_atOwnContentEnd_and_splitAtOwnContentEnd_exist():
    assert "function atOwnContentEnd(li)" in _NOTES_JS
    assert "function splitAtOwnContentEnd(ed, li)" in _NOTES_JS


def test_enter_is_intercepted_at_the_own_content_boundary_before_the_default_split():
    """Wired into the SAME beforeinput/insertParagraph handler as the
    checklist/table/code-block/slash-menu cases, and checked BEFORE the
    generic <pre> and table-cell branches -- this is the newest addition to
    an existing ladder, not a parallel path."""
    handler_at = _NOTES_JS.index('el.addEventListener("beforeinput", function (e) {')
    pre_at = _NOTES_JS.index('if (closestIn(ed.el, "pre")) {', handler_at)
    own_end_at = _NOTES_JS.index("atOwnContentEnd(ownerLi)", handler_at)
    assert handler_at < own_end_at < pre_at, (
        "atOwnContentEnd must be checked before the code-block branch in the "
        "insertParagraph handler"
    )


@_webkit_gate
@pytest.mark.parametrize("engine", ["webkit", "chromium"])
def test_deleting_a_bullet_below_a_subbullet_then_enter_tab_does_not_flatten_it(
    live_app: str, engine: str
) -> None:
    """The owner's report, verbatim: "When I delete a primary bullet below a
    subbullet it moves the cursor to the closest upward primary bullet. then
    when I try to make a new subbullet it makes all the subbullets a primary
    bullet."

    Repro: list = [A (with sub a1, a2), B]; delete B (backspace it empty,
    then again); Enter; Tab. Before the fix, a1/a2 came out flattened to
    top-level items in BOTH engines (see check_subbullet_flatten.mjs's own
    comment for the exact root cause). After the fix, a1/a2 stay nested
    under A and the new subbullet joins them as a third nested item.
    """
    result = subprocess.run(
        ["node", str(_CHECK_FLATTEN), live_app, engine],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode == 2:
        pytest.skip(result.stderr.strip())
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)

    # a1/a2 must never have come apart from A at any step.
    for key in ("afterEnter", "afterTab", "domFinal"):
        assert "<li>a1</li>" in report[key], (key, report)
        assert "<li>a2</li>" in report[key], (key, report)

    assert report["serializeFinal"] == "- A\n  - a1\n  - a2\n  - inner", report
    assert report["storedFinal"] == "- A\n  - a1\n  - a2\n  - inner", report


# ============================================================= item 4: slash


def test_slash_menu_anchors_at_the_caret_via_placeattachpopover():
    at = _NOTES_JS.index("function openMenu(ed) {")
    body = _NOTES_JS[at : at + 1600]
    assert "caretAnchorRect(ed)" in body
    assert "placeAttachPopover(ed.root, anchorRect, menu);" in body
    # The old "under the box" placement (a plain DOM insertion right after
    # the editable element) must be gone.
    assert "ed.el.parentNode.insertBefore(menu, ed.el.nextSibling);" not in body


def test_slash_triggers_on_a_space_boundary_not_only_line_start():
    at = _NOTES_JS.index("function slashInfo(ed)")
    body = _NOTES_JS[at : at + 1600]
    # Slice 17C: the ORIGINAL regex here (`/\/(\S*)$/`) could never match a
    # query containing a space, which meant slashInfo (and so the menu)
    # closed itself the instant a multi-word label like "Heading 1" or "Code
    # block" was typed out. Rewritten around the LAST "/" in the text run --
    # see slashInfo's own comment -- but the actual "space boundary" rule
    # this test is named for (a "/" preceded by whitespace, or the true
    # start of the line, is the only kind that counts) is unchanged.
    assert "var slashAt = text.lastIndexOf(\"/\");" in body
    assert "if (!/\\s/.test(text.charAt(slashAt - 1))) return null;" in body


def test_choose_block_reuses_run_format_command():
    """Mid-line, a block command has to apply exactly like a toolbar click
    does mid-line -- reusing runFormatCommand rather than calling CMD[key]
    directly is what guarantees that, instead of a second dispatch that
    could drift from the toolbar's own."""
    at = _NOTES_JS.index("function chooseBlock(ed, key)")
    body = _NOTES_JS[at : at + 400]
    assert "runFormatCommand(ed, key);" in body


# ============================================================== item 5: collab


def test_paint_cursors_clamps_the_bar_into_the_panel():
    at = _COLLAB_JS.index("function paintCursors(cursors)")
    body = _COLLAB_JS[at : at + 5000]
    assert "top = Math.max(0, Math.min(top, panelBox.height - height));" in body
    assert "left = Math.max(0, Math.min(left, panelBox.width - 2));" in body
    # The clamp has to run BEFORE the bar's own style is set, not after.
    clamp_at = body.index("top = Math.max(0, Math.min(top, panelBox.height - height));")
    style_at = body.index('bar.style.top = top + "px";')
    assert clamp_at < style_at
