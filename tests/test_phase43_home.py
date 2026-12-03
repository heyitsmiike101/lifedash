"""The homepage: a card per section, and a way into each.

It used to stack the sections' real page bodies, which made it a second copy of
the app you scrolled past to reach the app. The contract now is narrower and
stricter: every card is a summary with a link, no card may take the page down,
and the squares are links to the THING rather than to the page it lives on --
which is what ?note= exists for.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services import bookmarks as bm_svc
from app.models import Bookmark, BookmarkCategory

# The weather card moved into its own partial; the layout and the card are one
# page as far as these markup checks go.
HOME = (
    Path("app/templates/overview.html").read_text()
    + Path("app/templates/partials/home_weather_card.html").read_text()
)
SIDEBAR = Path("app/templates/_sidebar.html").read_text()
# The comments explain the traps these tests check for, in the words the tests
# grep for -- so the markup has to be read without them.
HOME_MARKUP = re.sub(r"\{#.*?#\}", "", HOME, flags=re.S)
HOME_CSS = re.sub(r"/\*.*?\*/", "", Path("app/static/app.css").read_text(), flags=re.S)


def _note(client, body, title=""):
    client.post("/ui/notes", data={"title": title, "body": body})
    return client.get("/api/v1/notes").json()[0]


@pytest.fixture(autouse=True)
def clean_bookmarks(client, session):
    session.query(Bookmark).delete()
    session.query(BookmarkCategory).delete()
    session.commit()
    yield
    session.rollback()


# --------------------------------------------------------------- every card


def test_the_homepage_renders_with_nothing_in_it(client):
    """A brand-new install is the state this page is least tested in and most
    likely to be seen in first."""
    r = client.get("/")
    assert r.status_code == 200
    assert "home-layout" in r.text


def test_each_card_says_what_to_do_when_it_is_empty(client, session):
    html = client.get("/").text
    assert "Star a bookmark" in html
    # Every empty card is a sentence, never a blank box.
    assert html.count("home-empty") >= 1


def test_a_starred_bookmark_appears_on_the_homepage(client, session):
    client.post("/ui/bookmarks/save", headers={"HX-Request": "true"}, json=[
        {"id": None, "name": "Home", "bookmarks": [
            {"id": None, "name": "Router", "url": "http://10.11.12.1"},
            {"id": None, "name": "Plex", "url": "https://plex.tv"},
        ]},
    ])
    session.expire_all()
    router = bm_svc.list_grouped(session)[0]["bookmarks"][0]
    bm_svc.set_starred(session, router["id"], True)
    session.commit()

    html = client.get("/").text
    assert "Router" in html
    assert "Plex" not in html, "only the starred ones belong here"


def test_the_homepage_star_is_not_a_control(client, session):
    """This card IS the starred ones. A button that empties the thing you are
    looking at belongs where the decision is made."""
    client.post("/ui/bookmarks/save", headers={"HX-Request": "true"}, json=[
        {"id": None, "name": "Home", "bookmarks": [
            {"id": None, "name": "Router", "url": "http://10.11.12.1"},
        ]},
    ])
    session.expire_all()
    b = bm_svc.list_grouped(session)[0]["bookmarks"][0]
    bm_svc.set_starred(session, b["id"], True)
    session.commit()

    html = client.get("/").text
    assert "Router" in html
    assert "/star" not in html


def test_the_weather_card_is_polled(client):
    """This page is the one most likely to be left open all day."""
    html = client.get("/").text
    assert 'id="storm-banner-slot"' in html
    assert 'hx-trigger="every 300s"' in html


def test_no_number_on_the_page_is_rendered_unguarded():
    """`high` is None on today once the high has passed, and `current` is None
    whenever the hourly fetch failed -- both real states, both a 500 if a
    filter like `round` is handed one."""
    assert HOME_MARKUP.count("is not none") >= 4


def test_the_rain_chance_uses_bracket_notation():
    """"pop" is a real dict METHOD, so df.current.pop resolves to that bound
    method rather than the key -- and renders "<built-in method pop …>% rain"
    without ever raising. The same trap is documented in
    partials/daily_forecast_strip.html, which is where it was found first."""
    assert "df.current['pop']" in HOME_MARKUP
    assert "df.current.pop" not in HOME_MARKUP


def test_the_homepage_submits_no_real_form(client):
    assert "<form" not in client.get("/").text


# ------------------------------------------------------------- the sidebar


def test_the_homepage_is_not_a_row_in_the_rail(client, session):
    # Files only earns a row once a NAS is configured (see
    # test_phase93_trash_and_hidden_files.py) -- a host is saved here, and
    # cleaned up after, so this test keeps checking the other five rows
    # rather than becoming a false negative on a fresh install.
    from app.models import KVSetting
    from app.services import files as files_svc

    files_svc.save_host(
        session, name="Rail Check NAS", host="railcheck.test", share="media",
        username="lifedash", password="hunter2",
    )
    session.commit()
    try:
        html = client.get("/notes").text
        rail = html[html.index('class="sidebar"'):html.index("</nav>")]
        assert 'data-slug="overview"' not in rail
        for slug in ("weather", "bookmarks", "posts", "notes", "files", "settings"):
            assert f'data-slug="{slug}"' in rail
    finally:
        for key in (files_svc.CONFIG_KEY, files_svc.SECRET_KEY):
            row = session.get(KVSetting, key)
            if row is not None:
                session.delete(row)
        session.commit()


def test_the_title_is_the_way_back(client):
    assert '<div class="brand"><a href="/">' in client.get("/notes").text


def test_the_overview_row_still_exists(client, session):
    """Settings' menu order is built from the section rows, so deleting this
    one would be a bigger change than hiding it from the rail."""
    from app.models import Section
    from sqlalchemy import select

    assert session.scalar(select(Section).where(Section.slug == "overview")) is not None


# ------------------------------------------------------------- deep links


def test_a_note_can_be_opened_by_id(client):
    note = _note(client, "open me from the homepage", title="Deep link")
    html = client.get("/notes", params={"note": note["id"]}).text
    assert "data-note-modal" in html
    assert f'data-note-id="{note["id"]}"' in html
    assert "open me from the homepage" in html


def test_the_notes_page_without_a_note_opens_nothing(client):
    html = client.get("/notes").text
    assert "data-note-modal" not in html


def test_a_link_to_a_note_that_is_gone_still_opens_the_page(client):
    """The link is simply older than the note. The page it lived on is still
    the right answer, and a 404 would be a dead end with nothing on it."""
    r = client.get("/notes", params={"note": 999999})
    assert r.status_code == 200
    assert "data-note-modal" not in r.text


def test_an_archived_note_is_not_opened_by_a_stale_link(client):
    note = _note(client, "archived note body", title="Gone")
    client.post(f"/ui/notes/{note['id']}/delete", headers={"HX-Request": "true"})
    r = client.get("/notes", params={"note": note["id"]})
    assert r.status_code == 200
    assert "data-note-modal" not in r.text


def test_a_note_square_links_to_the_note_itself(client):
    _note(client, "square body here", title="Square")
    html = client.get("/").text
    assert 'href="/notes?note=' in html


def test_a_post_square_links_to_its_anchor(client):
    client.post("/api/v1/posts", json={
        "title": "Anchored", "body": "body", "external_id": "home-anchor-1",
    })
    home = client.get("/").text
    assert 'href="/posts?post=' in home

    feed = client.get("/posts").text
    assert 'id="post-' in feed


def test_a_hidden_tag_stays_off_the_homepage(client):
    """A tag kept off the wall that turned up on the front page would be the
    one place it was certain to be read over a shoulder."""
    _note(client, "quiet thing #private")
    client.post("/ui/settings/device", data={"hidden_note_tags": "private"})
    try:
        assert "quiet thing" not in client.get("/").text
    finally:
        client.post("/ui/settings/device", data={"hidden_note_tags": ""})


# ------------------------------------ what the browser found, and nothing else


def test_a_feed_row_is_one_link_with_no_nested_anchor(client):
    """A note's rendered markdown contains links -- every #tag is one -- and an
    <a> inside an <a> is illegal (the parser splits the outer one apart). The
    feed shows a plain-text excerpt inside a single row link instead."""
    _note(client, "a note with a #tag in it", title="Nested anchor check")
    html = client.get("/").text
    row_start = html.index('class="home-feed-row" href="/notes?note=')
    row = html[row_start:html.index("</a>", row_start)]
    assert "<a" not in row[1:]


def test_the_homepage_bookmark_grid_stands_on_its_own():
    """The Bookmarks page's grid is `.bm-group .bm-grid`, and there is no group
    on this page -- so the tiles here were a plain div's block children, one per
    row, however many columns the rule beside it asked for."""
    rule = re.search(r"\.home-bm\s*\{([^}]*)\}", HOME_CSS)
    assert rule
    assert "display: grid" in rule.group(1)
    assert "grid-template-columns" in rule.group(1)
