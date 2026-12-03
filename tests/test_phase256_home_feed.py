"""The homepage feed (migration v36, services/recent.py).

`/` is a last-opened feed of notes / posts / projects / lists beside weather
and starred bookmarks. The ordering key is COALESCE(opened_at, the item's own
updated/created time); opens are recorded by the routes that open an item.

The database is shared across the test session, so these tests find their own
rows by unique title rather than assuming an empty feed.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.models import Note, RecentOpen, utcnow
from app.services import actors as actors_svc
from app.services import device as device_svc
from app.services import lists as lists_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc
from app.services import recent as recent_svc

TAG = "p256"


@pytest.fixture(autouse=True)
def _schema_ready(client):
    """The service-level tests use `session` alone; the app's startup (which
    the `client` fixture triggers) is what creates the tables."""


def _titles(rows):
    return [r["title"] for r in rows if TAG in r["title"]]


def _mk_note(session, title, *, tags=None, minutes_ago=0, **kw):
    n = notes_svc.create_note(session, body="body " + title, title=title, tags=tags or [], **kw)
    # Created a day ago, so an open recorded "hours ago" is still after it.
    n.created_at = utcnow() - timedelta(days=1)
    n.updated_at = utcnow() - timedelta(minutes=minutes_ago)
    session.commit()
    return n


def _feed(session, **kw):
    # The shared test DB holds hundreds of other modules' rows, and the real
    # feed is capped at 60: lift the cap so these assertions see their own.
    kw.setdefault("limit", 10_000)
    return recent_svc.feed(session, **kw)


# ------------------------------------------------------------------ touch


def test_touch_upserts_one_row_per_item(session):
    n = _mk_note(session, f"{TAG} touch")
    recent_svc.touch(session, "notes", n.id, now=utcnow() - timedelta(hours=2))
    session.commit()
    recent_svc.touch(session, "notes", n.id)
    session.commit()
    rows = session.query(RecentOpen).filter_by(kind="notes", ref_id=n.id).all()
    assert len(rows) == 1
    assert (utcnow() - rows[0].opened_at.replace(tzinfo=utcnow().tzinfo)).total_seconds() < 60


def test_touch_rejects_an_unknown_kind_and_touch_safe_never_raises(session):
    with pytest.raises(ValueError):
        recent_svc.touch(session, "bookmarks", 1)
    recent_svc.touch_safe(session, "bookmarks", 1)  # logged, not raised
    recent_svc.touch_safe(session, "notes", None)


def test_open_count_increments_on_every_touch(session):
    n = _mk_note(session, f"{TAG} counted")
    for expected in (1, 2, 3):
        recent_svc.touch(session, "notes", n.id)
        session.commit()
        session.expire_all()
        row = session.query(RecentOpen).filter_by(kind="notes", ref_id=n.id).one()
        assert row.open_count == expected


def test_two_actors_opens_do_not_affect_each_others_feed(session):
    a = actors_svc.get_or_create(session, "p256alice", display_name="Alice", kind="person")
    b = actors_svc.get_or_create(session, "p256bob", display_name="Bob", kind="person")
    session.commit()
    first = _mk_note(session, f"{TAG} actor-first", minutes_ago=20)
    second = _mk_note(session, f"{TAG} actor-second", minutes_ago=10)
    # Alice opens `first` just now; Bob has opened nothing.
    recent_svc.touch(session, "notes", first.id, actor_id=a.id)
    session.commit()
    alice = _titles(_feed(session, actor_id=a.id))
    bob = _titles(_feed(session, actor_id=b.id))
    assert alice.index(f"{TAG} actor-first") < alice.index(f"{TAG} actor-second")
    # Bob never opened anything: both fall back to edit time, `second` newer.
    assert bob.index(f"{TAG} actor-second") < bob.index(f"{TAG} actor-first")
    # Bob opens `second` twice, Alice's row and count are untouched.
    recent_svc.touch(session, "notes", second.id, actor_id=b.id)
    recent_svc.touch(session, "notes", second.id, actor_id=b.id)
    session.commit()
    session.expire_all()
    mine = session.query(RecentOpen).filter_by(kind="notes", ref_id=first.id, actor_id=a.id).one()
    assert mine.open_count == 1
    assert session.query(RecentOpen).filter_by(kind="notes", ref_id=second.id).count() == 1
    assert session.query(RecentOpen).filter_by(
        kind="notes", ref_id=second.id, actor_id=b.id).one().open_count == 2
    alice_after = _titles(_feed(session, actor_id=a.id))
    assert alice_after.index(f"{TAG} actor-first") < alice_after.index(f"{TAG} actor-second")


def test_a_route_open_is_recorded_for_the_current_actor(client, session):
    me = actors_svc.current(session, None)
    n = _mk_note(session, f"{TAG} actor-route")
    assert client.get(f"/notes?note={n.id}").status_code == 200
    session.expire_all()
    row = session.query(RecentOpen).filter_by(kind="notes", ref_id=n.id).one()
    assert row.actor_id == me.id and row.open_count == 1


def test_an_open_recorded_before_the_item_existed_is_ignored(session):
    """SQLite reuses the id of a deleted row; the old item's open must not
    make the new item that inherited the id look "opened" (or sink it)."""
    n = _mk_note(session, f"{TAG} id-reuse")
    recent_svc.touch(session, "notes", n.id, now=utcnow() - timedelta(days=3))
    session.commit()
    row = next(r for r in _feed(session) if r["title"] == f"{TAG} id-reuse")
    assert row["opened"] is False
    recent_svc.touch(session, "notes", n.id)
    session.commit()
    row = next(r for r in _feed(session) if r["title"] == f"{TAG} id-reuse")
    assert row["opened"] is True


# --------------------------------------------------------------- ordering


def test_opened_time_orders_the_feed_and_falls_back_to_updated(session):
    old = _mk_note(session, f"{TAG} old-but-opened", minutes_ago=600)
    _mk_note(session, f"{TAG} never-opened", minutes_ago=30)
    new = _mk_note(session, f"{TAG} newest-edit", minutes_ago=5)
    # Opened 1 minute ago: beats a note edited 5 minutes ago.
    recent_svc.touch(session, "notes", old.id, now=utcnow() - timedelta(minutes=1))
    session.commit()
    order = _titles(_feed(session))
    assert order.index(f"{TAG} old-but-opened") < order.index(f"{TAG} newest-edit")
    assert order.index(f"{TAG} newest-edit") < order.index(f"{TAG} never-opened")
    # Opened LONG ago: its open time (not its newer edit time) is the key, so
    # it sinks below a note that was only edited 30 minutes ago.
    recent_svc.touch(session, "notes", new.id, now=utcnow() - timedelta(hours=9))
    session.commit()
    order = _titles(_feed(session))
    assert order.index(f"{TAG} never-opened") < order.index(f"{TAG} newest-edit")


def test_feed_mixes_all_four_kinds_with_links_and_is_capped(session):
    note = _mk_note(session, f"{TAG} mixnote")
    post, _ = posts_svc.create_post(session, body="x", title=f"{TAG} mixpost")
    project = projects_svc.create_project(session, name=f"{TAG} mixproject")
    board = lists_svc.create_board(session, name=f"{TAG} mixlist")
    session.commit()
    rows = {r["title"]: r for r in _feed(session) if TAG in r["title"]}
    assert rows[f"{TAG} mixnote"]["href"] == f"/notes?note={note.id}"
    assert rows[f"{TAG} mixpost"]["href"] == f"/posts?post={post.id}"
    assert rows[f"{TAG} mixproject"]["href"] == f"/projects?project={project.id}"
    assert rows[f"{TAG} mixlist"]["href"] == f"/lists?board={board.id}"
    assert rows[f"{TAG} mixlist"]["snippet"] == "0 open"
    assert len(_feed(session, limit=3)) <= 3
    # A section that is hidden contributes nothing.
    only = _feed(session, kinds={"lists"})
    assert {r["kind"] for r in only} == {"lists"}


# -------------------------------------------------------------- exclusions


def test_hidden_tags_trash_templates_and_project_items_are_excluded(session):
    _mk_note(session, f"{TAG} visible-note")
    _mk_note(session, f"{TAG} secret-note", tags=["secretp256"])
    trashed = _mk_note(session, f"{TAG} trashed-note")
    notes_svc.archive_note(session, trashed.id)
    session.commit()
    project = projects_svc.create_project(session, name=f"{TAG} excl-project")
    projects_svc.create_item(session, project, project.buckets[0], title=f"{TAG} card-item")
    posts_svc.create_post(session, body="s", title=f"{TAG} secret-post", tags=["secretp256"])
    posts_svc.create_post(session, body="v", title=f"{TAG} visible-post")
    root, _ = posts_svc.create_post(session, body="r", title=f"{TAG} thread-root")
    posts_svc.create_post(session, body="a reply", title=f"{TAG} the-reply", parent=root)
    arch = projects_svc.create_project(session, name=f"{TAG} archived-project")
    projects_svc.archive_project(session, arch)
    gone = lists_svc.create_board(session, name=f"{TAG} trashed-list")
    lists_svc.trash_board(session, gone)
    session.commit()

    titles = _titles(_feed(session, hidden_tags=["secretp256"]))
    assert f"{TAG} visible-note" in titles and f"{TAG} visible-post" in titles
    assert f"{TAG} thread-root" in titles
    for absent in (
        "secret-note", "trashed-note", "card-item", "secret-post", "the-reply",
        "archived-project", "trashed-list",
    ):
        assert f"{TAG} {absent}" not in titles, absent
    # Not hidden on a device that hides nothing.
    assert f"{TAG} secret-note" in _titles(_feed(session))


# ------------------------------------------------- opens are recorded


def _opened(session, kind, ref_id):
    session.expire_all()
    return session.query(RecentOpen).filter_by(kind=kind, ref_id=ref_id).count()


def test_opening_each_kind_records_a_touch(client, session):
    note = _mk_note(session, f"{TAG} route-note")
    post, _ = posts_svc.create_post(session, body="t", title=f"{TAG} route-post")
    project = projects_svc.create_project(session, name=f"{TAG} route-project")
    board = lists_svc.create_board(session, name=f"{TAG} route-list")
    item = projects_svc.create_item(session, project, project.buckets[0], title=f"{TAG} route-card")
    other = _mk_note(session, f"{TAG} route-note-modal")
    session.commit()

    assert client.get(f"/notes?note={note.id}").status_code == 200
    assert _opened(session, "notes", note.id) == 1

    assert client.post(f"/ui/notes/{other.id}/editing").status_code == 200
    assert _opened(session, "notes", other.id) == 1

    assert client.get(f"/posts?post={post.id}").status_code == 200
    assert _opened(session, "posts", post.id) == 1

    assert client.get(f"/projects?project={project.id}").status_code == 200
    assert _opened(session, "projects", project.id) == 1

    assert client.get(f"/lists?board={board.id}").status_code == 200
    assert _opened(session, "lists", board.id) == 1

    # A project card opens through the note modal route but counts as its
    # PROJECT, never as a note.
    session.query(RecentOpen).filter_by(kind="projects", ref_id=project.id).delete()
    session.commit()
    assert client.post(f"/ui/notes/{item.note_id}/editing").status_code == 200
    assert _opened(session, "projects", project.id) == 1
    assert _opened(session, "notes", item.note_id) == 0
    assert session.get(Note, item.note_id).kind == "item"


def test_the_touch_route_records_and_shrugs_off_bad_input(client, session):
    n = _mk_note(session, f"{TAG} touch-route")
    r = client.post("/ui/recent/touch", data={"kind": "notes", "ref_id": str(n.id)})
    assert r.status_code == 204
    assert _opened(session, "notes", n.id) == 1
    assert client.post("/ui/recent/touch", data={"kind": "nope", "ref_id": "x"}).status_code == 204
    assert client.post("/ui/recent/touch", data={"kind": "", "ref_id": ""}).status_code == 204


# --------------------------------------------------------------- rendering


def test_home_and_feed_poll_render(client, session):
    _mk_note(session, f"{TAG} rendered-note")
    r = client.get("/")
    assert r.status_code == 200
    assert 'hx-get="/ui/home/feed"' in r.text
    assert f"{TAG} rendered-note" in r.text
    assert "home-feed-row" in r.text
    p = client.get("/ui/home/feed")
    assert p.status_code == 200
    assert f"{TAG} rendered-note" in p.text


def test_the_old_cards_are_gone(client):
    html = client.get("/").text
    assert 'href="/files"' not in html.split('class="home-layout"', 1)[1].split("home-feed-row")[0]
    for gone in ("home-grid", "home-card-wrap", "data-home-grid", "home-today", "Rearrange"):
        assert gone not in html, gone
    assert "/static/home.js" not in html
    assert client.post("/ui/home/order", data={"order": "notes"}).status_code in (404, 405)


def test_the_feed_honours_this_devices_hidden_tags(client, session):
    _mk_note(session, f"{TAG} cookie-hidden", tags=["cookiehidep256"])
    _mk_note(session, f"{TAG} cookie-shown")
    payload = device_svc.serialize_view(
        device_svc.read(None), hidden_note_tags=["cookiehidep256"], name="Tester",
    )
    client.cookies.set(device_svc.COOKIE_NAME, payload)
    try:
        for html in (client.get("/").text, client.get("/ui/home/feed").text):
            assert f"{TAG} cookie-shown" in html
            assert f"{TAG} cookie-hidden" not in html
    finally:
        client.cookies.clear()


def test_a_failing_feed_degrades_to_an_empty_page_not_a_500(client, monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("feed exploded")

    monkeypatch.setattr(recent_svc, "feed", _boom)
    for path in ("/", "/ui/home/feed"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "Nothing here yet" in r.text


def test_the_homepage_submits_no_real_form(client):
    assert "<form" not in client.get("/").text
