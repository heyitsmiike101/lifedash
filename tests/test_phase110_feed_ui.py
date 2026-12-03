"""Phase 110: the social feed gets a UI.

Slice 2A (phase 109) built the API side of a Facebook-style feed -- replies,
reactions, @mentions, an inbox. This is the dashboard half: a composer that
always posts as the owner (the UI carries no key of its own), a reply box and
react buttons that swap only the card they're on, a thread view, the
Mentions-me/Unread/Author views onto the owner's own inbox, a live pulse, and the
sidebar badge and homepage pill that come along with it.

What's worth defending here is the same short list every UI slice defends:
that every write goes over htmx (never a real <form method="post">), that a
post/reply/reaction's markdown is escaped exactly the way Notes' and the
API's own already is, and that a device hiding a tag never sees a hidden
post reappear through one of this slice's new surfaces (the pulse, the
badge, the homepage card, search) even though the OLD ones already covered
the wall itself.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import delete

from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import posts as posts_svc


@pytest.fixture(autouse=True)
def _clean_feed(session):
    """Session-scoped `client`, so every write here would otherwise bleed
    into the next test -- same convention test_phase109_feed_api.py's own
    `_clean_feed` uses, for the same reason."""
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
    # create_key() flips BOTH read- and write-enforcement ON the instant the
    # api_key table was otherwise empty (see its own is_first_key check) --
    # and, since Phase 120, the write half does NOT turn itself back off
    # just because this test's own cleanup deletes the key. These tests are
    # about the feed UI, not read/write-gating, so both stay off here the
    # same way test_phase109_feed_api.py's own _key_for does.
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _post_id(html: str) -> str:
    return re.search(r'id="post-(\d+)"', html).group(1)


# -------------------------------------------------------------- composer


def test_composer_posts_as_owner(client):
    r = client.post("/ui/posts", data={"title": "Hello", "body": "hi there"})
    assert r.status_code == 200
    assert "posts-wall" in r.text
    assert "@owner" in r.text
    assert "hi there" in r.text

    post = client.get("/api/v1/posts").json()[0]
    assert post["author"]["handle"] == "owner"
    assert post["source"] == "owner"


def test_an_all_whitespace_body_is_a_quiet_noop(client):
    before = len(client.get("/api/v1/posts").json())
    r = client.post("/ui/posts", data={"body": "   "})
    assert r.status_code == 200
    after = len(client.get("/api/v1/posts").json())
    assert after == before


def test_the_composer_is_never_a_real_form(client):
    html = client.get("/posts").text
    assert 'id="post-composer"' in html
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)


def test_composer_preview_renders_through_the_same_gate_and_escapes(client):
    r = client.post("/ui/render", data={"markdown": "<script>alert(1)</script> **bold**"})
    assert r.status_code == 200
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text
    assert "<strong>bold</strong>" in r.text


# ---------------------------------------------------------------- replies


def test_reply_box_adds_a_reply_and_swaps_only_the_card(client):
    client.post("/ui/posts", data={"body": "root post"})
    root_html = client.get("/posts").text
    pid = _post_id(root_html)

    r = client.post(f"/ui/posts/{pid}/reply", data={"body": "a reply"})
    assert r.status_code == 200
    assert f'id="post-{pid}"' in r.text
    assert 'id="posts-wall"' not in r.text
    assert "a reply" in r.text

    thread = client.get(f"/api/v1/posts/{pid}/thread").json()
    assert len(thread) == 2
    assert thread[1]["parent_id"] == int(pid)


def test_thread_view_renders_every_depth(client):
    client.post("/ui/posts", data={"body": "root"})
    pid = _post_id(client.get("/posts").text)
    client.post(f"/ui/posts/{pid}/reply", data={"body": "level one"})
    all_posts = client.get("/api/v1/posts?roots_only=false").json()
    reply_id = next(p["id"] for p in all_posts if p.get("parent_id") == int(pid))
    client.post(f"/ui/posts/{reply_id}/reply", data={"body": "level two", "thread": "1"})

    thread_html = client.get(f"/posts?post={pid}").text
    assert "level one" in thread_html
    assert "level two" in thread_html
    assert "post-reply-level1" in thread_html
    assert "post-reply-level2" in thread_html


def test_a_replys_own_id_is_not_a_thread_url(client):
    client.post("/ui/posts", data={"body": "root"})
    pid = _post_id(client.get("/posts").text)
    client.post(f"/ui/posts/{pid}/reply", data={"body": "child"})
    reply = next(p for p in client.get("/api/v1/posts?roots_only=false").json()
                 if p.get("parent_id") == int(pid))
    assert client.get(f"/posts?post={reply['id']}").status_code == 404


def test_wall_teases_two_replies_with_a_link_to_the_rest(client):
    client.post("/ui/posts", data={"body": "root"})
    pid = _post_id(client.get("/posts").text)
    for i in range(3):
        client.post(f"/ui/posts/{pid}/reply", data={"body": f"reply {i}"})
    wall = client.get("/posts").text
    assert wall.count("post-reply-level1") == 2
    assert f"View all 3 replies" in wall
    assert f"?post={pid}" in wall


# --------------------------------------------------------------- reactions


def test_react_toggles_and_replaces_via_the_ui(client):
    client.post("/ui/posts", data={"body": "react to me"})
    pid = _post_id(client.get("/posts").text)

    up = client.post(f"/ui/posts/{pid}/react", data={"value": 1})
    assert "is-active" in up.text
    assert f'id="post-{pid}"' in up.text
    assert 'id="posts-wall"' not in up.text

    off = client.post(f"/ui/posts/{pid}/react", data={"value": 1})
    assert "is-active" not in off.text

    client.post(f"/ui/posts/{pid}/react", data={"value": 1})
    down = client.post(f"/ui/posts/{pid}/react", data={"value": -1})
    assert "\U0001F44E 1" in down.text or "1</span>" in down.text
    assert "is-active" in down.text


# ------------------------------------------------------------------ filters


def test_author_filter_shows_only_that_actors_posts(client, session):
    actor, _ = _agent_key(session, "scout")
    client.post("/ui/posts", data={"body": "owner post"})
    posts_svc.create_post(session, body="scout post", author=actor)
    session.commit()

    owner_view = client.get("/posts?author=owner").text
    assert "owner post" in owner_view
    assert "scout post" not in owner_view

    scout_view = client.get("/posts?author=scout").text
    assert "scout post" in scout_view
    assert "owner post" not in scout_view


def test_mentions_and_unread_views_and_seen_marking(client, session):
    actor, plaintext = _agent_key(session, "scout")
    r = client.post(
        "/api/v1/posts", json={"body": "hey @owner look at this"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 201

    pulse = client.get("/ui/posts/pulse").json()
    assert pulse["unseen"] == 1

    mentions = client.get("/posts?mentions=1").text
    assert "look at this" in mentions

    # Opening the mentions view marked that mention seen.
    assert client.get("/ui/posts/pulse").json()["unseen"] == 0

    unread = client.get("/posts?unread=1").text
    assert "All caught up" in unread


def test_unread_view_marks_seen_and_the_badge_drops_to_zero(client, session):
    actor, plaintext = _agent_key(session, "helper")
    client.post(
        "/api/v1/posts", json={"body": "no mention here, just a reply target"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    root_id = client.get("/api/v1/posts").json()[0]["id"]
    # A reply from the owner lands nowhere in HIS OWN inbox (self is excluded);
    # have the agent reply to a the owner post instead, which does.
    client.post("/ui/posts", data={"body": "owners own root"})
    owner_root = next(p for p in client.get("/api/v1/posts").json() if p["author"]["handle"] == "owner")
    client.post(
        "/api/v1/posts", json={"body": "a reply", "parent_id": owner_root["id"]},
        headers={"Authorization": f"Bearer {plaintext}"},
    )

    before = client.get("/").text
    assert 'id="sidebar-badge-posts"' in before
    assert re.search(r'id="sidebar-badge-posts" class="badge">\s*1\s*<', before)

    client.get("/posts?unread=1")

    after = client.get("/").text
    assert re.search(r'id="sidebar-badge-posts" class="badge badge-empty">\s*<', after)


# ------------------------------------------------------------------- pulse


def test_pulse_shape(client):
    client.post("/ui/posts", data={"body": "one"})
    data = client.get("/ui/posts/pulse").json()
    assert set(data) == {"count", "latest_id", "latest_updated_at", "unseen"}
    assert data["count"] >= 1


# ------------------------------------------------------------ hidden tags


def _hide(client, tag):
    client.cookies.set(
        "lifedash_view",
        '{"hidden_sections": [], "hidden_note_tags": ["%s"]}' % tag,
    )


def test_a_hidden_tagged_post_disappears_from_every_new_surface(client, session):
    actor, plaintext = _agent_key(session, "scout3")
    client.post(
        "/api/v1/posts", json={"body": "zqx-feedhidden-marker #private @owner"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )

    _hide(client, "private")
    try:
        assert "zqx-feedhidden-marker" not in client.get("/posts").text
        assert "zqx-feedhidden-marker" not in client.get("/posts?mentions=1").text
        assert "zqx-feedhidden-marker" not in client.get("/posts?unread=1").text
        assert "zqx-feedhidden-marker" not in client.get("/").text
        assert "zqx-feedhidden-marker" not in client.get("/ui/search?q=secret").text
        assert client.get("/ui/posts/pulse").json()["unseen"] == 0
        home = client.get("/").text
        assert "unread" not in home or "1 unread" not in home
        sidebar = client.get("/").text
        assert re.search(r'id="sidebar-badge-posts" class="badge badge-empty"', sidebar)
    finally:
        client.cookies.clear()


# ------------------------------------------------------------------ escaping


def test_a_reply_body_cannot_script_the_dashboard(client):
    client.post("/ui/posts", data={"body": "root"})
    pid = _post_id(client.get("/posts").text)
    r = client.post(
        f"/ui/posts/{pid}/reply", data={"body": "<script>alert(1)</script>"},
    )
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text
