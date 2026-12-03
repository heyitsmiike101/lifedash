"""Slice 17G: the Lists homepage card, and Lists in the global search box.

The homepage card (partials/home_lists_card.html + GET /ui/home/lists-card,
see ui_home_lists_card in ui.py) copies home_projects_card.html's own
pattern: open boards (something still unchecked), name/kind badge/open-total,
capped at six, polled every 60s. Search (/ui/search) gains a "Lists" group
for a board hit by name and an item hit by ITS name, both landing on the
board (`/lists?board=N`) -- see ui_global_search's own comment on why
neither carries a page anchor of its own.

The homepage card caps at six boards in POSITION order, and the earlier
17E/17F/17G test modules (178-180) leave boards behind on the shared test
database -- exactly the kind of cross-module leak tests/conftest.py already
warns about for API keys. `_clear_all_boards` below is this module's own
version of that same courtesy: every test here starts from "no lists exist"
and leaves none behind, so a board named literally "<script>...</script>"
(the escaping test) never lingers to become a false hit in some other
module's own search test.
"""

from __future__ import annotations

import re

import pytest


def _clear_all_boards():
    from app.db import SessionLocal
    from app.services import lists as lists_svc

    s = SessionLocal()
    try:
        for archived in (False, True):
            for b in lists_svc.list_boards(s, archived=archived):
                lists_svc.delete_board(s, b)
        s.commit()
    finally:
        s.close()


@pytest.fixture(autouse=True)
def _isolated_lists():
    _clear_all_boards()
    yield
    _clear_all_boards()


def _create_board(client, name, kind="todo"):
    r = client.post("/ui/lists", data={"name": name, "kind": kind}, follow_redirects=False)
    assert r.status_code in (303, 200)
    location = r.headers.get("location", "")
    m = re.search(r"board=(\d+)", location)
    assert m, f"no board id in redirect: {location!r}"
    return int(m.group(1))


def _add_item(client, board_id, name):
    r = client.post(f"/ui/lists/{board_id}/items", data={"name": name})
    assert r.status_code == 200


def test_the_home_card_renders_an_open_board_with_its_counts(client):
    board_id = _create_board(client, "Home Card Groceries", kind="shopping")
    _add_item(client, board_id, "milk")
    _add_item(client, board_id, "bread")
    html = client.get("/ui/home/feed").text
    assert "Home Card Groceries" in html
    assert "Shopping" in html
    assert "2 open" in html
    assert f'href="/lists?board={board_id}"' in html


def test_the_home_feed_still_lists_a_board_with_nothing_open(client):
    board_id = _create_board(client, "Fully Done Todo")
    _add_item(client, board_id, "one thing")
    # Find the item id via the board fragment, then check it off.
    r = client.get(f"/lists?board={board_id}")
    m = re.search(r'data-list-item="(\d+)"', r.text)
    assert m, "no item id in board fragment"
    item_id = m.group(1)
    client.post(f"/ui/lists/items/{item_id}/check", data={"checked": "1"})
    # The old card hid a finished board; the feed lists every live board.
    html = client.get("/ui/home/feed").text
    assert "Fully Done Todo" in html
    assert "0 open" in html


def test_the_home_feed_has_a_sentence_for_an_empty_feed(client, session):
    from app.services import recent as recent_svc
    from app.templating import templates
    html = templates.get_template("partials/home_feed.html").render(feed=[])
    assert "Nothing here yet" in html
    assert recent_svc.feed(session, kinds=set()) == []


def test_the_home_card_escapes_a_list_name(client):
    board_id = _create_board(client, "<script>alert(1)</script>")
    _add_item(client, board_id, "something to do")
    html = client.get("/ui/home/feed").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_the_home_card_is_hidden_when_the_section_is_hidden(client):
    board_id = _create_board(client, "Hidden Section Board")
    _add_item(client, board_id, "something")
    client.post("/ui/settings/device", data={"hidden_sections": ["lists"]})
    try:
        for path in ("/", "/ui/home/feed"):
            assert "Hidden Section Board" not in client.get(path).text
    finally:
        client.post("/ui/settings/device", data={"hidden_sections": []})


def test_the_home_card_appears_in_the_full_page_render(client):
    board_id = _create_board(client, "Full Page Board")
    _add_item(client, board_id, "something else")
    html = client.get("/").text
    assert 'href="/lists?board=' in html
    assert "Full Page Board" in html


def test_a_search_hit_for_an_item_name_lands_on_its_board(client):
    board_id = _create_board(client, "Search Target Board")
    _add_item(client, board_id, "unobtaniumwidget")
    r = client.get("/ui/search", params={"q": "unobtaniumwidget"})
    assert r.status_code == 200
    assert "unobtaniumwidget" in r.text
    assert f'href="/lists?board={board_id}"' in r.text
    assert "Search Target Board" in r.text


def test_a_search_hit_for_a_board_name(client):
    board_id = _create_board(client, "Uniquelynamedboard")
    r = client.get("/ui/search", params={"q": "Uniquelynamedboard"})
    assert r.status_code == 200
    assert "Uniquelynamedboard" in r.text
    assert f'href="/lists?board={board_id}"' in r.text
