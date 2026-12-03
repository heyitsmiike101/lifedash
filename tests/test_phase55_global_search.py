"""Global search: the box the homepage was missing.

Notes has a search box, Posts has a search box, Bookmarks has a filter box --
three boxes on three pages, and none of them answers "where did I see X"
without already knowing which page to check first. GET /ui/search is a thin
fan-out over the three services' own search functions; the tests here are
mostly about the fan-out's edges -- the empty query, the no-hits state, the
link shape of each kind of hit, and the fact that a bookmark's info tile stays
a button rather than becoming a link.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import Note, Post
from app.services import bookmarks as bm_svc

HOME = Path("app/templates/overview.html").read_text()


@pytest.fixture(autouse=True)
def _empty_slate(client, session):
    """The `client` fixture is session-scoped over one database, so a note,
    post or bookmark left behind by another test file would otherwise show up
    as a false hit here. Wiped clean before and after each test -- the same
    shape test_phase42_bookmarks.py's `empty_wall` uses, extended to the two
    other tables this feature reads."""
    session.execute(delete(Note))
    session.execute(delete(Post))
    bm_svc.save_all(session, [])
    session.commit()
    yield
    session.execute(delete(Note))
    session.execute(delete(Post))
    bm_svc.save_all(session, [])
    session.commit()


def _note(client, body, title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/notes", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _post(client, body, title=None):
    payload = {"body": body}
    if title is not None:
        payload["title"] = title
    r = client.post("/api/v1/posts", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def _bookmark(session, name, *, url=None, info=None):
    mark = {"id": None, "name": name}
    mark["url"] = url or ""
    mark["info"] = info or ""
    bm_svc.save_all(session, [{"id": None, "name": "Search Test", "bookmarks": [mark]}])
    session.commit()
    session.expire_all()
    return bm_svc.list_grouped(session)[0]["bookmarks"][0]


def _search(client, q):
    return client.get("/ui/search", params={"q": q})


# --------------------------------------------------------------- the basics


def test_a_marker_in_all_three_returns_all_three_groups(client, session):
    marker = "xyzzy-marker"
    note = _note(client, f"a note about {marker}")
    post = _post(client, f"a post about {marker}")
    bm = _bookmark(session, f"Bookmark {marker}", url="https://example.test/thing")

    html = _search(client, marker).text
    assert "Notes" in html and "Posts" in html and "Bookmarks" in html
    assert f'href="/notes?note={note["id"]}"' in html
    assert f'href="/posts#post-{post["id"]}"' in html
    assert f'href="{bm["url"]}"' in html


def test_an_empty_query_returns_an_empty_body(client):
    r = _search(client, "")
    assert r.text == ""
    assert r.content == b""


def test_a_query_with_no_hits_says_so_with_the_query_escaped(client):
    r = _search(client, "<script>alert(1)</script>")
    assert "Nothing matches" in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text
    assert "<script>alert(1)</script>" not in r.text


def test_an_info_bookmark_is_a_copy_button_not_a_link(client, session):
    marker = "copytile-marker"
    _bookmark(session, f"IP {marker}", info="10.20.30.40")

    html = _search(client, marker).text
    assert 'class="gs-hit gs-hit-copy" data-bm-copy="10.20.30.40"' in html
    assert f'href="10.20.30.40"' not in html


def test_a_note_with_no_title_still_shows_up(client):
    marker = "untitled-marker"
    note = _note(client, f"just a body, no title, mentioning {marker}")

    html = _search(client, marker).text
    assert f'href="/notes?note={note["id"]}"' in html


def test_a_bare_note_id_finds_the_note(client):
    note = _note(client, "some ordinary note body", title="Findable")
    html = _search(client, f"#{note['id']}").text
    assert f'href="/notes?note={note["id"]}"' in html


def test_the_homepage_wires_the_input_to_ui_search(client):
    html = client.get("/").text
    assert 'hx-get="/ui/search"' in html


def test_a_group_with_no_hits_is_not_rendered(client):
    marker = "notesonly-marker"
    _note(client, f"only a note mentions {marker}")

    html = _search(client, marker).text
    assert "Notes" in html
    # BRIEF_10I item 2: these headings moved from h3 to h2 (the panel's
    # nearest heading above is the page's own h1, so h3 skipped a level).
    assert "<h2>Posts</h2>" not in html
    assert "<h2>Bookmarks</h2>" not in html


def test_search_respects_what_this_device_hides(client):
    """The device view's promise is "out of sight on this device". A search
    hit breaks that exactly as thoroughly as a tile would -- the wall filters
    these, so the search box on the same screen has to."""
    note = client.post("/api/v1/notes", json={
        "title": "quiet zebra note", "body": "zebra", "tags": ["hidemedevice"],
    }).json()
    try:
        # Cookie-scoped, exactly how Settings saves it for this browser.
        client.post("/ui/settings/device",
                    data={"hidden_note_tags": "hidemedevice"},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=zebra", headers={"HX-Request": "true"})
        assert "quiet zebra note" not in r.text
        # And the setting hides, it does not delete: the same search with the
        # device view cleared finds it again.
        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})
        r = client.get("/ui/search?q=zebra", headers={"HX-Request": "true"})
        assert "quiet zebra note" in r.text
    finally:
        client.post("/ui/settings/device", data={"hidden_note_tags": ""},
                    headers={"HX-Request": "true"})
        client.delete(f"/api/v1/notes/{note['id']}")
