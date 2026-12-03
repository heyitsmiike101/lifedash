"""Query-count and page-weight regression gates (slice 10B).

BRIEF_10B's own measure -- tools/perf/measure.py, run against a realistic
volume -- found the feed and the board both running one query PER CARD for
things a whole page's worth of cards can share: reaction counts, a reply
teaser, the "attach to project" list, an item's own note/bucket/assignee.
Fixed in app/services/posts.py (reactions_for-shaped batching via the
existing reaction_counts()/my_reactions(), the new replies_preview_for()) and
app/services/projects.py (_all_items()'s own selectinload). This module is
the gate that keeps them fixed: a regression here means a page that used to
cost a handful of queries costs one again per row on it.

Ceilings below are read off THIS module's own small fixture (a handful of
posts/replies/reactions, one project with a handful of items) with SQLAlchemy's
own `before_cursor_execute` event -- the same counter tools/perf/measure.py
uses -- plus roughly a 20% margin over the actual count, so an unrelated
one-query addition elsewhere doesn't turn this red for no reason, while a real
N+1 regression (which multiplies with the fixture, not adds to it) still
trips it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import String, event, select

from app.db import SessionLocal, engine
from app.models import Bucket, Post
from app.services import actors as actors_svc
from app.services import links as links_svc
from app.services import notes as notes_svc
from app.services import posts as posts_svc
from app.services import projects as projects_svc

# A marker unique to this module's own picker fixture (12E) -- shared by one
# note, one item, one post and one project's DESCRIPTION, so a single query
# for it exercises every kind /ui/links/picker searches, the same way _TAG
# above does for the feed/board fixtures.
_PICK = "perf139pickmarker"

_ROOT = Path(__file__).resolve().parent.parent

# A tag unique to this module, so the fixture's own /posts?tag= request is
# scoped to exactly what THIS test created regardless of how much the rest of
# the suite has piled onto the shared test database by the time this module
# runs (tests share one SQLite file -- see conftest.py).
_TAG = "perf139fixture"


def _seed(session) -> dict[str, int]:
    actors = [actors_svc.get_or_create(session, f"perf139agent{i}") for i in range(3)]
    roots = []
    for i in range(12):
        post, _ = posts_svc.create_post(
            session, body=f"perf139 post {i}", tags=[_TAG], source=actors[i % 3].handle,
            author=actors[i % 3],
        )
        roots.append(post)
    for i in range(10):
        parent = roots[i % len(roots)]
        posts_svc.create_post(
            session, body=f"perf139 reply {i}", source=actors[(i + 1) % 3].handle,
            author=actors[(i + 1) % 3], parent=parent,
        )
    for i in range(8):
        posts_svc.react(session, roots[i % len(roots)], actors[i % 3], 1 if i % 2 else -1)

    project = projects_svc.create_project(session, name="perf139 project")
    bucket = session.scalars(
        select(Bucket).where(Bucket.project_id == project.id)
    ).first()
    for i in range(10):
        projects_svc.create_item(
            session, project, bucket, title=f"perf139 item {i}", tags=[_TAG],
            assignee=actors[i % 3],
        )

    # One of each kind the picker searches, all carrying _PICK, plus a
    # source note to run the picker's own src_kind/src_id exclusion against.
    # The item rides on the SAME project as above rather than a project of
    # its own -- a project is a top-level nav entry other pages' own query
    # counts enumerate (the switcher, the homepage), so adding one here would
    # inflate ceilings this module never meant to touch. The matching
    # PROJECT case is seeded and torn down inside its own test instead (see
    # test_the_link_picker_stays_a_flat_handful_of_queries below) for the
    # same reason.
    pick_src = notes_svc.create_note(session, body="perf139 picker source")
    pick_note = notes_svc.create_note(session, body=_PICK, title=f"{_PICK} note")
    pick_item = projects_svc.create_item(
        session, project, bucket, title=f"{_PICK} item", assignee=actors[0],
    )
    pick_post, _ = posts_svc.create_post(
        session, body=f"{_PICK} post", source=actors[0].handle, author=actors[0],
    )
    session.commit()
    return {
        "project_id": project.id, "pick_src_id": pick_src.id,
        "pick_note_id": pick_note.id, "pick_item_id": pick_item.note_id,
        "pick_post_id": pick_post.id,
    }


def _query_count(fn) -> int:
    counted: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        counted.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _listener)
    return len(counted)


def _seeded_ids():
    session = SessionLocal()
    try:
        info = _seed(session)
    finally:
        session.close()
    return info


# ----------------------------------------------------------------- fixtures


_INFO: dict[str, int] = {}


def setup_module(module):  # noqa: ANN001 -- pytest's own hook signature
    _INFO.update(_seeded_ids())


_FAKE_WEATHER = {
    "available": True, "stale": False, "storms": [],
    "nws_alerts": {"warning": False, "watch": False, "events": [], "headlines": [], "alerts": []},
    "overall_threat": "none", "promote": False,
    "daily_forecast": {"available": False, "stale": True},
}


@pytest.fixture(autouse=True)
def _no_weather_network(monkeypatch):
    """Every page this module hits reads the sidebar's own weather summary
    (see ui.py::_sidebar_context) -- unmocked, that's a handful of
    fetch_with_cache() calls against a box that may have no route to NOAA/
    open-meteo at all, each one a real network attempt on a cold cache. Same
    stub shape (and same monkeypatch target) tests/test_phase13_weather_page.py
    already uses for exactly this reason: query counts and page weight are
    what this module is testing, and weather's own reachability has nothing
    to do with either.
    """
    monkeypatch.setattr(
        "app.routers.ui.weather_svc.get_weather_assessment",
        lambda session, coords=None, zip_for_pollen=None: _FAKE_WEATHER,
    )


# -------------------------------------------------------------- query counts


def test_the_feed_batches_its_cards(client):
    """Reaction counts, reply teasers and the "attach to project" list used
    to be one query PER CARD (see this module's own docstring) -- 12 roots
    with replies and reactions on a handful of them used to cost well over
    12x whatever a single card needs. Ceiling is what the fixed code
    actually runs on this fixture, +20%."""
    # 30 on this fixture (12 roots, 10 replies across them, 8 reactions,
    # weather stubbed out) with the batching in place; +20% margin. Before
    # 10B this scaled with the CARD count -- 12 roots alone cost well over
    # 60 (see tools/perf/measure.py's own BEFORE table at 50 roots: 443).
    n = _query_count(lambda: client.get(f"/posts?tag={_TAG}&limit=50"))
    assert n <= 36, f"/posts?tag=... ran {n} queries -- batching regressed"


def test_the_thread_page_does_not_re_query_per_reply(client):
    session = SessionLocal()
    try:
        root = session.scalar(
            select(Post).where(
                Post.tags.cast(String).like(f'%"{_TAG}"%'), Post.root_id.is_(None),
            )
        )
        root_id = root.id if root else None
    finally:
        session.close()
    if root_id is None:
        return
    # 22 on this fixture (a root with several replies, thread view); +20%
    # margin -- see test_the_feed_batches_its_cards's own comment on why the
    # ceiling isn't the brief's smaller illustrative number.
    n = _query_count(lambda: client.get(f"/posts?post={root_id}"))
    assert n <= 27, f"/posts?post=<root> ran {n} queries"


def test_the_board_batches_note_bucket_and_assignee(client):
    """_all_items() used to leave `.note`/`.bucket`/`.assignee` as lazy
    relationships -- board()/table() touch all three per item, which was a
    lazy SELECT per item per relationship on top of the bucket/item queries
    themselves. Ceiling is the fixed code's own count on a 10-item board,
    +20% -- tightened in slice 18D from 30 to 26 after grid_summaries() (one
    combined items query across every grid card instead of
    project_progress()+project_counts() each running their own) and the
    `items=` parameter threading (board/list/gantt/calendar sharing ONE
    items_for_project() fetch per request) cut this fixture's own count from
    21 pre-fix queries to a number this test's own docstring's "+20%" rule
    still protects -- see AUDIT_FINDINGS_round2_g.md's perf table for the
    same fix's effect on a realistic 40-item/5-project volume (73 -> 33 on
    the board view)."""
    project_id = _INFO["project_id"]
    n = _query_count(lambda: client.get(f"/projects?project={project_id}&view=board"))
    assert n <= 26, f"board view ran {n} queries"


def test_the_api_board_is_equally_batched(client):
    project_id = _INFO["project_id"]
    n = _query_count(lambda: client.get(f"/api/v1/projects/{project_id}/board"))
    assert n <= 9, f"GET /api/v1/projects/<id>/board ran {n} queries"


def test_each_pulse_route_is_one_or_two_queries(client):
    project_id = _INFO["project_id"]
    for path in ("/ui/posts/pulse", "/ui/notes/pulse", f"/ui/projects/{project_id}/pulse"):
        n = _query_count(lambda p=path: client.get(p))
        assert n <= 3, f"{path} ran {n} queries -- a pulse route must stay an aggregate"


def test_the_api_posts_list_stays_batched(client):
    n = _query_count(lambda: client.get("/api/v1/posts?limit=50"))
    assert n <= 6, f"GET /api/v1/posts?limit=50 ran {n} queries"


def test_linked_batches_by_kind_not_by_row(client, session):
    """links_svc.linked() used to call normalise()/_entity_info() (each a
    session.get()) once per linked row -- see that function's own comment on
    the identity-map pre-warm this asserts stays in place. A note linked to
    a handful of things across every kind should cost a small, FLAT number
    of queries, not one that grows with the row count."""
    note = notes_svc.create_note(session, body="perf139 linker", tags=[_TAG])
    targets_notes = [notes_svc.create_note(session, body=f"perf139 target {i}") for i in range(4)]
    for t in targets_notes:
        links_svc.link(session, ("note", note.id), ("note", t.id))
    session.commit()

    lookup_session = SessionLocal()
    try:
        n = _query_count(lambda: links_svc.linked(lookup_session, "note", note.id))
    finally:
        lookup_session.close()
    # One query for the link rows themselves, plus at most one batched query
    # per KIND present (here: only "note") -- not one per linked row.
    assert n <= 4, f"linked() ran {n} queries for {len(targets_notes)} same-kind rows"


def test_the_link_picker_stays_a_flat_handful_of_queries(client, session):
    """Slice 12E: projects used to be one query loading EVERY non-archived
    project, filtered in Python -- fixed to a SQL LIKE the same shape as
    notes/posts already use (projects_svc.list_projects' own `q`). What's
    left, on this fixture (one matching note/item/post/project, a source
    note to exclude, a hidden-tags device-view read): notes, items, posts
    and projects each cost one query; existing_targets() (excluding an
    already-linked result) is a second one, run only because src_kind/
    src_id name a real note; normalise() inside it costs a third. Measured
    at 9 on this fixture; +20% margin, same convention as every other gate
    in this module.

    The matching PROJECT is seeded and torn down HERE, not in this module's
    shared _seed() -- a project is a nav-level row other pages' own query
    counts enumerate (the switcher, the homepage), so leaving one behind for
    the rest of this module (and the rest of the suite, which shares one
    SQLite file) would inflate ceilings this test was never meant to touch.
    """
    project = projects_svc.create_project(session, name="perf139 pick project", description=_PICK)
    session.commit()
    try:
        n = _query_count(lambda: client.get("/ui/links/picker", params={
            "q": _PICK, "src_kind": "note", "src_id": _INFO["pick_src_id"],
        }))
        assert n <= 11, f"/ui/links/picker ran {n} queries -- projects search regressed to a Python scan?"
    finally:
        projects_svc.delete_project(session, project, hard=True)
        session.commit()


# ------------------------------------------------------------- page weight


# test_app_css_is_gzipped_under_budget lived here through 10B-10D, gating
# the ON-DISK file's gzipped size (last ceiling: 84_000 bytes). Removed by
# BRIEF_10I item 3 rather than raised again: the disk file kept growing for
# the same good reason every slice before it did -- real, justified
# WHY-comments, which this repo's own house style (HOUSE_RULES.md) asks to
# keep -- so the next slice would only have hit whatever new ceiling this
# one picked. The budget moved to what actually crosses the wire instead:
# app.main._VersionedStatic now strips `/* ... */` comments out of app.css
# (and matching `//`-only lines out of most static/*.js) at SERVE time,
# memoised per file mtime, so the on-disk file stays exactly as
# comment-heavy as a person wants to read while the bytes a browser
# downloads shrink instead. See test_phase145_backlog_closeout.py for the
# new served-bytes gate and the real-browser proof that stripping only ever
# removes comments, never a byte of an actual rule.


def test_posts_page_stays_under_its_weight_budget(client):
    n_posts = 50
    for i in range(n_posts):
        client.post(
            "/api/v1/posts",
            json={"title": f"perf139w{i}", "body": "word " * 40, "tags": ["perf139weight"], "source": "test"},
        )
    r = client.get("/posts?tag=perf139weight&limit=50", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert int(r.headers["content-length"]) < 60_000, (
        f"/posts?tag=...&limit=50 gzipped to {r.headers['content-length']} bytes"
    )


def test_pulse_routes_carry_no_store(client):
    project_id = _INFO["project_id"]
    for path in ("/ui/posts/pulse", "/ui/notes/pulse", f"/ui/projects/{project_id}/pulse"):
        r = client.get(path)
        assert r.headers.get("cache-control") == "no-store", path
