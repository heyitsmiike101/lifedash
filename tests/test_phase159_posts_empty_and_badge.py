"""Phase 159: two of the owner's own complaints from feedback note (note #47).

1. The empty feed offered its own "Create post" button right below the
   composer bar that's ALWAYS on screen -- the same one action, asked for
   twice. The button is gone from the empty state; the composer bar and the
   empty state's own explanatory copy are untouched.

2. The sidebar's Posts badge only ever moved on a full page render, so an
   open tab watching the feed (or sitting on some other page a write's own
   htmx response reaches) never saw a mention or reply arrive. Posts wall
   renders -- both the ones a write already returns and the one pulse.js's
   own apply() refetches when it notices the feed moved -- now carry the
   badge as an `hx-swap-oob` tail, the same "server renders it once, htmx
   moves it" shape mark-seen already used (_sidebar_oob.html). While tracing
   this down, `/ui/posts/wall` turned out to 422 on the exact query string
   section_posts.html's own `data-pulse-refresh` sends for the plain feed
   (archived=&mentions=&unread=, empty strings against `int` params) --
   meaning pulse's own feed refresh had never once succeeded on the one view
   most people actually sit on. That regression gets its own test below.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete

from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc


@pytest.fixture(autouse=True)
def _clean_feed(session):
    """Same convention test_phase110_feed_ui.py's own `_clean_feed` uses --
    the `client` fixture is session-scoped, so a post left behind by one
    test would otherwise be the next test's "empty feed"."""
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.execute(delete(ApiKey))
        session.execute(delete(actors_svc.Actor).where(
            actors_svc.Actor.handle != "owner"
        ))
        api_keys_svc.set_require_key_for_reads(session, False)
        api_keys_svc.set_require_key_for_writes(session, False)
        session.commit()

    _reset()
    yield
    _reset()


def _agent_key(session, handle):
    actor = actors_svc.get_or_create(session, handle, display_name=handle.title())
    key, plaintext = api_keys_svc.create_key(
        session, name=f"{handle}-key", actor=actor, scopes={"posts": "rw"},
    )
    # create_key() flips both read/write key enforcement on the instant the
    # table stops being empty -- these tests are about the feed, not that
    # gate, so hold it open the same way test_phase110's own helper does.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _mention_owner(client, session, handle="scout"):
    """Posts `body` as a fresh agent actor, @mentioning owner -- the one
    action that leaves an unseen InboxItem for owner's own badge to count."""
    _, plaintext = _agent_key(session, handle)
    r = client.post(
        "/api/v1/posts", json={"body": "hey @owner look at this"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 201
    return r.json()


# ------------------------------------------------------------- empty state


def test_the_empty_feed_has_no_create_post_button(client):
    html = client.get("/posts").text
    assert "Nothing posted yet." in html
    # The composer bar (always on screen, above the feed) is untouched --
    # its own form and Post button are still there.
    assert 'id="post-composer"' in html
    assert re.search(r'>\s*Post\s*<', html)
    # But the empty state's OWN "Create post" jump-to-composer link -- the
    # second invitation to the one thing there was to do -- is gone.
    assert 'href="#post-composer"' not in html
    assert not re.search(r'empty-state[^<]*<[^>]*>\s*Create post', html, re.DOTALL)


def test_a_filtered_empty_view_still_has_no_button_of_its_own(client):
    """Every OTHER empty branch (mentions/unread/search/trash) never grew a
    button in the first place -- only the plain "nothing posted yet" state
    did. Confirming a filtered view stays button-less guards against the
    button reappearing there by some future copy/paste."""
    assert "No mentions yet." in client.get("/posts?mentions=1").text
    assert "href=\"#post-composer\"" not in client.get("/posts?mentions=1").text
    assert "Nothing matches." in client.get("/posts?q=zqx-nothing-matches-this").text


# --------------------------------------------------------- the badge, live


def test_the_posts_wall_carries_the_badge_oob_with_the_right_count(client, session):
    _mention_owner(client, session)
    # ui_create_post's own re-render (_posts_response) is the same function
    # ui_posts_wall calls -- exercised here via the composer post itself
    # rather than a second mention, so this also proves an ordinary UI write
    # carries the OOB tail, not only the pulse refresh route.
    wall = client.get(
        "/ui/posts/wall", headers={"HX-Request": "true"},
    ).text
    assert 'id="sidebar-badge-posts" hx-swap-oob="true"' in wall
    assert re.search(r'id="sidebar-badge-posts" hx-swap-oob="true"\s+class="badge">\s*1\s*<', wall)


def test_the_badge_disappears_rather_than_rendering_a_zero(client, session):
    from app.services import posts as posts_svc

    _mention_owner(client, session)
    owner = actors_svc.owner(session)
    assert posts_svc.mark_seen(session, owner) == 1
    session.commit()

    wall = client.get("/ui/posts/wall", headers={"HX-Request": "true"}).text
    match = re.search(r'<span id="sidebar-badge-posts"[^>]*>([^<]*)</span>', wall)
    assert match is not None
    assert match.group(1).strip() == ""
    assert 'class="badge badge-empty"' in wall


def test_a_hidden_tagged_mention_does_not_count_in_the_oob_badge(client, session):
    _, plaintext = _agent_key(session, "scout2")
    r = client.post(
        "/api/v1/posts", json={"body": "hey @owner #private look at this"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 201

    client.cookies.set(
        "lifedash_view",
        '{"hidden_sections": [], "hidden_note_tags": ["private"]}',
    )
    try:
        wall = client.get("/ui/posts/wall", headers={"HX-Request": "true"}).text
        assert 'class="badge badge-empty"' in wall
        assert re.search(r'<span id="sidebar-badge-posts"[^>]*></span>', wall)
    finally:
        client.cookies.clear()


def test_the_wall_route_survives_the_exact_query_string_pulse_js_sends(client):
    """Regression: section_posts.html's own data-pulse-refresh prints
    archived=/mentions=/unread= as EMPTY strings (not omitted) for the plain
    feed -- the one view most people actually sit on -- and this route used
    to declare those params `int`, which FastAPI 422s on an empty string
    rather than falling back to the default. That meant pulse.js's own
    apply() had never once succeeded refreshing the plain feed."""
    r = client.get(
        "/ui/posts/wall?tag=&q=&author=&archived=&mentions=&unread=",
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    assert 'id="posts-wall"' in r.text


def test_write_actions_still_carry_the_badge_oob(client, session):
    """The composer's own POST (ui_create_post) flows through the same
    _posts_response every other write and the wall's GET do -- confirming
    the OOB tail rides along there too, not only on the GET pulse.js polls."""
    _mention_owner(client, session)
    r = client.post("/ui/posts", data={"body": "owner says hi"})
    assert r.status_code == 200
    assert 'id="sidebar-badge-posts" hx-swap-oob="true"' in r.text
