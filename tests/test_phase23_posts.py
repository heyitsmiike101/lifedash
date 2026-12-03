"""Posts: the general channel that replaced the three scouting sections.

The two things worth defending here are the idempotency contract (a retried run
must not double-post) and the fact that an agent writes the body, so the same
escaping guarantees the notes renderer gives apply.
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from app.models import Post


@pytest.fixture(autouse=True)
def _empty_feed(session):
    """The `client` fixture is session-scoped over one database, so posts would
    otherwise pile up across tests and every count assertion here would depend
    on execution order. The feed starts empty for each of these."""
    session.execute(delete(Post))
    session.commit()
    yield


def _post(client, **kwargs):
    body = {"body": "something happened", **kwargs}
    r = client.post("/api/v1/posts", json=body)
    assert r.status_code in (200, 201), r.text
    return r


# ------------------------------------------------------------------------ api


def test_a_post_needs_only_a_body(client):
    r = _post(client)
    assert r.status_code == 201
    assert r.json()["title"] is None
    assert r.json()["archived"] is False


def test_tags_come_out_of_the_body(client):
    """Same rule as notes: tagging happens while writing, not in a second field
    the agent has to learn a taxonomy for."""
    r = _post(client, body="churn at a local MSP #msp #churn")
    assert r.json()["tags"] == ["msp", "churn"]


def test_explicit_tags_are_merged_with_inline_ones(client):
    r = _post(client, body="a finding #msp", tags=["pricing"])
    assert set(r.json()["tags"]) == {"msp", "pricing"}


def test_reposting_the_same_external_id_updates_in_place(client, session):
    """The whole point of the idempotency key: a research run gets retried, and
    it must end with the newest version of what it found rather than two rows."""
    first = _post(client, body="first draft", external_id="thread-1")
    assert first.status_code == 201

    second = _post(client, body="second draft, better", external_id="thread-1")
    assert second.status_code == 200, "a re-post is not a creation"
    assert second.json()["id"] == first.json()["id"]

    assert session.scalar(select(Post).where(Post.external_id == "thread-1")).body == (
        "second draft, better"
    )
    assert len(client.get("/api/v1/posts").json()) == 1


def test_posts_without_an_external_id_never_collapse_together(client):
    """A one-off summary genuinely has no natural id. Two of them are two
    posts, even when the text happens to match."""
    _post(client, body="identical text")
    _post(client, body="identical text")
    assert len(client.get("/api/v1/posts").json()) == 2


def test_newest_first(client):
    _post(client, body="older", external_id="a")
    _post(client, body="newer", external_id="b")
    bodies = [p["body"] for p in client.get("/api/v1/posts").json()]
    assert bodies[0] == "newer"


def test_archiving_moves_it_off_the_feed_and_back(client):
    pid = _post(client, body="filed away").json()["id"]

    r = client.patch(f"/api/v1/posts/{pid}", json={"archived": True})
    assert r.status_code == 200
    assert r.json()["archived"] is True
    assert client.get("/api/v1/posts").json() == []
    assert len(client.get("/api/v1/posts?archived=true").json()) == 1

    client.patch(f"/api/v1/posts/{pid}", json={"archived": False})
    assert len(client.get("/api/v1/posts").json()) == 1


def test_editing_the_body_recomputes_the_tags(client):
    """Deleting a #tag from the text really removes it -- otherwise the filter
    chips slowly fill with tags no post actually carries any more."""
    pid = _post(client, body="a finding #msp #churn").json()["id"]
    r = client.patch(f"/api/v1/posts/{pid}", json={"body": "a finding #msp"})
    assert r.json()["tags"] == ["msp"]


def test_a_non_http_source_url_is_dropped_not_stored(client):
    """The chip is a real link an agent supplied. Same scheme check the markdown
    renderer applies to a body link, failing by dropping rather than rendering."""
    assert _post(client, source_url="javascript:alert(1)").json()["source_url"] is None
    assert _post(client, source_url="https://example.com").json()["source_url"] == (
        "https://example.com"
    )


def test_filtering_by_tag(client):
    _post(client, body="one #msp", external_id="a")
    _post(client, body="two #realestate", external_id="b")
    assert len(client.get("/api/v1/posts?tag=msp").json()) == 1


def test_search_matches_title_and_body(client):
    _post(client, body="nothing here", title="Findable", external_id="a")
    _post(client, body="a needle in the body", external_id="b")
    assert len(client.get("/api/v1/posts?q=Findable").json()) == 1
    assert len(client.get("/api/v1/posts?q=needle").json()) == 1


def test_the_tags_endpoint_is_not_read_as_a_post_id(client):
    """Registration-order regression: /posts/tags declared after /posts/{id}
    would be parsed as an id and 422."""
    _post(client, body="a finding #msp")
    r = client.get("/api/v1/posts/tags")
    assert r.status_code == 200
    assert r.json() == [{"tag": "msp", "count": 1}]


def test_unknown_post_404s(client):
    assert client.get("/api/v1/posts/9999").status_code == 404
    assert client.patch("/api/v1/posts/9999", json={"archived": True}).status_code == 404


# ------------------------------------------------------------------------- ui


def test_the_feed_page_renders_a_post(client):
    _post(client, body="the body text", title="The headline", source="research-run")
    html = client.get("/posts").text
    assert "The headline" in html
    assert "the body text" in html
    assert "research-run" in html


def test_the_empty_feed_points_at_the_docs(client):
    """The first thing that happens on a new install is an empty page. It has to
    say what fills it, or the section reads as broken."""
    html = client.get("/posts").text
    assert "Nothing posted yet" in html
    assert 'href="/api-docs"' in html


def test_archiving_from_the_ui_rerenders_the_whole_feed(client):
    pid = _post(client, body="filed away").json()["id"]
    r = client.post(f"/ui/posts/{pid}/archive")
    assert r.status_code == 200
    assert 'id="posts-wall"' in r.text
    assert "filed away" not in r.text


def test_the_archived_view_offers_a_way_back(client):
    pid = _post(client, body="filed away").json()["id"]
    client.post(f"/ui/posts/{pid}/archive")
    html = client.get("/posts?archived=1").text
    assert "filed away" in html
    assert f"/ui/posts/{pid}/unarchive" in html


def test_a_post_body_cannot_script_the_dashboard(client):
    """An agent writes these, and an agent may have pasted something it found on
    the internet. Same guarantee the notes renderer gives."""
    _post(client, body="<script>alert(1)</script> and [x](javascript:alert(2))")
    html = client.get("/posts").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html, "escaped, not stripped -- the post still reads correctly"
    # The unsafe link renders as literal TEXT, which is the honest failure: the
    # words are still there, they just aren't a link. What must not exist is an
    # href carrying the scheme.
    assert "href=\"javascript:" not in html


def test_the_homepage_summarises_the_feed_rather_than_rendering_it(client):
    """A card of titles with a way in, not the feed a second time. The full
    card, with its body and its Archive button, belongs on /posts."""
    assert "post-card" not in client.get("/").text

    _post(client, title="Worth seeing", body="worth seeing")
    html = client.get("/").text
    assert "Worth seeing" in html
    assert 'href="/posts?post=' in html
    assert "post-card" not in html


def test_posts_is_in_the_sidebar(client):
    assert 'href="/posts"' in client.get("/").text


def test_an_inline_tag_in_a_post_filters_the_feed_not_the_notes_wall(client):
    """Found in the browser: the post card reused the notes renderer, so a
    #tag written in a post jumped to the notes wall and landed on a tag with
    no notes behind it -- a filter that reads as a broken link."""
    _post(client, body="churn at a local MSP #msp")
    html = client.get("/posts").text
    assert 'href="/posts?tag=msp"' in html
    assert 'href="/notes?tag=msp"' not in html
