"""The note's own number, where you can see it.

Two places, both without a visible label: bottom right of the tile, and (as
of slice 17A) inside the editor's own "..." menu, right after the "#N ·
edited ..." status line.

On the tile the placement is `margin-left: auto` in a wrapping flex row. In
the editor's menu it is a plain DOM-order thing now -- the status line comes
first because it is not a menuitem, and the id/copy-link button (a real
menuitem) follows it; neither fights the other for space the way they once
did in a horizontal header built from two auto margins.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_TILE = (_ROOT / "app" / "templates" / "partials" / "note_tile.html").read_text()
_MODAL = (_ROOT / "app" / "templates" / "partials" / "note_editor_modal.html").read_text()
_CSS = (_ROOT / "app" / "static" / "app.css").read_text()


def _note(client, **kw):
    body = {"title": "id test", "body": "some words"}
    body.update(kw)
    return client.post("/api/v1/notes", json=body).json()


# --------------------------------------------------------------- the tile


def test_the_tile_shows_the_number(client):
    # It became a <button> in phase 56 -- the number now copies its own deep
    # link on click -- but it is still the last thing in the footer, and it
    # still reads as plainly as "#47" before it was clickable.
    note = _note(client)
    html = client.get("/notes").text
    assert f'>#{note["id"]}</button>' in html
    client.delete(f"/api/v1/notes/{note['id']}")


def test_it_is_the_last_thing_in_the_footer(client):
    """Bottom right means last, and `margin-left: auto` does the rest. Being
    last in the DOM is what makes that push it to the end of the row."""
    foot = _TILE[_TILE.index('class="note-tile-foot"'):]
    foot = foot[:foot.index("</div>")]
    assert foot.rindex("note-id") > foot.rindex("note-when")
    assert foot.rindex("note-id") > foot.rindex("note-source")


def test_the_tile_number_is_pushed_right():
    rule = re.search(r"\.note-tile-foot \.note-id\s*\{([^}]*)\}", _CSS)
    assert rule and "margin-left: auto" in rule.group(1)


def test_it_carries_no_visible_label(client):
    note = _note(client)
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note["id"]}"'):]
    tile = tile[:tile.index("</article>")]
    for word in ("Note #", "note id", "ID:", "id:"):
        assert word not in tile, word
    client.delete(f"/api/v1/notes/{note['id']}")


def test_a_screen_reader_is_told_what_it_is(client):
    """Invisible, so it is not the label that was asked not to be there -- but
    a bare "#47" read aloud in a row that also holds #tags is indistinguishable
    from one of them. The label changed in phase 56 from naming the note to
    naming the click's effect, now that there is one: reading "Note 47" aloud
    on a control that actually copies a link would tell you what you're
    looking at but not what pressing it does."""
    note = _note(client)
    html = client.get("/notes").text
    assert f'aria-label="Copy a link to note {note["id"]}"' in html
    client.delete(f"/api/v1/notes/{note['id']}")


def test_it_is_not_a_tag(client):
    """A tag is a link that filters the wall. This is an identifier that, as
    of phase 56, copies its own deep link -- so it IS clickable now, which is
    exactly why the two things it must not share still matter: no href (it
    never navigates) and no tag-chip class (it never looks like one)."""
    note = _note(client, tags=["realtag"])
    html = client.get("/notes").text
    tile = html[html.index(f'id="note-{note["id"]}"'):]
    tile = tile[:tile.index("</article>")]

    marker = f'#{note["id"]}</button>'
    btn_start = tile.rindex("<button", 0, tile.index(marker))
    assert "href" not in tile[btn_start:tile.index(marker)]
    assert "note-tile-tag" not in tile[btn_start:tile.index(marker)]
    client.delete(f"/api/v1/notes/{note['id']}")


# -------------------------------------------------------------- the editor


def test_the_editor_shows_the_number(client):
    # Slice 17A: the number itself moved to the menu's own read-only header
    # line ("#N * edited ...") -- the button phase 56 made of it (still
    # there, see test_phase56_note_link.py) reads "Copy link" now instead of
    # a second bare "#N", so this no longer looks for the number ON a
    # button.
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    assert f'>#{note["id"]} &middot; edited' in html
    client.delete(f"/api/v1/notes/{note['id']}")


def test_it_comes_right_after_the_status_line_in_the_menu():
    """Slice 17A moved both into the note's own "..." menu (the owner's own
    words: "put the note number and the last edited in there as well"). The
    read-only "#47 · edited ..." line comes first (it is not a menuitem, so
    it can never be the thing arrow keys land on); the id/copy-link button --
    today's data-note-link behaviour, just relocated -- follows right after."""
    menu = _MODAL[_MODAL.index("data-note-modal-menu-list"):]
    assert menu.index("data-note-modal-status") < menu.index("note-modal-id")


def test_it_carries_no_layout_hooks_left_over_from_the_old_header():
    """It used to need `flex: 0 0 auto` to hold its ground beside the colour
    dots in a horizontal header that pushed things around with auto margins.
    As a plain block menu item now (.notes-menu-item handles the layout),
    it needs no flex properties of its own."""
    rule = re.search(r"\.note-modal-id\s*\{([^}]*)\}", _CSS)
    assert rule and "flex" not in rule.group(1)


def test_the_editor_number_carries_no_visible_label(client):
    note = _note(client)
    html = client.post(f"/ui/notes/{note['id']}/editing", headers={"HX-Request": "true"}).text
    menu = html[html.index("data-note-modal-menu-list") : html.index("note-modal-history")]
    assert "Note #" not in menu
    assert f'#{note["id"]}' in menu
    client.delete(f"/api/v1/notes/{note['id']}")
