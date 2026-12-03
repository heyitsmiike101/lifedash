"""Slice 16C -- two of the owner's own complaints about Posts.

1. "The post badge still shows 1 but nothing is new and there's nothing
   even in posts." Diagnosed on the live host: owner's inbox held one unseen
   `mention` row for a post that had since been archived (Trashed), and
   `posts_svc.unseen_count` counted it anyway -- the badge nagged about a
   post that was nowhere in the feed. Fixed at the source two ways:
   `unseen_count` and `inbox()` now only count/list items whose post is
   still live (`Post.archived_at.is_(None)`), and archiving a post
   (`posts_svc.archive`) or editing one to `archived=True`
   (`posts_svc.update_post`) now marks that post's own inbox rows seen, so
   the count can't go stale the moment a post leaves the feed even before
   the join above would have caught it. An agent polling `/api/v1/inbox`
   stops being told about a reply/mention on a now-archived post too -- the
   honest answer for "should it still act on that" is no, since the post it
   would reply into is gone from the feed already.

2. "When replying to something in a post, when you post it, it loses all
   its formatting." Extensive real-browser reproduction (WebKit AND
   Chromium, via a battery of throwaway Playwright scripts against a live
   scratch instance -- composer/reply-box/edit-in-place, wall and thread
   page, single and nested replies, autoformat and toolbar-driven bold/
   list/link, and a manual pulse-style non-htmx DOM swap) found the
   round trip already correct on `main` for every scenario tried: none of
   the brief's three candidate causes (the hidden field not populated, the
   box never wired, the route stripping the body) reproduce. Rather than
   ship nothing for a bug that wouldn't reproduce, this slice hardens the
   two client-side candidates as belt-and-suspenders in the files it owns
   (`app/static/notes.js::wirePostRich`, and both pages' reply/edit toggle
   handlers): a capture-phase `submit` listener re-serializes the editor
   into the hidden field immediately before htmx reads the form (forecloses
   "the last edit never reached the hidden field" for good, independent of
   cause), and the toggle handlers re-run `wirePostRich` (already idempotent)
   on the box right when it opens, so a box that somehow reached the page
   unwired gets a second chance. The actual real-browser proof that
   composer/reply/edit-in-place formatting round-trips lives in
   tools/webkit/check_feed.mjs (extended this slice) via
   tests/test_phase121_webkit_projects_feed.py; this module covers the
   TestClient-level surface: a reply/edit posted the way a browser's own
   htmx form actually sends it preserves markdown end to end.
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.models import ApiKey, InboxItem, Mention, Post, Reaction
from app.services import actors as actors_svc
from app.services import api_keys as api_keys_svc
from app.services import posts as posts_svc


@pytest.fixture(autouse=True)
def _clean_feed(session):
    """Same convention every other posts test file in this suite uses --
    `client` is session-scoped over one database, so a post/inbox row left
    behind by one test would otherwise skew the next test's counts."""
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
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()
    return actor, plaintext


def _mention_owner(client, session, handle="scout"):
    """Posts as a fresh agent actor, @mentioning owner -- the one write that
    leaves an unseen InboxItem for owner's own badge/inbox to carry."""
    _, plaintext = _agent_key(session, handle)
    r = client.post(
        "/api/v1/posts", json={"body": "hey @owner look at this"},
        headers={"Authorization": f"Bearer {plaintext}"},
    )
    assert r.status_code == 201
    return r.json()


# -------------------------------------------------------- 1. the stale badge


def test_unseen_count_excludes_a_mention_on_an_archived_post(client, session):
    owner = actors_svc.get_or_create(session, "owner", display_name="Owner")
    post = _mention_owner(client, session)
    assert posts_svc.unseen_count(session, owner) == 1

    row = session.get(Post, post["id"])
    posts_svc.archive(session, row)
    session.commit()

    assert posts_svc.unseen_count(session, owner) == 0


def test_archiving_a_post_marks_its_own_inbox_rows_seen(client, session):
    """Not just excluded by the join -- actually marked seen, so an
    unarchive doesn't resurrect a stale unseen count either (see
    posts_svc._mark_post_inbox_seen's own docstring on why that's the
    honest behaviour: unarchiving is not a request to re-notify)."""
    owner = actors_svc.get_or_create(session, "owner", display_name="Owner")
    post = _mention_owner(client, session)
    item = session.query(InboxItem).filter_by(actor_id=owner.id, post_id=post["id"]).one()
    assert item.seen_at is None

    row = session.get(Post, post["id"])
    posts_svc.archive(session, row)
    session.commit()
    session.refresh(item)
    assert item.seen_at is not None

    posts_svc.unarchive(session, row)
    session.commit()
    assert posts_svc.unseen_count(session, owner) == 0


def test_editing_a_post_to_archived_also_marks_its_inbox_seen(client, session):
    """The OTHER path to archived_at -- the API's PATCH .../posts/{id} with
    archived=true (posts_svc.update_post), not just the UI's Archive
    button (posts_svc.archive) -- gets the same treatment."""
    owner = actors_svc.get_or_create(session, "owner", display_name="Owner")
    post = _mention_owner(client, session)
    row = session.get(Post, post["id"])
    posts_svc.update_post(session, row, archived=True)
    session.commit()

    assert posts_svc.unseen_count(session, owner) == 0
    item = session.query(InboxItem).filter_by(actor_id=owner.id, post_id=post["id"]).one()
    assert item.seen_at is not None


def test_the_posts_wall_oob_badge_does_not_count_an_archived_mention(client, session):
    post = _mention_owner(client, session)
    row = session.get(Post, post["id"])
    posts_svc.archive(session, row)
    session.commit()

    wall = client.get("/ui/posts/wall", headers={"HX-Request": "true"}).text
    # Same shape posts_badge_oob.html renders at zero: the class carries
    # `badge-empty` and the span's own text is blank, never a literal "0".
    start = wall.index('id="sidebar-badge-posts"')
    span = wall[start:wall.index("</span>", start) + len("</span>")]
    assert "badge-empty" in span
    assert ">1<" not in span and ">0<" not in span


def test_inbox_api_stops_listing_a_mention_once_its_post_is_archived(client, session):
    """The agent-facing half of the fix: GET /api/v1/inbox for owner no
    longer names a post that has left the feed -- an agent polling this
    cannot act on a reply to a thread it can no longer even see, so the
    honest thing is to stop surfacing it, not just stop counting it."""
    owner_actor = actors_svc.get_or_create(session, "owner", display_name="Owner")
    _, owner_key = api_keys_svc.create_key(
        session, name="owner-key", actor=owner_actor, scopes={"posts": "rw"},
    )
    api_keys_svc.set_require_key_for_reads(session, False)
    api_keys_svc.set_require_key_for_writes(session, False)
    session.commit()

    post = _mention_owner(client, session)

    r = client.get("/api/v1/inbox", headers={"Authorization": f"Bearer {owner_key}"})
    assert r.status_code == 200
    assert any(item["post"]["id"] == post["id"] for item in r.json())

    row = session.get(Post, post["id"])
    posts_svc.archive(session, row)
    session.commit()

    r = client.get("/api/v1/inbox", headers={"Authorization": f"Bearer {owner_key}"})
    assert r.status_code == 200
    assert not any(item["post"] and item["post"]["id"] == post["id"] for item in r.json())


# ---------------------------------------------------- 2. reply/edit formatting


def _rich_body_markdown() -> str:
    """The exact markdown wirePostRich's serializer produces for bold, a
    bullet list and a link typed into the WYSIWYG -- see
    tools/webkit/check_feed.mjs's own formattedReply check for the real
    keystroke-by-keystroke proof; this is the server-side half, posting
    what a browser's own htmx form actually sends (the serialized markdown
    in the hidden field), never a raw textarea value."""
    return "**Bold** reply text.\n\n- item one\n- item two\n\nSee https://example.com for more."


def test_a_reply_posted_like_the_browsers_own_form_preserves_markdown(client, session):
    client.post("/ui/posts", data={"body": "a root post"}, headers={"HX-Request": "true"})
    root = session.scalar(select(Post).where(Post.body == "a root post"))

    body = _rich_body_markdown()
    r = client.post(
        f"/ui/posts/{root.id}/reply", data={"body": body}, headers={"HX-Request": "true"},
    )
    assert r.status_code == 200

    reply = session.scalar(select(Post).where(Post.parent_id == root.id))
    assert reply.body == body

    html = client.get("/posts").text
    assert "<strong>Bold</strong>" in html
    assert "<li>item one</li>" in html
    assert 'href="https://example.com"' in html


def test_editing_a_reply_like_the_browsers_own_form_preserves_markdown(client, session):
    client.post("/ui/posts", data={"body": "a root post to reply under"}, headers={"HX-Request": "true"})
    root = session.scalar(select(Post).where(Post.body == "a root post to reply under"))
    client.post(f"/ui/posts/{root.id}/reply", data={"body": "a plain reply"}, headers={"HX-Request": "true"})
    reply = session.scalar(select(Post).where(Post.parent_id == root.id))

    body = _rich_body_markdown()
    r = client.post(
        f"/ui/posts/{reply.id}/edit", data={"body": body}, headers={"HX-Request": "true"},
    )
    assert r.status_code == 200
    session.refresh(reply)
    assert reply.body == body
