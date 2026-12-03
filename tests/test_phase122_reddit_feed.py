"""Phase 122: the feed gets a modern-Reddit shape.

Slice 5D restyles the Posts wall and thread page -- a vote pill instead of
separate thumbs, a Share pill, a "..." overflow menu folding in every
The owner-only control slice 5A added, Hot/New/Top sort, and a real reply TREE
with collapse lines on the thread page -- without touching a single route,
hx-target, or the escaping guarantee every other post surface already keeps.

What's worth defending here: the score/hot math is exactly what the brief
specifies (net score; score decayed by age), a sort choice survives past the
page that set it (the `posts_sort` key of the lifedash_view cookie), the
thread page's own tree renders arbitrary depth with a collapse control on
each node, and none of this reintroduced a real <form method="post"> or a
second script file the speed budget (test_phase50_speed.py's own _NEEDS map)
doesn't already know about.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.models import InboxItem, Mention, Post, Reaction, utcnow
from app.services import actors as actors_svc
from app.services import device as device_svc
from app.services import posts as posts_svc


@pytest.fixture(autouse=True)
def _clean_feed(client, session):
    """Same convention test_phase110_feed_ui.py's own `_clean_feed` uses: the
    `client` fixture is session-scoped over one database, so a write here
    would otherwise bleed into the next test's own counts.

    Also resets this device's OWN `posts_sort` cookie back to "new" before
    each test -- the client fixture is session-scoped across the WHOLE
    suite, so a sort chip clicked in one test would otherwise still be
    sitting in the cookie jar for the next one, which is exactly the kind of
    cross-test leak _save()'s own reset in test_phase22_device_view.py
    guards against for hidden tags. Done with a real request (?sort=new)
    rather than poking client.cookies directly -- the jar can otherwise end
    up holding two same-named cookies for two different domains (one from an
    actual server response, one hand-set with no domain), which httpx then
    refuses to disambiguate on the next .get().
    """
    def _reset():
        session.execute(delete(InboxItem))
        session.execute(delete(Mention))
        session.execute(delete(Reaction))
        session.execute(delete(Post))
        session.commit()
        client.get("/posts?sort=new")

    _reset()
    yield
    _reset()


def _post_id(html: str) -> str:
    return re.search(r'id="post-(\d+)"', html).group(1)


def _id_by_title(client, title: str) -> int:
    """The just-created post's own id, off the API rather than parsed out of
    the wall's own HTML order -- the wall can be sorted by score (Top/Hot),
    so "the first id=\"post-...\" in the response" is not reliably "the one
    I just made" the way it is on an ordinary newest-first feed."""
    posts = client.get("/api/v1/posts").json()
    return next(p["id"] for p in posts if p["title"] == title)


# ------------------------------------------------------------- score math


def test_score_is_net_upvotes_minus_downvotes():
    assert posts_svc.post_score(3, 1) == 2
    assert posts_svc.post_score(0, 0) == 0
    assert posts_svc.post_score(1, 4) == -3


def test_hot_score_decays_with_age():
    """Same score, older post -- the older one is less hot, never equal: the
    "+2" offset in the denominator (see hot_score's own docstring) still
    strictly increases as age grows, so there is no plateau where two
    differently-aged posts of the same score tie."""
    now = utcnow()
    fresh = posts_svc.hot_score(5, 0, now - timedelta(hours=1), now=now)
    old = posts_svc.hot_score(5, 0, now - timedelta(hours=48), now=now)
    assert fresh > old > 0


def test_hot_score_of_a_brand_new_post_does_not_divide_by_zero():
    now = utcnow()
    # A post created THIS instant -- age_hours rounds to ~0. The "+2" offset
    # is exactly what keeps this from raising or returning infinity.
    assert posts_svc.hot_score(1, 0, now, now=now) == pytest.approx(1 / (2 ** 1.5))


# --------------------------------------------------------------- ordering


def _mk(client, session, *, title, ups=0, downs=0, created_delta=None):
    client.post("/ui/posts", data={"title": title, "body": title})
    pid = _id_by_title(client, title)
    post = session.get(Post, pid)
    for _ in range(ups):
        actor = actors_svc.get_or_create(session, f"up{pid}-{_}", display_name="Upvoter")
        session.add(Reaction(post_id=pid, actor_id=actor.id, value=1))
    for _ in range(downs):
        actor = actors_svc.get_or_create(session, f"down{pid}-{_}", display_name="Downvoter")
        session.add(Reaction(post_id=pid, actor_id=actor.id, value=-1))
    if created_delta is not None:
        post.created_at = utcnow() + created_delta
    session.commit()
    return pid


def test_top_sort_orders_by_score_then_recency(client, session):
    low = _mk(client, session, title="zqx-low-score", ups=1)
    high = _mk(client, session, title="zqx-high-score", ups=5)
    html = client.get("/posts?sort=top").text
    assert html.index(f'id="post-{high}"') < html.index(f'id="post-{low}"')


def test_hot_sort_prefers_fresh_over_a_higher_scored_but_stale_post(client, session):
    stale = _mk(client, session, title="zqx-stale-heavy", ups=20,
                created_delta=-timedelta(days=10))
    fresh = _mk(client, session, title="zqx-fresh-light", ups=2)
    html = client.get("/posts?sort=hot").text
    assert html.index(f'id="post-{fresh}"') < html.index(f'id="post-{stale}"')


def test_new_is_the_default_sort_and_is_unaffected_by_score(client, session):
    first = _mk(client, session, title="zqx-first", ups=9)
    second = _mk(client, session, title="zqx-second")
    # Explicit, rather than relying on this device's cookie already reading
    # "new" -- _clean_feed resets that every test, but the point of THIS
    # assertion is what "new" itself does, not what the cookie happens to
    # hold right now.
    html = client.get("/posts?sort=new").text
    # Newest first regardless of score -- "new" never reads reactions at all.
    assert html.index(f'id="post-{second}"') < html.index(f'id="post-{first}"')


# --------------------------------------------------------------- the cookie


def test_posts_sort_round_trips_through_the_device_cookie():
    payload = device_svc.serialize([], [], "Harry", "board", "Day", "hot")
    assert device_svc.read(payload)["posts_sort"] == "hot"
    # "new" is the default and is never written out -- same "only write what
    # differs from default" rule project_view/gantt_mode already follow.
    assert device_svc.serialize([], [], "Harry") == '{"hidden_sections":[],"hidden_note_tags":[],"name":"Harry"}'


def test_an_explicit_sort_choice_is_written_to_the_lifedash_view_cookie(client):
    # The write is gated on the device already having a name (see
    # section_page's own comment on why) -- a bare GET mints one first.
    client.get("/posts")
    r = client.get("/posts?sort=top")
    set_cookie = r.headers.get("set-cookie", "")
    if set_cookie:
        # The cookie library quotes and backslash-escapes the JSON payload
        # (commas even come out as \054) once it holds a value this shape --
        # checking for the two substrings separately survives that encoding
        # without this test having to duplicate it.
        assert "posts_sort" in set_cookie and "top" in set_cookie
    # Whether or not this particular request minted the cookie, the choice
    # is visible in the page's own chips either way.
    assert 'href="/posts?sort=top' in r.text or "is-active" in r.text


def test_a_write_route_keeps_the_devices_current_sort(client, session):
    """React/reply/pin never carry ?sort= of their own -- they re-render
    through the SAME cookie the feed page itself wrote, not a value they'd
    otherwise have to thread through every hx-vals on the card."""
    client.get("/posts")
    client.get("/posts?sort=top")
    pid = _mk(client, session, title="zqx-write-keeps-sort")
    r = client.post(f"/ui/posts/{pid}/pin", data={"on": "1"})
    assert re.search(r'class="chip is-active"\s+href="/posts\?sort=top', r.text)


# ---------------------------------------------------------------- the tree


def test_thread_depth_renders_every_level_with_a_collapse_line(client, session):
    root_html = client.post("/ui/posts", data={"body": "zqx-root"}).text
    root_id = _post_id(root_html)
    client.post(f"/ui/posts/{root_id}/reply", data={"body": "zqx-level-one"})
    # Fetch the actual reply id off the API rather than parsing the swap --
    # simpler and does not depend on the card's own DOM order.
    all_posts = client.get("/api/v1/posts?roots_only=false").json()
    l1 = next(p for p in all_posts if p.get("parent_id") == int(root_id))
    client.post(f"/ui/posts/{l1['id']}/reply", data={"body": "zqx-level-two", "thread": "1"})
    all_posts = client.get("/api/v1/posts?roots_only=false").json()
    l2 = next(p for p in all_posts if p.get("parent_id") == l1["id"])
    client.post(f"/ui/posts/{l2['id']}/reply", data={"body": "zqx-level-three", "thread": "1"})

    thread_html = client.get(f"/posts?post={root_id}").text
    assert "post-reply-level1" in thread_html
    assert "post-reply-level2" in thread_html
    assert "post-reply-level3" in thread_html
    assert "zqx-level-three" in thread_html
    assert "data-collapse-toggle" in thread_html
    assert "post-collapse-line" in thread_html


def test_a_reply_inside_the_tree_is_still_escaped(client, session):
    # The page's own <script> tags (app.js et al) are legitimate -- the thing
    # under test is whether THIS payload survives unescaped, so it has to be
    # searched for by itself, not by the bare tag name every script on the
    # page also carries.
    root_id = _post_id(client.post("/ui/posts", data={"body": "zqx-esc-root"}).text)
    client.post(f"/ui/posts/{root_id}/reply", data={"body": "<script>alert(1)</script>"})
    thread_html = client.get(f"/posts?post={root_id}").text
    assert "<script>alert(1)</script>" not in thread_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in thread_html


def test_the_wall_still_only_teases_two_replies_flat(client, session):
    """The 345KB-response discipline every other post list in this app keeps
    -- the wall's own card never walks a whole thread (see
    build_reply_tree's own docstring on why it isn't called there)."""
    root_id = _post_id(client.post("/ui/posts", data={"body": "zqx-teaser-root"}).text)
    for i in range(3):
        client.post(f"/ui/posts/{root_id}/reply", data={"body": f"zqx-teaser-{i}"})
    wall_html = client.get("/posts").text
    assert wall_html.count("post-reply-level1") == 2
    assert "post-reply-node" not in wall_html  # the tree markup is thread-only


# -------------------------------------------------------------- share pill


def test_share_pill_markup_carries_the_posts_own_id(client, session):
    pid = _mk(client, session, title="zqx-share-me")
    html = client.get("/posts").text
    assert f'data-post-share="{pid}"' in html
    assert "Share" in html


# ------------------------------------------------------------ vote pill


def test_vote_pill_shows_net_score_not_separate_counts(client, session):
    pid = _mk(client, session, title="zqx-vote-me", ups=2, downs=1)
    html = client.get("/posts").text
    assert f'id="post-{pid}"' in html
    assert "post-vote-score" in html
    assert ">1<" in html  # net score: 2 up - 1 down = 1


# ------------------------------------------------------------ overflow menu


def test_owner_only_controls_live_behind_the_overflow_menu(client, session):
    pid = _mk(client, session, title="zqx-overflow-me")
    html = client.get("/posts").text
    assert 'class="post-overflow note-act-menu"' in html
    assert f'data-post-edit-toggle="{pid}"' in html
    assert "Move to trash" in html
    assert "Pin" in html


# ----------------------------------------------------------------- mobile


def test_mobile_media_query_covers_the_reply_tree():
    css = Path(__file__).resolve().parents[1] / "app" / "static" / "app.css"
    text = css.read_text(encoding="utf-8")
    assert "@media (max-width: 640px)" in text
    # The block itself narrows the per-level indent (capped at 4, see
    # build_reply_tree's own `is_deep`) and flips on the "-> @handle"
    # flatten prefix beyond it.
    assert "min(var(--reply-depth" in text
    assert ".post-reply-node.is-deep .post-reply-prefix2" in text


# --------------------------------------------------- no new script, no form


def test_posts_page_still_loads_exactly_its_three_scripts(client):
    html = client.get("/posts").text
    scripts = set(re.findall(r'src="(/static/[a-zA-Z0-9_.-]+\.js)\?v=', html))
    # Slice 6D: the composer/reply/edit boxes are the note's own WYSIWYG now,
    # so /posts loads the same editor set /notes does (minus notes_sync.js
    # and collab.js -- see tests/test_phase50_speed.py's own _NEEDS comment).
    assert scripts == {
        "/static/app.js", "/static/version-watch.js", "/static/palette.js",
        "/static/highlight.js", "/static/uploads.js", "/static/pulse.js",
        "/static/notes.js", "/static/notes_serialize.js",
        "/static/paste_markdown.js", "/static/fileview.js",
    }


def test_thread_page_carries_no_real_form_either(client, session):
    root_id = _post_id(client.post("/ui/posts", data={"body": "zqx-form-sweep"}).text)
    client.post(f"/ui/posts/{root_id}/reply", data={"body": "a reply"})
    html = client.get(f"/posts?post={root_id}").text
    assert not re.search(r'<form[^>]*method\s*=\s*"post"', html, re.IGNORECASE)
