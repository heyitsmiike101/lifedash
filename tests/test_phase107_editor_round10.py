"""Round 10: four separate user reports, all in the notes editor and the wall
that shows it.

1. Caret placement at the end of a line -- worst on a line that is entirely a
   link, since render() never marks a plain <a> contenteditable=false (only
   the attachment chip and the internal #note-ref deep link get that), so a
   click just past it used to hit the block with no reliable native caret
   placement at all.
2 & 3. The notes wall flashing -- on a second machine while the first edits,
   and randomly while scrolling, losing scroll position either way. Root
   cause: every refresh (the ten-second pulse poll noticing the wall's
   fingerprint moved, or this device's own save) drove swapWall() straight
   into an unconditional `wall.outerHTML = html`, even when the fetched
   markup was pixel-for-pixel what was already on screen -- most poll-driven
   refreshes are exactly that, since the fingerprint moves for ANY note
   anyone touches but this device's own filtered view often has nothing new
   to show. Fixed with a last-painted-markup cache that skips a no-op swap,
   and a captured/restored scroll position for the swaps that do happen.
4. Enter at the end of a trailing link -- left to the browser, splitting a
   paragraph whose only content is an <a> with nothing after it tends to
   split the ANCHOR rather than the paragraph, leaving the new line's caret
   (and the next characters typed) still inside the link.

Same bind as test_phase36: none of this can be pressed against directly from
pytest, since it's contenteditable/DOM behavior. So the client-side half pins
the source shapes that make the fix work -- the missing branch, the wrong
event, the unconditional swap -- and the round-trip half (which CAN run,
under node) checks that a note ending in a link still comes back byte for
byte through render() -> the editor's DOM -> serialize().
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.test_phase35_roundtrip import _serialize

JS = Path("app/static/notes.js").read_text(encoding="utf-8")


def _function(name: str) -> str:
    """The whole text of one function, by matching its braces (test_phase36's
    own helper -- see its comment on why this beats a fixed character slice).
    """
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


# --------------------------------------------------------- fix 1: caret click


def test_click_past_end_is_wired_into_the_editor() -> None:
    body = _function("function makeEditor")
    assert "wireBlockEndClicks(ed)" in body


def test_click_past_end_is_scoped_to_block_level_targets() -> None:
    """Only the editor root or a block element itself may trigger the
    override -- a click that landed on real inline content (text, a link)
    already gets correct native placement and must be left alone.
    """
    body = _function("function wireBlockEndClicks")
    assert 'e.target === ed.el' in body
    assert "matches(BLOCKISH)" in body
    assert "if (!onRoot && !onBlock) return;" in body


def test_click_past_end_places_a_collapsed_range_at_the_blocks_own_end() -> None:
    body = _function("function placeCaretAtEndOfBlock")
    assert "selectNodeContents(block)" in body
    assert "collapse(false)" in body


def test_click_past_end_covers_the_worst_case_a_line_that_is_only_a_link() -> None:
    """The comment on the fix has to actually name the link case -- this is
    the regression the report called out as worst, and it is the one a
    generic "click the nearest block" fix could accidentally skip if the
    <a> itself ate the click instead of the block underneath it.
    """
    section = JS[JS.index("end-of-line clicks") : JS.index("function placeCaretAtEndOfBlock")]
    assert re.search(r"entirely a link", section)


# -------------------------------------------------- fix 4: enter after a link


def test_enter_after_a_trailing_link_is_owned_not_left_to_the_browser() -> None:
    # Slice A1: every Enter is a DOM split now (splitAtCaret), so a block that
    # ends in a link never reaches the browser's anchor-splitting default.
    # What used to be a special case (blockEndingInLinkAtCaret ->
    # insertParagraphAfterBlock) is the general case: the split's tail is a new
    # <p> and any empty anchor shell the split leaves is pruned.
    wired = JS[JS.index('e.inputType === "insertParagraph"') :]
    assert "splitAtCaret(ed)" in wired
    assert re.search(r"enterHandled\)\s*e\.preventDefault", wired)
    assert "linkifyTyped(ed, true)" in wired
    assert wired.index("linkifyTyped(ed, true)") < wired.index("splitAtCaret(ed)")
    prune = JS[JS.index("function pruneEmptyInline") : JS.index("function setCaretIn")]
    assert "strong,em,b,i,s,del,strike,code,a,span,u" in prune


def test_link_detection_excludes_the_non_editable_chip_shapes() -> None:
    """note-attachment and note-ref are already contenteditable=false in
    markdown.py and can never hold the caret at all -- if this matched them
    too it would be dead code that happened to look right.
    """
    body = _function("function blockEndingInLinkAtCaret")
    assert '"note-attachment"' in body
    assert '"note-ref"' in body
    assert 'tagName !== "A"' in body or 'tagName === "A"' in body


def test_new_line_after_a_link_is_a_plain_paragraph_never_the_anchor() -> None:
    body = _function("function insertParagraphAfterBlock")
    # In a list the new line must be an <li>, not a <p> between <li>s -- a
    # shape outside the closed vocabulary is dropped by the next autosave.
    assert 'createElement(block.tagName === "LI" ? "li" : "p")' in body
    assert "insertBefore(p, block.nextSibling)" in body
    # Never touches `last`/the anchor itself -- the whole point is a sibling
    # block, not a mutation of the link that was already there.
    assert "createElement(\"a\")" not in body


def test_a_note_ending_in_a_link_round_trips() -> None:
    """The server-side half of fix 4: render() -> the real serializer (under
    node) -> markdown, for a note whose LAST line is nothing but a link --
    exactly the shape Enter now has to split around by hand rather than
    hand to the browser's default.
    """
    markdown = "Some notes.\n\nSee [the docs](https://example.com/docs)"
    assert _serialize(markdown) == markdown


def test_a_bare_link_as_the_only_line_round_trips() -> None:
    markdown = "[the docs](https://example.com/docs)"
    assert _serialize(markdown) == markdown


# ------------------------------------------------------- fixes 2 & 3: the wall


def test_wall_swap_skips_a_refresh_that_changes_nothing() -> None:
    body = _function("function swapWall")
    assert "lastWallHtml" in body
    assert "if (html === lastWallHtml) return;" in body


def test_wall_swap_caches_what_it_actually_painted() -> None:
    body = _function("function swapWall")
    # The cache is updated with what's ABOUT to be painted, not re-read off
    # the DOM afterward -- htmx.process/afterSettle could still touch the
    # node before that read happened.
    assert re.search(r"lastWallHtml\s*=\s*html;", body)


def test_wall_swap_preserves_scroll_position_across_a_real_swap() -> None:
    body = _function("function swapWall")
    assert "window.scrollY" in body or "pageYOffset" in body
    assert "window.scrollTo(0, scrollY)" in body
    # Restored after the initial swap AND on a later frame, since a layout
    # pass triggered by the new markup (e.g. a masonry reflow) can still move
    # the page a tick after the synchronous restore already ran.
    assert "requestAnimationFrame" in body


def test_both_refresh_paths_go_through_the_same_swap() -> None:
    """One implementation, not two: the poll-driven sync (notes_sync.js's
    apply(), and collab.js's own remote-change handler) and this device's own
    post-save refresh both have to fall through swapWall's cache check, or a
    fix to one path would leave the other still flashing.
    """
    refresh_wall = _function("function refreshWall")
    assert ".then(swapWall)" in refresh_wall


NOTES_SYNC_JS = Path("app/static/notes_sync.js").read_text(encoding="utf-8")
COLLAB_JS = Path("app/static/collab.js").read_text(encoding="utf-8")


def test_the_poll_and_the_live_sync_both_still_call_refreshwall() -> None:
    """Confirms the two flashing reports (a second machine watching a first
    machine edit; the wall flashing while scrolling on its own) are actually
    the same code path this file is pinning -- not two separate mechanisms
    that would each need their own fix.
    """
    assert "refreshWall" in NOTES_SYNC_JS
    assert "refreshWall" in COLLAB_JS


def test_the_wall_cache_is_invalidated_by_htmx_swaps() -> None:
    """An htmx action (archive, filter, sort) redraws #notes-wall without
    going through swapWall, so what's painted no longer matches the cache.
    A later poll returning markup swapWall has seen before must still swap
    -- otherwise the wall silently sticks on the htmx-drawn state."""
    assert 'addEventListener("htmx:afterSwap"' in JS
    assert re.search(
        r'closest\("#notes-wall"\)[\s\S]{0,80}lastWallHtml = null;', JS
    )
