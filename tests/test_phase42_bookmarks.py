"""Bookmarks: a wall of places, edited on one screen and saved in one write.

The interesting half is save_all(), which is a RECONCILE rather than an append:
it receives the tree the editor is showing and makes the database match it.
Everything that could go wrong with that is here -- rows matched by id so a star
survives a rename, rows absent from the payload deleted so the × means
something, and unfinished rows dropped quietly while a bad LINK is refused
loudly.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.models import Bookmark, BookmarkCategory
from app.services import bookmarks as svc

TILE = Path("app/templates/partials/bookmark_tile.html").read_text()
BM_JS = Path("app/static/bookmarks.js").read_text()


@pytest.fixture(autouse=True)
def empty_wall(client, session):
    """One database for the whole suite, so each test starts from nothing --
    otherwise the tests that count rows count the previous test's as well."""
    session.query(Bookmark).delete()
    session.query(BookmarkCategory).delete()
    session.commit()
    yield
    session.rollback()


def _save(client, payload):
    return client.post("/ui/bookmarks/save", json=payload, headers={"HX-Request": "true"})


def _tree(name="Home", marks=None):
    return [{"id": None, "name": name, "bookmarks": marks or []}]


@pytest.fixture
def wall(client, session):
    """Two categories, three tiles, one of them a value."""
    _save(client, [
        {"id": None, "name": "Home", "bookmarks": [
            {"id": None, "name": "Router", "url": "http://10.11.12.1"},
            {"id": None, "name": "NAS IP", "info": "10.11.12.20"},
        ]},
        {"id": None, "name": "Media", "bookmarks": [
            {"id": None, "name": "Plex", "url": "https://plex.tv"},
        ]},
    ])
    session.expire_all()
    return svc.list_grouped(session)


# ------------------------------------------------------------------- saving


def test_a_tree_is_saved_in_order(client, session, wall):
    assert [c["name"] for c in wall] == ["Home", "Media"]
    assert [b["name"] for b in wall[0]["bookmarks"]] == ["Router", "NAS IP"]


def test_a_link_and_a_value_are_never_both(client, session, wall):
    router = wall[0]["bookmarks"][0]
    nas = wall[0]["bookmarks"][1]
    assert router["url"] and not router["info"]
    assert nas["info"] and not nas["url"]


def test_a_row_sent_with_both_is_stored_as_a_link(client, session):
    """Two tiles wearing one coat: it would render as a link and copy as a
    value. The link wins because that is what the checkbox was not ticked for."""
    _save(client, _tree(marks=[
        {"id": None, "name": "Both", "url": "https://a.test", "info": "10.0.0.1"},
    ]))
    session.expire_all()
    b = svc.list_grouped(session)[0]["bookmarks"][0]
    assert b["url"] == "https://a.test"
    assert b["info"] is None


def test_the_hostname_is_computed_for_the_second_line(client, session, wall):
    assert wall[1]["bookmarks"][0]["hostname"] == "plex.tv"


def test_a_value_tile_gets_the_hash_monogram(client, session, wall):
    assert wall[0]["bookmarks"][1]["mono"] == "#"
    assert wall[0]["bookmarks"][0]["mono"] == "R"


# ------------------------------------------------------- dropped vs refused


@pytest.mark.parametrize("row", [
    {"id": None, "name": "", "url": "https://a.test"},          # no name
    {"id": None, "name": "Nothing", "url": "", "info": ""},     # no destination
])
def test_an_unfinished_row_is_dropped_quietly(client, session, row):
    """The editor always has a blank row waiting at the bottom. An unfinished
    one is not an error worth a dialog."""
    r = _save(client, _tree(marks=[row, {"id": None, "name": "Good", "url": "https://b.test"}]))
    assert r.status_code == 200
    session.expire_all()
    assert [b["name"] for b in svc.list_grouped(session)[0]["bookmarks"]] == ["Good"]


def test_a_category_with_no_name_takes_its_rows_with_it(client, session):
    r = _save(client, [{"id": None, "name": "  ", "bookmarks": [
        {"id": None, "name": "Orphan", "url": "https://a.test"},
    ]}])
    assert r.status_code == 200
    session.expire_all()
    assert svc.list_grouped(session) == []


@pytest.mark.parametrize("bad", [
    "javascript:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "  JavaScript:alert(1)",
    "file:///etc/passwd",
])
def test_a_link_that_is_not_http_is_refused_by_name(client, session, bad):
    """These are rendered as real anchors on a page clicked without reading."""
    r = _save(client, _tree(marks=[{"id": None, "name": "Evil", "url": bad}]))
    assert r.status_code == 400
    assert "Evil" in r.text
    session.expire_all()
    assert svc.list_grouped(session) == []


def test_a_refused_save_changes_nothing(client, session, wall):
    r = _save(client, [
        {"id": None, "name": "Home", "bookmarks": [
            {"id": None, "name": "Evil", "url": "javascript:alert(1)"},
        ]},
    ])
    assert r.status_code == 400
    session.expire_all()
    # The whole write is rolled back, not half-applied.
    assert [c["name"] for c in svc.list_grouped(session)] == ["Home", "Media"]


def test_two_categories_with_one_name_are_refused(client, session):
    r = _save(client, [
        {"id": None, "name": "Home", "bookmarks": []},
        {"id": None, "name": "Home", "bookmarks": []},
    ])
    assert r.status_code == 400
    assert "two categories" in r.text


# ------------------------------------------------------------- reconciling


def test_an_edit_keeps_the_row_it_edits(client, session, wall):
    """Matched by id, so the row is UPDATED rather than replaced -- which is
    what lets a star and a created_at survive a rename."""
    router = wall[0]["bookmarks"][0]
    svc.set_starred(session, router["id"], True)
    session.commit()

    _save(client, [{"id": wall[0]["id"], "name": "Home", "bookmarks": [
        {"id": router["id"], "name": "The Router", "url": "http://10.11.12.1"},
    ]}])
    session.expire_all()

    again = svc.list_grouped(session)[0]["bookmarks"][0]
    assert again["id"] == router["id"]
    assert again["name"] == "The Router"
    assert again["starred"] is True


def test_a_bookmark_can_move_to_another_category_and_keep_its_star(client, session, wall):
    plex = wall[1]["bookmarks"][0]
    svc.set_starred(session, plex["id"], True)
    session.commit()

    _save(client, [
        {"id": wall[0]["id"], "name": "Home", "bookmarks": [
            {"id": plex["id"], "name": "Plex", "url": "https://plex.tv"},
        ]},
        {"id": wall[1]["id"], "name": "Media", "bookmarks": []},
    ])
    session.expire_all()

    moved = svc.list_grouped(session)[0]["bookmarks"][0]
    assert moved["id"] == plex["id"]
    assert moved["starred"] is True
    assert svc.list_grouped(session)[1]["bookmarks"] == []


def test_a_row_left_out_is_deleted(client, session, wall):
    """What makes the × in the editor mean anything."""
    _save(client, [{"id": wall[0]["id"], "name": "Home", "bookmarks": [
        {"id": wall[0]["bookmarks"][0]["id"], "name": "Router", "url": "http://10.11.12.1"},
    ]}])
    session.expire_all()
    assert session.get(Bookmark, wall[0]["bookmarks"][1]["id"]) is None
    assert session.get(BookmarkCategory, wall[1]["id"]) is None


def test_removing_a_category_removes_what_was_in_it(client, session, wall):
    plex_id = wall[1]["bookmarks"][0]["id"]
    _save(client, [{"id": wall[0]["id"], "name": "Home", "bookmarks": []}])
    session.expire_all()
    assert session.get(Bookmark, plex_id) is None


def test_reordering_sticks(client, session, wall):
    _save(client, [
        {"id": wall[1]["id"], "name": "Media", "bookmarks": [
            {"id": wall[1]["bookmarks"][0]["id"], "name": "Plex", "url": "https://plex.tv"},
        ]},
        {"id": wall[0]["id"], "name": "Home", "bookmarks": [
            {"id": wall[0]["bookmarks"][1]["id"], "name": "NAS IP", "info": "10.11.12.20"},
            {"id": wall[0]["bookmarks"][0]["id"], "name": "Router", "url": "http://10.11.12.1"},
        ]},
    ])
    session.expire_all()
    now = svc.list_grouped(session)
    assert [c["name"] for c in now] == ["Media", "Home"]
    assert [b["name"] for b in now[1]["bookmarks"]] == ["NAS IP", "Router"]


def test_saving_the_same_tree_twice_does_not_duplicate_it(client, session, wall):
    """The editor stays open after a save, so the second Save sends the ids the
    first one handed back. Without those ids everything would be filed twice --
    which is why the save response carries the editor as well as the wall."""
    saved = _save(client, [
        {"id": c["id"], "name": c["name"], "bookmarks": [
            {"id": b["id"], "name": b["name"], "url": b["url"], "info": b["info"]}
            for b in c["bookmarks"]
        ]}
        for c in wall
    ])
    assert saved.status_code == 200
    session.expire_all()
    assert len(svc.list_grouped(session)) == 2
    assert session.query(Bookmark).count() == 3

    # And the response really does carry both, with ids on the editor rows.
    assert 'id="bm-wall"' in saved.text
    assert "data-bm-editor" in saved.text
    assert re.search(r'data-bm-row data-id="\d+"', saved.text)


# ---------------------------------------------------------------- starring


def test_starring_is_a_toggle(client, session, wall):
    plex = wall[1]["bookmarks"][0]["id"]
    client.post(f"/ui/bookmarks/{plex}/star", headers={"HX-Request": "true"})
    session.expire_all()
    assert [b["name"] for b in svc.starred(session)] == ["Plex"]

    client.post(f"/ui/bookmarks/{plex}/star", headers={"HX-Request": "true"})
    session.expire_all()
    assert svc.starred(session) == []


def test_starring_something_that_is_gone_is_a_404(client, wall):
    assert client.post("/ui/bookmarks/999999/star",
                       headers={"HX-Request": "true"}).status_code == 404


def test_starred_come_back_in_page_order(client, session, wall):
    for c in wall:
        for b in c["bookmarks"]:
            svc.set_starred(session, b["id"], True)
    session.commit()
    assert [b["name"] for b in svc.starred(session)] == ["Router", "NAS IP", "Plex"]


# -------------------------------------------------------------- the page


def test_the_page_renders_the_wall(client, wall):
    html = client.get("/bookmarks").text
    assert 'id="bm-wall"' in html
    assert "Router" in html and "Plex" in html
    assert "data-bm-search" in html


def test_an_empty_wall_says_what_to_do(client):
    html = client.get("/bookmarks").text
    assert "No bookmarks yet" in html


def test_bookmarks_is_in_the_sidebar_between_weather_and_posts(client):
    html = client.get("/notes").text
    assert html.index("Weather") < html.index("Bookmarks") < html.index("Posts")


def test_a_link_tile_cannot_reach_back_through_the_opener():
    """target=_blank without rel=noopener leaves the new page able to navigate
    the tab it came from."""
    assert 'rel="noopener noreferrer"' in TILE
    assert 'target="_blank"' in TILE


def test_a_value_tile_is_not_a_link(client, session, wall):
    """It copies; it does not go anywhere. An <a href> that swallowed its own
    click would be a link that lies about being one."""
    html = client.get("/bookmarks").text
    assert 'data-bm-copy="10.11.12.20"' in html
    assert '<a class="bm-tile" href="10.11.12.20"' not in html


def test_a_bookmark_named_like_markup_is_escaped(client, session):
    _save(client, _tree(name="Scripts", marks=[
        {"id": None, "name": "<script>alert(1)</script>", "url": "https://a.test"},
    ]))
    html = client.get("/bookmarks").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_the_page_submits_no_real_form(client, wall):
    """Plain HTTP: a genuine form submission makes the browser interrupt with a
    security warning first. tests/test_phase18 sweeps for this too."""
    html = client.get("/bookmarks").text
    assert "<form" not in html


# ------------------------------------------------------------ the client


def test_copying_falls_back_on_an_insecure_origin():
    """navigator.clipboard needs a secure context, and this dashboard is served
    over plain HTTP and never getting a certificate -- so the fallback is the
    path that actually runs here."""
    assert "isSecureContext" in BM_JS
    assert "execCommand" in BM_JS
    assert "window.prompt" in BM_JS


def test_collapsed_groups_are_remembered():
    """The app this borrows from forgot on every re-render, which on a page
    that re-renders when you star something means it never held."""
    assert "lifedash_bm_collapsed" in BM_JS
    assert "htmx:afterSettle" in BM_JS


def test_only_the_handle_is_draggable():
    """So the text in a row stays selectable."""
    assert "data-bm-row-handle" in BM_JS
    assert 'draggable="true"' in BM_JS


def test_a_refused_save_keeps_what_was_typed():
    assert "res.ok" in BM_JS
    assert "status(text" in BM_JS


# ------------------------------------ what the browser found, and nothing else


def test_a_filtered_out_tile_is_actually_hidden():
    """The UA stylesheet's `[hidden] { display: none }` loses to ANY author
    display rule, so `.bm-slot { display: block }` quietly cancelled it and a
    tile the filter had rejected stayed on screen. Third time this exact
    collision has bitten this app -- the context menu and the file list were
    the other two."""
    import re

    css = re.sub(r"/\*.*?\*/", "", Path("app/static/app.css").read_text(), flags=re.S)

    # Anything the filter hides with .hidden, that also carries a display of
    # its own, needs the guard. .bm-group has no display rule, so the UA one
    # still reaches it -- it is listed anyway because giving it one later is
    # exactly how this comes back.
    hidden_by_js = (".bm-slot", ".bm-group")
    for selector in hidden_by_js:
        sets_display = re.search(re.escape(selector) + r"\s*\{[^}]*display:\s*(?!none)", css)
        if sets_display:
            assert f"{selector}[hidden]" in css, (
                f"{selector} sets a display, so [hidden] no longer hides it"
            )


def test_the_editors_controls_do_not_scroll_away():
    """With five categories and thirty-five bookmarks the panel is taller than
    any screen. Save used to go with the content, which reads exactly like
    editing not working: you change a field, look for Save, and there isn't
    one."""
    import re

    css = re.sub(r"/\*.*?\*/", "", Path("app/static/app.css").read_text(), flags=re.S)
    panel = re.search(r"\.bm-modal-panel\s*\{([^}]*)\}", css)
    assert panel and "max-height" in panel.group(1)
    assert "flex-direction: column" in panel.group(1)

    rows = re.search(r"\.bm-editor\s*\{([^}]*)\}", css)
    assert rows, "the rows need a scroller of their own"
    assert "overflow-y: auto" in rows.group(1)
    # A flex item will not shrink below its content without this, so the panel
    # grows past its own max-height instead of scrolling.
    assert "min-height: 0" in rows.group(1)

    for part in (r"\.bm-modal-head", r"\.bm-modal-foot"):
        rule = re.search(part + r"\s*\{([^}]*)\}", css)
        assert rule and "flex: none" in rule.group(1), f"{part} can still be squeezed"


def test_a_hovered_tile_is_not_clipped_along_its_top():
    """The grid clips to animate the collapse, and a tile lifts 2px on hover --
    so every tile in the top row lost its top edge."""
    import re

    css = re.sub(r"/\*.*?\*/", "", Path("app/static/app.css").read_text(), flags=re.S)
    grid = re.search(r"\.bm-group \.bm-grid\s*\{([^}]*)\}", css)
    assert grid
    assert "overflow: hidden" in grid.group(1)
    assert "padding: 4px" in grid.group(1) and "margin: -4px" in grid.group(1), \
        "the lift has nowhere to go inside a clipped box"


def test_the_star_sits_on_the_tile_not_off_its_corner():
    import re

    css = re.sub(r"/\*.*?\*/", "", Path("app/static/app.css").read_text(), flags=re.S)
    star = re.search(r"\.bm-star\s*\{([^}]*)\}", css)
    assert star
    assert "top: -" not in star.group(1) and "right: -" not in star.group(1)
    assert "translateY(-50%)" in star.group(1)
