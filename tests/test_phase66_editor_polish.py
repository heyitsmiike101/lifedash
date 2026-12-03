"""Three small things the owner actually asked for, in one bug note.

1. There was no way back to a plain paragraph from the toolbar -- the CMD
   table already had "text" (formatBlock <p>), reachable from the "/" block
   menu, but no button. One button, zero JS.
2. Opening the Link card captures the selection and then hides it (focus
   moves into the URL input, which collapses any caret the browser was
   drawing) -- so nothing on screen answered "where is this going to go".
   openLinkCard now paints a caret-shaped marker at the saved range for as
   long as the card is open.
3. The no-selection branch of inserting a link used to splice the anchor in
   with Range.insertNode, which the browser's own undo stack never sees --
   Ctrl+Z did nothing. It now goes through execCommand("insertHTML", ...),
   the same undoable mechanism the with-selection branch (createLink) always
   used.

All three are source assertions in the style of test_phase40_notes_polish.py:
nothing here can press a key or paint a pixel. The real proof for #2 and #3 is
end-to-end, in tools/webkit/check_links.mjs via tests/test_phase59_links.py's
own real-WebKit leg (extended in this phase, not duplicated here).
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_NOTE_FIELDS = (_ROOT / "app" / "templates" / "partials" / "note_fields.html").read_text()

# openLinkCard, start to end -- a clean slice the same way test_phase59_links.py
# takes _LINKTO_JS: one marker to start at, and the next top-level function's
# own leading comment to stop before.
_LINK_CARD_START = _NOTES_JS.index("function openLinkCard(ed) {")
_LINK_CARD_END = _NOTES_JS.index("// ------------------------------------------------------- link to a page")
_LINK_CARD_JS = _NOTES_JS[_LINK_CARD_START:_LINK_CARD_END]
assert _LINK_CARD_JS, "openLinkCard moved or was renamed -- re-point this slice"

_LINK_CARD_CODE = re.sub(r"/\*.*?\*/|//[^\n]*", "", _LINK_CARD_JS, flags=re.S)


# ============================================================ 1. paragraph button


def test_the_cmd_table_already_has_a_text_command():
    """Not this phase's change -- confirming the premise the toolbar button
    relies on: CMD.text is reachable with zero JS changes."""
    assert 'text: function () { exec("formatBlock", "<p>"); },' in _NOTES_JS


def test_the_toolbar_gained_a_paragraph_button():
    assert 'data-md="text" title="Paragraph"' in _NOTE_FIELDS


def test_the_paragraph_button_matches_its_neighbors_shape():
    """Same attributes as every other toolbar button -- tabindex="-1" so Tab
    from the title still lands in the note body, not walking sixteen buttons
    first (see the toolbar() macro's own docstring comment)."""
    m = re.search(r'<button[^>]*data-md="text"[^>]*>', _NOTE_FIELDS)
    assert m, "no button carries data-md=\"text\""
    tag = m.group(0)
    assert 'type="button"' in tag
    assert 'tabindex="-1"' in tag


def test_the_paragraph_button_sits_right_after_h3():
    """Placement asked for explicitly: right after the H3 button."""
    toolbar = re.search(r"<div class=\"note-toolbar\".*?</div>", _NOTE_FIELDS, flags=re.S)
    assert toolbar
    h3_pos = toolbar.group(0).index('data-md="h3"')
    text_pos = toolbar.group(0).index('data-md="text"')
    bullet_pos = toolbar.group(0).index('data-md="bullet"')
    assert h3_pos < text_pos < bullet_pos


# ============================================================ 2. insertion marker


def test_a_marker_element_is_created_when_the_card_opens():
    assert "link-insert-marker" in _LINK_CARD_CODE


def test_the_marker_lives_outside_the_editable_surface():
    """Appended to ed.root (a sibling of the contenteditable element, always
    position:relative -- see collab.js's own remote-cursor overlay for the
    same pattern), never into ed.el -- a node inside bodyEl is one the
    serializer has to recognise, and this is not a block type."""
    assert "ed.root.appendChild(marker)" in _LINK_CARD_CODE
    assert "ed.el.appendChild(marker)" not in _LINK_CARD_CODE
    assert "insertNode(ed.el, marker)" not in _LINK_CARD_CODE


def test_the_marker_is_positioned_from_the_saved_range_or_the_ends_fallback():
    assert "getClientRects()" in _LINK_CARD_CODE
    # No saved selection -> insertNode's own fallback (ensureCaret: end of
    # ed.el) is what the marker has to show, not a guess at "the last block".
    assert "selectNodeContents(ed.el)" in _LINK_CARD_CODE
    assert "range.collapse(false)" in _LINK_CARD_CODE


def test_every_close_path_removes_the_marker_through_one_function():
    """One close() owns the teardown (card, marker, blink animation, scroll
    listeners) so there is exactly one path that can leak any of them --
    Add, Cancel, Escape and re-toggling the toolbar button all call it."""
    fn = re.search(r"function close\(\)\s*\{(.*?)\n    \}", _LINK_CARD_JS, flags=re.S)
    assert fn, "close() not found in its expected shape"
    body = fn.group(1)
    assert "marker.remove()" in body

    # card.remove() must NOT appear a second time outside close() in this
    # slice -- that would be a second teardown path free to forget the marker.
    other_removes = _LINK_CARD_CODE.replace(fn.group(0), "")
    assert "card.remove()" not in other_removes


def test_the_toggle_path_closes_through_the_same_function():
    """Before this phase, re-clicking the Link button to dismiss the card
    called a bare existing.remove() -- the only teardown that existed. That
    path is exactly the one a marker would have leaked through if it had not
    been rewired to close() as well."""
    top = _LINK_CARD_JS[:_LINK_CARD_JS.index("var sel = window.getSelection();")]
    assert "_closeLinkCard" in top
    assert "existing.remove()" in top   # kept only as the no-marker-yet fallback


def test_close_clears_its_own_registration():
    """So a stale reference from an already-closed card cannot be invoked by
    a later, unrelated open() on the same editor instance."""
    fn = re.search(r"function close\(\)\s*\{(.*?)\n    \}", _LINK_CARD_JS, flags=re.S)
    assert fn
    assert "_closeLinkCard = null" in fn.group(1)


# ============================================================ 3. undoable insert


def test_the_no_selection_path_uses_insert_html():
    assert 'exec("insertHTML"' in _LINK_CARD_CODE or 'insertHTML", false' in _LINK_CARD_CODE


def test_the_no_selection_path_no_longer_calls_insertnode():
    """insertNode(ed.el, ...) is the direct-DOM-splice path Range.insertNode
    took, invisible to the browser's undo stack -- see this module's
    docstring. The with-selection branch (createLink) was never the bug and
    is untouched; this only checks the branch that WAS insertNode."""
    assert "insertNode(ed.el, a)" not in _LINK_CARD_CODE
    assert "insertNode(ed.el," not in _LINK_CARD_CODE


def test_insert_node_itself_is_unchanged_and_still_used_elsewhere():
    """Out of scope on purpose -- the image/attach upload paths are async and
    a different, riskier story. insertNode as a function still exists and is
    still called by at least one other caller (insertPickedLink, the slash
    menu's Link-to-a-page insert)."""
    assert "function insertNode(el, node) {" in _NOTES_JS
    assert "insertNode(ed.el, a);" in _NOTES_JS   # insertPickedLink's own call, untouched


def test_the_anchor_is_still_built_the_same_way_before_insertion():
    """href set via the property, not string-concatenated -- outerHTML is
    only how the finished element is HANDED to execCommand, so the URL is
    escaped by the DOM's own serializer either way."""
    m = re.search(r"var a = document\.createElement\(\"a\"\);\s*"
                  r"a\.href = url;\s*a\.textContent = url;", _LINK_CARD_CODE)
    assert m, "the no-selection anchor build changed shape"
