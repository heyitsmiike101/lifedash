"""Phase 102: "On mobile, when menus collapse on scroll. Close should still
be visible. Maybe it goes next to the formatting on the end on the right.
Let's make formatting on the phone one line and left right scrollable."

The behavioral half of this (does it actually scroll, is Close actually
reachable at every scroll phase, does clicking it actually close and save)
needs real WebKit and lives in test_phase38_webkit_enter.py's
test_a_note_behaves_at_phone_size, extended with a toolbarScroll leg and a
toolbarClose leg (see tools/webkit/check_mobile.mjs). This file pins the
static shape those checks depend on existing at all -- markup and CSS a
plain `pytest -q` catches without the optional webkit harness installed.

Design: a flex row inside `.note-toolbar` -- `.note-toolbar-scroll` (every
formatting button) and `.note-toolbar-close` (a second Close, phone only)
as SIBLINGS, not the close nested inside the scroller. That is what keeps
Close from scrolling away with the buttons: flex: none on a sibling outside
the overflow:auto box, not a sticky-inside-scroller trick, which is the
"[scrollable strip][fixed close]" shape the task asked for as the simpler,
more robust of the two options on the table.

Close reuses the SAME click handler as the header's Close (notes.js's
doClose, wired to both `[data-note-modal-close]` and
`[data-note-toolbar-close]`) rather than a second implementation -- but
deliberately NOT the same attribute. Every other webkit check script
(check_attachments.mjs, check_collab.mjs, check_links.mjs, check_tags.mjs,
and a dozen more) clicks `[data-note-modal-close]` expecting exactly one
match, and Playwright's strict mode throws on an ambiguous selector
regardless of `display: none` -- the toolbar Close is still a real DOM node
at desktop widths where those scripts run. Giving it its own
`data-note-toolbar-close` attribute keeps every one of those selectors
unambiguous while still routing through one shared function.
"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_FIELDS = (_ROOT / "app" / "templates" / "partials" / "note_fields.html").read_text(encoding="utf-8")
_NOTES_JS = (_ROOT / "app" / "static" / "notes.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "app" / "static" / "app.css").read_text(encoding="utf-8")


# ------------------------------------------------------------------ markup


def test_the_toolbar_buttons_sit_in_their_own_scroll_wrapper():
    assert '<div class="note-toolbar-scroll">' in _FIELDS
    # The wrapper opens before the first formatting button and closes after
    # the hint span -- i.e. it actually wraps the buttons, not just the
    # opening tag sitting near them.
    scroll_open = _FIELDS.index('<div class="note-toolbar-scroll">')
    bold_at = _FIELDS.index('data-md="bold"')
    hint_at = _FIELDS.index('class="note-toolbar-hint"')
    scroll_close = _FIELDS.index("</div>", hint_at)
    assert scroll_open < bold_at < hint_at < scroll_close


def test_the_toolbar_close_is_a_sibling_of_the_scroller_not_inside_it():
    """The whole point of the fixed-close design: nested inside the scroller
    and it would scroll away with the buttons like everything else in
    there."""
    scroll_open = _FIELDS.index('<div class="note-toolbar-scroll">')
    hint_at = _FIELDS.index('class="note-toolbar-hint"')
    scroll_close = _FIELDS.index("</div>", hint_at)
    close_at = _FIELDS.index("note-toolbar-close")
    assert close_at > scroll_close, (
        "note-toolbar-close must appear after the scroll wrapper's own "
        "closing </div>, or it is nested inside the scroller"
    )


def test_the_toolbar_close_has_its_own_attribute_not_the_header_ones():
    """Regression guard for the Playwright strict-mode collision: every other
    webkit check script clicks "[data-note-modal-close]" expecting one
    match. If this button ever carries that same attribute, roughly two
    dozen unrelated check_*.mjs scripts break the moment they run at a
    desktop-sized viewport, where this button still exists in the DOM
    (merely display: none)."""
    close_tag_start = _FIELDS.rindex("<button", 0, _FIELDS.index("note-toolbar-close"))
    close_tag = _FIELDS[close_tag_start : _FIELDS.index(">", close_tag_start)]
    assert "data-note-toolbar-close" in close_tag
    assert "data-note-modal-close" not in close_tag


def test_the_toolbar_close_says_close_and_is_a_real_button():
    close_tag_start = _FIELDS.rindex("<button", 0, _FIELDS.index("note-toolbar-close"))
    close_end = _FIELDS.index("</button>", close_tag_start) + len("</button>")
    element = _FIELDS[close_tag_start:close_end]
    assert element.startswith('<button type="button"')
    assert ">Close<" in element
    assert 'aria-label="Close this note"' in element


# --------------------------------------------------------------------- JS


def test_notes_js_wires_both_close_buttons_to_one_function():
    """grep -a: notes.js has a stray byte a plain grep -n silently drops,
    so every earlier phase's own comments here note the -a flag."""
    assert "function doClose()" in _NOTES_JS
    header_at = _NOTES_JS.index('querySelector("[data-note-modal-close]")')
    toolbar_at = _NOTES_JS.index('querySelector("[data-note-toolbar-close]")')
    # Both selectors resolve close to wirePanel's local scope, in source
    # order, both feeding the SAME function -- not two copies of
    # commitTags/flush/leave.
    assert header_at < toolbar_at
    between = _NOTES_JS[header_at:toolbar_at]
    assert between.count("doClose") == 1
    after = _NOTES_JS[toolbar_at : toolbar_at + 200]
    assert "doClose" in after
    # Between the two selectors, doClose's own body -- commitTags/flush/leave
    # -- exists exactly once. A second addEventListener with its own copy of
    # that body right here would be the second implementation the task
    # explicitly ruled out. (Elsewhere in the file, unrelated code such as
    # showConflict's own flush() call is out of scope for this count on
    # purpose -- this only looks at the doClose region itself.)
    do_close_at = _NOTES_JS.index("function doClose()")
    do_close_body = _NOTES_JS[do_close_at : header_at]
    assert do_close_body.count("if (timer) flush();") == 1
    assert do_close_body.count("commitTags();") == 1
    assert do_close_body.count("leave();") == 1


# -------------------------------------------------------------------- CSS


def test_the_toolbar_is_hidden_and_contentless_by_default():
    """Desktop must be untouched entirely: the scroll wrapper collapses to
    `display: contents` (the same trick .note-modal-scroll already uses) so
    the button row lays out exactly as it always did, and the toolbar Close
    stays display: none until a phone-width media query says otherwise.
    Both rules have to be one-liners with no @media wrapped around them --
    the exact text below only appears as its own unconditional rule, never
    indented inside a media block (every rule inside the phone block in this
    file is indented two spaces, by convention)."""
    assert "\n.note-toolbar-scroll { display: contents; }" in _CSS
    assert "\n.note-toolbar-close { display: none; }" in _CSS
    # And the unconditional rule comes before the phone media block that
    # gives the toolbar its real behaviour -- so the phone rules are true
    # overrides of a real default, not the only definition that exists.
    assert _CSS.index(".note-toolbar-scroll { display: contents; }") < _CSS.index(
        "@media (max-width: 640px), (max-height: 480px)"
    )


def test_the_phone_media_block_makes_the_toolbar_one_line_and_scrollable():
    media_at = _CSS.index("@media (max-width: 640px), (max-height: 480px)")
    block = _CSS[media_at:]
    # Cut at the block's own closing brace (the one that returns to nesting
    # depth zero), not the first "}" in the file, which belongs to the first
    # rule inside the block.
    depth = 0
    end = None
    for i, ch in enumerate(block):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    assert end is not None
    phone_block = block[:end]

    assert ".note-toolbar-scroll" in phone_block
    assert "overflow-x: auto" in phone_block
    assert ".note-toolbar-close" in phone_block

    scroll_rule = phone_block[phone_block.index(".note-toolbar-scroll {"):]
    scroll_rule = scroll_rule[: scroll_rule.index("}") + 1]
    assert "overflow-x: auto" in scroll_rule
    # nowrap, not the base rule's flex-wrap: wrap -- this is the actual "one
    # line" mechanism.
    assert "flex-wrap: nowrap" in scroll_rule or "flex-wrap: nowrap" in phone_block

    close_rule_at = phone_block.index(".note-toolbar .note-toolbar-close {")
    close_rule = phone_block[close_rule_at:]
    close_rule = close_rule[: close_rule.index("}") + 1]
    assert "display: inline-flex" in close_rule
    assert "flex: none" in close_rule


def test_overflow_x_hidden_is_never_the_mechanism_here():
    """The repo-wide rule (see html/body at the top of app.css) is clip/auto,
    never plain `hidden`, because `hidden` silently breaks position: sticky
    for descendants -- and the sticky toolbar sits directly inside whatever
    scrolls here. A regression back to `overflow-x: hidden` on the toolbar
    scroller would both break sticky AND make the strip visually stop
    without ever actually scrolling."""
    scroll_rule_at = _CSS.index(".note-toolbar-scroll {\n    display: flex")
    scroll_rule = _CSS[scroll_rule_at:]
    scroll_rule = scroll_rule[: scroll_rule.index("}") + 1]
    assert "overflow-x: hidden" not in scroll_rule
    assert "overflow-x: auto" in scroll_rule


def test_the_toolbar_close_sits_outside_the_scroll_rule_in_css_too():
    """Belt and suspenders on top of the markup-order test above: the two
    rules are DISTINCT selectors in app.css, not one rule governing both --
    conflating them is how a future edit could silently make Close part of
    the scrolling strip's own box."""
    assert ".note-toolbar-scroll {\n    display: flex" in _CSS
    assert ".note-toolbar .note-toolbar-close {" in _CSS


# --------------------------------------------------- slice 9G: composer wrap


def test_the_phone_one_line_shape_is_scoped_to_the_modal_only():
    """Slice 9G fix: this whole one-line-with-Close design is a v1.27
    decision for the note MODAL specifically. Before this slice the phone
    media block's ".note-toolbar" / ".note-toolbar-scroll" / ".note-toolbar
    .note-toolbar-close" selectors were bare, so they reached every
    toolbar() caller -- including the composer, which got a Close button and
    a one-line scroller it had no room to scroll on, truncating its real
    buttons after the paragraph mark. Scoped under .note-modal-scroll (the
    modal's own ancestor) now, so a composer/reply/edit-in-place toolbar
    (never inside .note-modal-scroll) is untouched by these rules."""
    assert ".note-modal-scroll .note-toolbar {" in _CSS
    assert ".note-modal-scroll .note-toolbar-scroll {" in _CSS
    assert ".note-modal-scroll .note-toolbar .note-toolbar-close {" in _CSS


def test_the_composer_toolbar_wraps_instead_of_scrolling_on_a_phone():
    """The composer/reply/edit-in-place surface (post-rich) keeps the base
    rule's flex-wrap: wrap (note-fields.html's toolbar() renders these with
    close=False, so there's no Close button eating room) -- every button
    reaches a second row instead of a horizontal scroll nobody could
    discover on a 375px composer."""
    assert ".post-rich .note-toolbar { flex-wrap: wrap; }" in _CSS
