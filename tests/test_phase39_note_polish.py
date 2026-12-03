"""Phase 39: the six things wrong with a note on a phone, and one retirement.

Every item here came off the owner's feedback note. Five of the six are about
the note editor on a phone -- which is where notes actually get written, and
which is the surface a desktop browser cannot tell you the truth about. The
behaviour of each is checked in real WebKit by tools/webkit/check_mobile.mjs;
what is checked here is the structure those behaviours depend on, so a
refactor that quietly removes one fails a test rather than a thumb.
"""

from __future__ import annotations

import re
from pathlib import Path

CSS = Path("app/static/app.css").read_text()
JS = Path("app/static/notes.js").read_text()
MODAL = Path("app/templates/partials/note_editor_modal.html").read_text()


def _rule(needle: str) -> str:
    """The body of the first rule whose selector contains `needle`."""
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS):
        if needle in match.group(1):
            return match.group(2)
    raise AssertionError(f"no rule for {needle}")


# ------------------------------------------------------- the toolbar's state


def test_a_toolbar_button_is_lit_by_the_format_not_by_the_finger() -> None:
    """On a touch screen there is no hover to LEAVE, so the highlight stayed on
    the last button pressed -- and read as formatting that was no longer there:
    "it gets removed but the button still shows pressed".
    """
    # The hover rule may only apply where hovering is a thing.
    hover = re.search(
        r"@media \(hover: hover\) \{[^}]*\.note-toolbar button:hover", CSS
    )
    assert hover, "the toolbar's :hover must sit behind a (hover: hover) query"

    # And there is now a real state to show instead.
    assert ".note-toolbar button.is-on" in CSS
    body = JS[JS.index("function syncToolbar") : JS.index("function ensureCaret")]
    assert "queryCommandState" in body
    assert 'classList.toggle("is-on"' in body
    assert 'setAttribute("aria-pressed"' in body
    # Kept in step with the selection, not just with clicks on the toolbar.
    assert 'addEventListener("selectionchange", onSelectionChange)' in JS


# ------------------------------------------------------------- a photo's home


def test_a_photo_goes_in_where_the_caret_was() -> None:
    """The file picker takes focus out of the page, and ensureCaret's fallback
    is the END of the note -- which is why a photo landed at the bottom however
    far up you were working."""
    assert "function rememberCaret" in JS
    assert "function restoreCaret" in JS
    # The picker's own handler must use the remembered position.
    handler = JS[JS.index("ed.fileInput.addEventListener") :][:600]
    assert "restoreCaret(ed)" in handler
    assert "ensureCaret(el)" not in handler


def test_there_is_always_a_line_under_a_photo() -> None:
    """"This makes it impossible to add a new line below to continue" -- an
    image that is the last thing in the note leaves the caret nowhere useful."""
    body = JS[JS.index("function insertUpload") : JS.index("function uploadOne")]
    assert 'createElement("p")' in body
    # ...but only when nothing follows it, or a photo dropped mid-note would
    # push a blank line into the middle of the writing.
    assert "while (after && after.nodeType === 3" in body


# ------------------------------------------------------------------ the tags


def test_the_tags_get_a_row_of_their_own_above_the_one_you_type_in() -> None:
    assert "order: -1" in _rule(".note-modal-foot .tag-chips")
    assert "flex: 0 0 100%" in _rule(".note-modal-foot .tag-chips")
    # An untagged note must not show an empty band where they would be.
    assert "display: none" in _rule(".note-modal-foot .tag-chips:empty")


# --------------------------------------------------------- scrolling a phone


def test_a_note_has_exactly_one_scrolling_box_on_a_phone() -> None:
    """It had two: the panel, and the body inside it with its own 70vh cap.
    A gesture goes to whichever one the finger started over and the other
    refuses to move -- "it doesn't scroll consistently ... it gets stuck"."""
    assert "data-note-modal-scroll" in MODAL

    panel = CSS[CSS.index(".note-modal-panel {\n    width: 100%") :].split("}")[0]
    assert "overflow: hidden" in panel          # the panel is not a scroller
    assert "flex-direction: column" in panel

    scroller = CSS[CSS.index(".note-modal-scroll {\n    display: block") :].split("}")[0]
    assert "overflow-y: auto" in scroller
    assert "min-height: 0" in scroller          # or a flex child refuses to shrink

    phone_body = CSS[CSS.index(".note-modal-body { max-height: none") :].split("}")[0]
    assert "overflow: visible" in phone_body    # no second scrollbar in here


def test_the_wrapper_does_nothing_at_all_on_a_desktop() -> None:
    """It exists for the phone. A desktop panel must lay out exactly as it did
    before the element was introduced."""
    assert _rule(".note-modal-scroll").strip() == "display: contents;"


def test_scrolling_a_note_cannot_scroll_the_wall_behind_it() -> None:
    scroller = CSS[CSS.index(".note-modal-scroll {\n    display: block") :].split("}")[0]
    assert "overscroll-behavior: contain" in scroller
    # overscroll-behavior says nothing about a gesture that starts on the
    # panel's own padding, and iOS will scroll the document behind a fixed
    # overlay regardless. Freezing the body is the part that actually holds.
    assert "function lockPage" in JS and "function unlockPage" in JS
    lock = JS[JS.index("function lockPage") : JS.index("function unlockPage")]
    assert 'document.body.style.position = "fixed"' in lock
    assert "window.scrollTo(0, lockedAt)" in JS   # and put it back on the way out


def test_the_panel_is_sized_to_what_the_keyboard_leaves_visible() -> None:
    """A software keyboard does not resize the window, it covers it. Only
    visualViewport knows the difference."""
    fit = JS[JS.index("function fitToViewport") : JS.index("function closeModal")]
    assert "window.visualViewport" in fit
    assert "--note-vh" in fit
    assert 'vv.addEventListener("resize", fit)' in fit
    assert "var(--note-vh" in CSS


def test_the_chrome_scrolls_away_rather_than_being_hidden() -> None:
    """It was hidden and shown by a script watching the scroll direction, which
    brought it back on any upward movement -- "it keeps popping up and down on
    the screen ... they should only appear at the very top of a note, not just
    on move up. It should just scroll away not pop."

    So the header and the title are inside the scrolling area and simply scroll,
    and nothing watches anything. Only the toolbar is pinned.
    """
    assert "is-chrome-hidden" not in CSS
    assert "is-chrome-hidden" not in JS
    assert "wireChromeHiding" not in JS

    # Inside the scroller, above the body.
    scroll_open = MODAL.index('<div class="note-modal-scroll"')
    assert MODAL.index('class="note-modal-titlebar"') > scroll_open
    assert MODAL.index("note-modal-title") > scroll_open
    assert MODAL.index("fields.toolbar(hint=False)") > scroll_open

    # The title row must NOT be sticky at any width -- slice 17A folded the
    # old header (which this used to check a phone override un-stuck) into
    # the title row itself, and its base rule never claims position: sticky
    # in the first place, so there is nothing left to override.
    tb = CSS.index(".note-modal-titlebar {")
    assert "position: sticky" not in CSS[tb : tb + 200]

    # The toolbar is the one thing that stays put.
    phone_toolbar = CSS[CSS.index(".note-toolbar {\n    position: sticky") :].split("}")[0]
    assert "top: 0" in phone_toolbar
    assert "background:" in phone_toolbar   # or the text scrolls under it


def test_turning_a_format_off_walks_the_caret_out_of_it() -> None:
    """"It'll show off but when I start typing the button retriggers and
    strikes it." With the caret still inside the <s>, "off" is a promise the
    browser keeps only until something disturbs its typing style."""
    body = JS[JS.index("function stepOutOfInline") : JS.index("// Park the caret at the end")]
    # A zero-width space, because an empty text node is not a position the
    # engine respects -- the next character is absorbed back into the element.
    assert "\u200b" in body or "\u200B" in body
    assert "extractContents" in body
    # ...and it must never reach storage.
    serializer = Path("app/static/notes_serialize.js").read_text()
    assert "\\u200b" in serializer

    # Only when the intent was to turn something OFF. Pulled out of the
    # toolbar's own click handler into runFormatCommand (phase 91) so the
    # right-click formatting menu can run the exact same dispatch -- the
    # toolbar click handler now just calls it.
    click = JS[JS.index("var tool = e.target.closest") :][:300]
    assert "runFormatCommand(ed, tool.dataset.md)" in click
    run = JS[JS.index("function runFormatCommand") :][:700]
    assert "wasOn" in run and "stepOutOfInline(ed, STATE_TAGS[kind])" in run


# ------------------------------------------------------ Daily Wrap, retired


def test_the_wrap_section_is_gone_from_every_surface(client) -> None:
    assert client.get("/daily-wrap").status_code == 404
    for path in ("/", "/posts", "/notes"):
        assert "Daily Wrap" not in client.get(path).text


def test_the_wrap_api_is_gone(client) -> None:
    for path in ("/api/v1/wrap", "/api/v1/wrap/tracks", "/api/v1/wrap/profile"):
        assert client.get(path).status_code == 404, path
    assert client.post("/api/v1/wrap", json={"track": "msp"}).status_code in (404, 405)


def test_a_briefing_posted_the_new_way_replaces_rather_than_duplicates(client) -> None:
    """The contract the run relies on to retry safely, and the one thing the
    old `/wrap` endpoint did that a plain post would not: the same day posted
    twice is one briefing, not two."""
    body = {
        "title": "Morning briefing",
        "body": "## Findings\n\n### Something happened",
        "tags": ["research-run", "msp"],
        "source": "dailywrap-scout",
        "external_id": "wrap:msp:2026-08-16",
    }
    first = client.post("/api/v1/posts", json=body)
    assert first.status_code == 201

    body["title"] = "Morning briefing, rewritten"
    again = client.post("/api/v1/posts", json=body)
    assert again.status_code == 200, "a repeat must update in place, not create"

    filed = client.get("/api/v1/posts?tag=research-run").json()
    assert len(filed) == 1
    assert filed[0]["title"] == "Morning briefing, rewritten"


def test_the_docs_send_a_research_run_to_posts_now(client) -> None:
    docs = client.get("/api-docs.md").text
    assert "briefing:<track>:<date>" in docs
    assert "/api/v1/wrap" not in docs
